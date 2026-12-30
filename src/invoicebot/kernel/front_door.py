"""The front door: whether a module takes an inbound message, and running it when one does.

``decide`` is the pure claim decision (R-K6, R-K8); ``FrontDoor`` runs a claimed message
with capture's per-message guarantees (R-K7, R-K12, R-K14).
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Literal

from psycopg import AsyncConnection

from invoicebot.channels.base import InboundMessage
from invoicebot.config.models import DB_PERSON_ID_PATTERN, HeldNotices
from invoicebot.kernel import file_question, held_files, idle_press, store, texts_es
from invoicebot.kernel.access import areas_for
from invoicebot.kernel.after import AfterCommit
from invoicebot.kernel.context import (
    KernelContext,
    KernelServices,
    ReceiptTake,
    capture_copy,
    context_for,
    fit,
)
from invoicebot.kernel.file_question import KERNEL_PRESSES
from invoicebot.kernel.held import NOTICES_PRESS, release
from invoicebot.kernel.menu import module_entries
from invoicebot.kernel.registry import (
    AREA_TITLES,
    BUSINESS_AREAS,
    GUEST_AREAS,
    K_MODULE_FAILED,
    PARKED_STEP,
    PRESS_ATTACH,
    PRESS_CAPTURE,
    PRESS_IDLE_HERE,
    PRESS_IDLE_MORE,
    PRESS_PREFIX,
    RECEIPTS_AREA,
    FileOffer,
    FileSteps,
    Focus,
    Handler,
    Module,
    Registry,
    TaskContext,
    area_list,
    command_word,
)
from invoicebot.kernel.summary import answer_pending, answer_summary, is_back_press, is_pending_press
from invoicebot.kernel.texts import LiveTexts
from invoicebot.logging import error_where
from invoicebot.pipeline.intake import LOCK_PREFIX
from invoicebot.pipeline.outgoing import Addressee, queue_message
from invoicebot.queue import outbox
from invoicebot.store.invoices import touch_window
from invoicebot.store.messages import store_inbound

logger = logging.getLogger(__name__)

#: The step a focus starts at when another module's command takes it over (R-K8).
FOCUS_START = "start"

#: The claim reasons that belong to a person's open focus, which ends when the area is taken (R-K8).
_FOCUS_REASONS = frozenset({"focus", "file_question", "file_press"})
_NO_ACCESS = "K-002"
_DB_PERSON_COMMANDS = "K-005"
#: The welcome that lists a receipt user's commands when they have another module's too (R-U8).
_WELCOME_COMMANDS = "K-007"
_DB_PERSON_NO_AREAS = "K-006"
_DB_PERSON_NO_COMMANDS = "K-009"


@dataclass(frozen=True)
class Pass:
    """Capture handles the message; the focus, if any, stays open."""


@dataclass(frozen=True)
class PassAndCloseFocus:
    """Capture handles the message and the person's focus ends."""


@dataclass(frozen=True)
class Claim:
    """A module takes the message, for the given reason."""

    module: Module
    reason: Literal["command", "button", "focus", "file_question", "file_press"]


@dataclass(frozen=True)
class Swallow:
    """The kernel stores the message and sends nothing: a file-question answer nobody waits for (D3)."""


@dataclass(frozen=True)
class ShowPending:
    """Answer the daily summary's "Ver pendientes" (R-Q5)."""


@dataclass(frozen=True)
class ShowSummary:
    """Send the day's summary again on the pending list's "Volver" (R-K46)."""


@dataclass(frozen=True)
class IdlePress:
    """A press of "Sigo aquí" or "Necesito más tiempo" on an idle warning (R-K47)."""


type Decision = (
    Pass | PassAndCloseFocus | Claim | Swallow | ShowPending | ShowSummary | IdlePress | held_files.OfferPress
)


def _file_decision(
    registry: Registry, focus: Focus | None, received_at: datetime, timeout: timedelta
) -> Decision:
    """Decide a file: a module with file steps claims it under a live focus, else capture takes it (R-G26)."""
    if focus is None or focus.step == PARKED_STEP or received_at - focus.last_activity_at > timeout:
        return Pass()
    module = next((m for m in registry.modules if m.name == focus.module), None)
    if module is None or module.files is None:
        return PassAndCloseFocus()
    if focus.step in module.files.steps:
        return Claim(module, "focus")
    return Claim(module, "file_question") if module.files.ask_elsewhere else PassAndCloseFocus()


def _open_archive(
    msg: InboundMessage, registry: Registry, focus: Focus | None, timeout: timedelta
) -> InboundMessage:
    """Swap a kept .zip in as the attachment when a live file step that takes zips claims it (R-G55)."""
    if msg.archive is None:
        return msg
    opened = msg.model_copy(update={"attachments": [msg.archive], "refused_file": False})
    decision = _file_decision(registry, focus, opened.received_at, timeout)
    if (
        isinstance(decision, Claim)
        and decision.reason == "focus"
        and decision.module.files is not None
        and decision.module.files.zips
    ):
        return opened
    return msg


def _button_decision(
    msg: InboundMessage, registry: Registry, focus: Focus | None, timeout: timedelta
) -> Decision:
    """Decide a button press: a module's by prefix, a file question's by the kernel's ids (D3, R-G54)."""
    button = msg.button_id or ""
    kernel = _kernel_press(button)
    if kernel is not None:
        return kernel
    if not button.startswith(PRESS_PREFIX):
        module = registry.by_button(button)
        return Pass() if module is None else Claim(module, "button")
    if button not in KERNEL_PRESSES:
        return Pass()
    module = None if focus is None else next((m for m in registry.modules if m.name == focus.module), None)
    live = focus is not None and msg.received_at - focus.last_activity_at <= timeout
    if not live or module is None or module.files is None:
        return Swallow()
    return Claim(module, "file_press")


def _kernel_press(button: str) -> Decision | None:
    """A button only the kernel owns: the pending list, its "Volver", the notices or a held file."""
    if button in (PRESS_IDLE_HERE, PRESS_IDLE_MORE):
        return IdlePress()
    if is_pending_press(button):
        return ShowPending()
    if is_back_press(button):
        return ShowSummary()
    if button == NOTICES_PRESS:
        return Swallow()  # R-Q8: the release before this decision was all it asked for
    if button.startswith(held_files.OFFER_PREFIX):
        press = held_files.parse_press(button)
        return press if press is not None else Swallow()  # R-G54: a stale or forged id is swallowed
    return None


def _focus_decision(msg: InboundMessage, registry: Registry, focus: Focus, timeout: timedelta) -> Decision:
    if focus.step == PARKED_STEP or msg.received_at - focus.last_activity_at > timeout:
        return Pass()
    stale = focus.module not in {module.name for module in registry.modules}
    if stale:
        return PassAndCloseFocus()
    return Claim(registry.by_name(focus.module), "focus")


def _typed_answer(
    msg: InboundMessage, registry: Registry, focus: Focus | None, timeout: timedelta
) -> Claim | None:
    """Claim typed text for a live focus at a free-text step, unless it starts with ``/`` (R-A23)."""
    if (
        focus is None
        or msg.text.lstrip().startswith("/")
        or msg.received_at - focus.last_activity_at > timeout
    ):
        return None
    module = next((m for m in registry.modules if m.name == focus.module), None)
    if module is None or focus.step not in module.text_steps:
        return None
    return Claim(module, "focus")


def _command_claim(msg: InboundMessage, registry: Registry) -> Claim | None:
    """Claim a message that starts with a module command."""
    module = registry.by_command(msg.text)
    return None if module is None else Claim(module, "command")


def decide(
    msg: InboundMessage,
    registry: Registry,
    focus: Focus | None,
    timeout: timedelta,
    bot_commands: frozenset[str],
) -> Decision:
    """Decide who handles ``msg``; "now" is ``msg.received_at``.

    Order: a button press, a file, an answer to a free-text step, a module command, a bot command, then
    an open and fresh focus (R-K6, R-K8, R-A23).
    """
    if msg.button_id is not None:
        return _button_decision(msg, registry, focus, timeout)
    if msg.attachments:
        # R-K6, R-G26: a file is capture's, even when its caption starts with a module command, unless a
        # live focus of a module with file steps takes it.
        return _file_decision(registry, focus, msg.received_at, timeout)
    claim = _typed_answer(msg, registry, focus, timeout) or _command_claim(msg, registry)
    if claim is not None:
        return claim
    if command_word(msg.text) in bot_commands:
        return Pass() if focus is None else PassAndCloseFocus()
    if focus is None:
        return Pass()
    return _focus_decision(msg, registry, focus, timeout)


@dataclass(frozen=True)
class FrontDoor:
    """Claims module messages before capture sees them (E-D001).

    ``texts`` is the registry's one live mapping (``registry.texts``). ``services.db_senders`` names
    the database people, whom the door never lets reach capture (R-K21); ``services`` also carries
    the Menú refresher the door calls after the message commits (R-K24).
    """

    registry: Registry
    focus_timeout: timedelta
    texts: LiveTexts
    services: KernelServices
    after: AfterCommit | None = None
    held_limits: HeldNotices = field(default_factory=HeldNotices)
    #: How long a held file waits for an answer before capture takes it (R-G54).
    held_file_minutes: int = 15
    #: How long after holding a file the module is asked what it is (R-G54).
    held_file_check_minutes: int = 5
    #: How long "Necesito más tiempo" holds the idle clock (R-K47).
    idle_more_minutes: Callable[[], int] = lambda: 2

    async def settle(self) -> None:
        """Wait for the after-commit jobs a message started (D5); a no-op without ``after``."""
        if self.after is not None:
            await self.after.settle()

    async def __call__(self, conn: AsyncConnection[Any], msg: InboundMessage) -> bool:
        """Run ``msg`` through a module and return True, or return False with the connection idle."""
        await release(conn, msg, self.held_limits, self.registry.modules)
        async with conn.transaction():
            focus = await store.get_focus(conn, msg.profile_id)
        msg = _open_archive(msg, self.registry, focus, self.focus_timeout)
        decision = decide(msg, self.registry, focus, self.focus_timeout, self.registry.bot_commands)
        if isinstance(decision, Pass | PassAndCloseFocus):
            return await self._capture_or_hold(conn, msg, close_focus=isinstance(decision, PassAndCloseFocus))
        if isinstance(decision, held_files.OfferPress):
            return await self._held_press(conn, msg, decision)
        if isinstance(decision, IdlePress):
            await idle_press.answer(
                conn,
                msg,
                self.registry,
                self.texts,
                focus_timeout=self.focus_timeout,
                more_minutes=self.idle_more_minutes(),
            )
            return True
        if isinstance(decision, Swallow | ShowPending | ShowSummary):
            return await self._own_press(conn, msg, decision)
        ctx: KernelContext | None = None
        try:
            async with conn.transaction():
                ctx = await self._open(conn, msg, decision)
                if ctx is not None:
                    await self._run(ctx, msg, decision)
                    markers = await self._mark_after_commit(conn, ctx)
        except BaseException:
            # Nothing committed: people added in memory must not outlive their rolled-back rows.
            if ctx is not None:
                _undo_after_commit_work(ctx)
            raise
        if ctx is not None:
            _use_changes(ctx)
            await self._refresh_menus(ctx)
            # After the refresh, which still needs their Telegram id.
            _forget_removed(ctx)
            self._start_after_commit(ctx, markers)
        return True

    async def _own_press(
        self, conn: AsyncConnection[Any], msg: InboundMessage, decision: Swallow | ShowPending | ShowSummary
    ) -> bool:
        """Store a press of the kernel's once under the person's lock and answer its own buttons."""
        async with conn.transaction():
            await conn.execute(store.LOCK_SQL, (LOCK_PREFIX + msg.profile_id,))
            if await store_inbound(conn, msg) and not isinstance(decision, Swallow):
                await touch_window(conn, msg.channel, msg.profile_id, msg.received_at)
                if isinstance(decision, ShowPending):
                    await answer_pending(conn, msg, self.registry, self.texts, self.services)
                else:
                    await answer_summary(conn, msg, self.registry, self.texts, self.services)
        return True

    async def _mark_after_commit(self, conn: AsyncConnection[Any], ctx: KernelContext) -> dict[str, str]:
        """Return a stored marker per module with after-commit jobs, by module name."""
        if self.after is None:
            return {}
        owners = {owner.name: owner for owner, _ in ctx.after_jobs}
        for name in owners:
            await store.mark_working(conn, ctx.person, name)  # R-K47: no clock while the bot works
        return {name: await self.after.mark(conn, owner) for name, owner in owners.items()}

    def _start_after_commit(self, ctx: KernelContext, markers: dict[str, str]) -> None:
        """Start the handler's after-commit jobs, or log and drop them when nothing can run them (D5)."""
        if not ctx.after_jobs:
            return
        if self.after is None:
            logger.error(
                "ERP module %s queued after-commit jobs but none can run",
                ctx.module.name,
                extra={"erp_module": ctx.module.name},
            )
            return
        # A hand-over (E-D283) can leave jobs of two modules; each runs as its own.
        for module in {owner.name: owner for owner, _ in ctx.after_jobs}.values():
            jobs = [job for owner, job in ctx.after_jobs if owner.name == module.name]
            self.after.start(module, [*jobs, self._work_ended(ctx.person, module.name)], markers[module.name])

    def _work_ended(self, person: str, module: str) -> Callable[[TaskContext], Awaitable[None]]:
        """The last job of a batch: the person's step, if still open, is idle from now (R-K47)."""
        focus_minutes = int(self.focus_timeout.total_seconds() // 60)

        async def restart(tctx: TaskContext) -> None:
            async with tctx.transaction() as conn:
                await store.restart_after_work(conn, person, module, focus_minutes)

        return restart

    async def _refresh_menus(self, ctx: KernelContext) -> None:
        """After the commit, republish the Menú of the people the handler named (R-K24)."""
        refresher = self.services.menu_slot.refresher
        if refresher is None or not ctx.refresh_ids:
            return
        try:
            await refresher(ctx.refresh_ids)
        # R-K24: the message is already committed, so the injected refresher is a boundary and any
        # failure of it ends here.
        except Exception as exc:
            logger.error(
                "ERP module %s Menú refresh failed at step %s",
                ctx.module.name,
                ctx.focus.step if ctx.focus is not None else None,
                extra={
                    "erp_module": ctx.module.name,
                    "profile_ids": list(ctx.refresh_ids),
                    "error_type": type(exc).__name__,
                    "where": error_where(exc),
                },
            )

    async def _capture_or_db_person(
        self, conn: AsyncConnection[Any], msg: InboundMessage, *, close_focus: bool
    ) -> bool:
        """Answer a database person here (True); for anyone else end a stale focus and return False."""
        if close_focus:
            async with conn.transaction():
                await store.close_focus(conn, msg.profile_id)
        if not self._is_db_person(msg.profile_id):
            return False
        async with conn.transaction():
            taken = await self._take_receipt(conn, msg)
            if taken is ReceiptTake.REFUSED:
                await self._answer_db_person(conn, msg)
            elif taken is ReceiptTake.UNREAD:
                await self._help_once_a_day(conn, msg)
        return True

    def _is_db_person(self, profile_id: str) -> bool:
        """Whether ``profile_id`` is a database person, by the sender check or the id shape (R-K21).

        The id shape guards an undone add that drops a person from memory with a message in flight.
        """
        return (
            self.services.db_senders.is_db(profile_id)
            or DB_PERSON_ID_PATTERN.fullmatch(profile_id) is not None
        )

    async def _capture_or_hold(
        self, conn: AsyncConnection[Any], msg: InboundMessage, *, close_focus: bool
    ) -> bool:
        """Hold a PDF no module claimed for the module that asks about it, else capture's path (R-G54)."""
        after = self.after
        if after is None or not self._may_hold(msg):
            return await self._capture_or_db_person(conn, msg, close_focus=close_focus)
        module = await self._offering_module(conn, msg)
        if module is None or module.offer is None:
            return await self._capture_or_db_person(conn, msg, close_focus=close_focus)
        return await self._hold(conn, msg, module, close_focus=close_focus, after=after)

    def _may_hold(self, msg: InboundMessage) -> bool:
        """Whether ``msg`` may be held for a module's question: a file press-free from a person (R-G54)."""
        if msg.button_id is not None or not msg.attachments:
            return False
        return not self._is_db_person(msg.profile_id)

    async def _offering_module(self, conn: AsyncConnection[Any], msg: InboundMessage) -> Module | None:
        """The first module whose offer covers the file kind, is eligible and whose area the sender holds.

        None when no module qualifies (R-G54). A module's ``eligible`` check that fails says no.
        """
        kind = msg.attachments[0].kind
        candidates = [m for m in self.registry.modules if m.offer is not None and kind in m.offer.kinds]
        if not candidates:
            return None
        # Read inside one transaction, so the connection is idle when ``_hold`` opens its own (a real commit).
        async with conn.transaction():
            granted = await store.granted_areas(conn, msg.profile_id, msg.received_at)
            areas = areas_for(msg.sender_role, granted)
            for module in candidates:
                offer = module.offer
                if offer is None or module.area not in areas:
                    continue
                if offer.eligible is None or await self._offer_eligible(conn, module, offer.eligible, msg):
                    return module
        return None

    async def _offer_eligible(
        self,
        conn: AsyncConnection[Any],
        module: Module,
        check: Callable[[AsyncConnection[Any], InboundMessage, timedelta], Awaitable[bool]],
        msg: InboundMessage,
    ) -> bool:
        """Ask a module whether it wants this file now; a failing check says no (R-G54)."""
        try:
            async with conn.transaction():
                return await check(conn, msg, self.focus_timeout)
        except Exception as exc:  # a module failure is contained here, the file goes to capture
            logger.error(
                "ERP module %s failed to check its file offer",
                module.name,
                extra={
                    "erp_module": module.name,
                    "error_type": type(exc).__name__,
                    "where": error_where(exc),
                },
            )
            return False

    async def _hold(
        self,
        conn: AsyncConnection[Any],
        msg: InboundMessage,
        module: Module,
        *,
        close_focus: bool,
        after: AfterCommit,
    ) -> bool:
        """Store the message and a held row, then start the module's check after the commit (R-G54)."""
        offer = module.offer
        if offer is None:
            return await self._capture_or_db_person(conn, msg, close_focus=close_focus)
        held_row: tuple[int, str] | None = None
        async with conn.transaction():
            await conn.execute(store.LOCK_SQL, (LOCK_PREFIX + msg.profile_id,))
            if await held_files.count_for(conn, msg.profile_id) < held_files.MAX_HELD_PER_SENDER:
                if not await store_inbound(conn, msg):
                    return True  # a redelivered file already holds a row
                await touch_window(conn, msg.channel, msg.profile_id, msg.received_at)
                if close_focus:
                    await store.close_focus(conn, msg.profile_id)
                row_id = await held_files.insert(conn, msg, module.name, self.held_file_check_minutes)
                held_row = (row_id, await after.mark(conn, module))
        if held_row is None:
            return await self._capture_or_db_person(conn, msg, close_focus=close_focus)
        row_id, marker = held_row
        # A held-file check marks no step as working and starts no clock (R-G54).
        after.start(
            module,
            [held_files.check_job(module, msg, row_id, self.held_file_minutes, self.services, self.texts)],
            marker,
        )
        return True

    async def _held_press(
        self, conn: AsyncConnection[Any], msg: InboundMessage, press: held_files.OfferPress
    ) -> bool:
        """Answer a held file's question: delete the row and hand the file once (R-G54)."""
        ctx: KernelContext | None = None
        markers: dict[str, str] = {}
        try:
            async with conn.transaction():
                await conn.execute(store.LOCK_SQL, (LOCK_PREFIX + msg.profile_id,))
                if not await store_inbound(conn, msg):
                    return True
                await touch_window(conn, msg.channel, msg.profile_id, msg.received_at)
                row = await held_files.take(conn, press.row_id, msg.profile_id)
                if row is None:
                    return True  # already released, or another person's row
                held_msg = await held_files.load_stored(conn, row.channel, row.external_id)
                if held_msg is None:
                    return True
                if press.answer == "cap":
                    await self._capture_copy(conn, held_msg)
                    return True
                module = await self._take_module(conn, row.module, msg)
                if module is None or module.offer is None:
                    await self._capture_copy(conn, held_msg)
                    return True
                ctx = await context_for(conn, msg, module, None, self.texts, self.services)
                if not await _handle_safely(ctx, held_msg, handler=module.offer.take):
                    await self._after_failed_take(conn, module.offer, press, row, held_msg)
                markers = await self._mark_after_commit(conn, ctx)
        except BaseException:
            if ctx is not None:
                _undo_after_commit_work(ctx)
            raise
        if ctx is not None:
            _use_changes(ctx)
            await self._refresh_menus(ctx)
            _forget_removed(ctx)
            self._start_after_commit(ctx, markers)
        return True

    async def _after_failed_take(
        self,
        conn: AsyncConnection[Any],
        offer: FileOffer,
        press: held_files.OfferPress,
        row: held_files.HeldRow,
        held_msg: InboundMessage,
    ) -> None:
        """A failed ``take`` hands the file to capture, or puts the row back if the offer keeps it (R-G54)."""
        if offer.keep_on_failure:
            await held_files.restore(conn, press.row_id, row, self.held_file_minutes)
        else:
            await self._capture_copy(conn, held_msg)

    async def _capture_copy(self, conn: AsyncConnection[Any], held_msg: InboundMessage) -> None:
        """Hand the held file to capture as a copy with ``#k``, the D4 way (R-G54)."""
        if self.services.capture is not None:
            await self.services.capture(conn, capture_copy(held_msg))

    async def _take_module(
        self, conn: AsyncConnection[Any], module_name: str, msg: InboundMessage
    ) -> Module | None:
        """The module to file the held file, when on and still holding the area; None to capture (R-G54)."""
        if not self.registry.has(module_name):
            return None
        module = self.registry.by_name(module_name)
        if module.offer is None:
            return None
        granted = await store.granted_areas(conn, msg.profile_id, msg.received_at)
        areas = areas_for(msg.sender_role, granted)
        return module if module.area in areas else None

    async def _take_receipt(self, conn: AsyncConnection[Any], msg: InboundMessage) -> ReceiptTake:
        """Give capture the message of a database person who holds ``recibos`` (R-U3, R-U7)."""
        take = self.services.receipts
        if take is None:
            return ReceiptTake.REFUSED
        if RECEIPTS_AREA not in await store.granted_areas(conn, msg.profile_id, msg.received_at):
            return ReceiptTake.REFUSED
        return await take(conn, msg)

    async def _help_once_a_day(self, conn: AsyncConnection[Any], msg: InboundMessage) -> None:
        """Answer a plain text capture left unread as ``/ayuda``, once a day per person (E-D504).

        A K-018, K-005 or K-007 already queued that day, to ``/ayuda`` or as a welcome, counts. Capture has
        stored the message and holds the sender's lock, so two texts cannot both be answered.
        """
        granted = await store.granted_areas(conn, msg.profile_id, msg.received_at)
        text_id, text = self._db_person_text(granted)
        help_ids = (texts_es.RECEIPTS_HELP, _DB_PERSON_COMMANDS, _WELCOME_COMMANDS)
        if not await outbox.queued_today(conn, msg.profile_id, help_ids, self.services.timezone):
            await queue_message(conn, Addressee(msg.channel, msg.profile_id), fit(text), rule_id=text_id)

    async def _answer_db_person(self, conn: AsyncConnection[Any], msg: InboundMessage) -> None:
        """Reply to a database person's message no module claimed (R-K21)."""
        await conn.execute(store.LOCK_SQL, (LOCK_PREFIX + msg.profile_id,))
        if not await store_inbound(conn, msg):
            return
        await touch_window(conn, msg.channel, msg.profile_id, msg.received_at)
        granted = await store.granted_areas(conn, msg.profile_id, msg.received_at)
        text_id, text = self._db_person_text(granted)
        await queue_message(conn, Addressee(msg.channel, msg.profile_id), fit(text), rule_id=text_id)

    def _db_person_text(self, granted: frozenset[str]) -> tuple[str, str]:
        """K-005 with the commands, K-009 when the business areas have none yet, else K-006 (R-K21).

        A receipt user gets K-019 while receipts are off, and K-018 when only receipts gives them a command.
        """
        if RECEIPTS_AREA in granted and self.services.receipts is None:
            return texts_es.RECEIPTS_OFF, self.texts[texts_es.RECEIPTS_OFF]
        areas = areas_for("sender", granted)
        entries = module_entries(self.registry, areas)
        if RECEIPTS_AREA in granted and not module_entries(self.registry, areas - {RECEIPTS_AREA}):
            return texts_es.RECEIPTS_HELP, self.texts[texts_es.RECEIPTS_HELP]
        if entries:
            commands = ", ".join("/" + name for name, _ in entries)
            return _DB_PERSON_COMMANDS, self.texts[_DB_PERSON_COMMANDS].format(commands=commands)
        business = granted.intersection(BUSINESS_AREAS) - GUEST_AREAS
        if business:
            text = self.texts[_DB_PERSON_NO_COMMANDS].format(areas=area_list(business, self.texts))
            return _DB_PERSON_NO_COMMANDS, text
        return _DB_PERSON_NO_AREAS, self.texts[_DB_PERSON_NO_AREAS]

    async def _open(
        self, conn: AsyncConnection[Any], msg: InboundMessage, claim: Claim
    ) -> KernelContext | None:
        """Lock, deduplicate, refresh the window and check the area (R-K7, R-K12).

        Return the context the handler runs in, or None when the message stops here.
        """
        await conn.execute(store.LOCK_SQL, (LOCK_PREFIX + msg.profile_id,))
        if not await store_inbound(conn, msg):
            return None
        await touch_window(conn, msg.channel, msg.profile_id, msg.received_at)
        ctx = await self._context(conn, msg, claim.module)
        if claim.module.area in ctx.areas or await _guest_may_press(ctx, msg, claim):
            return ctx
        await self._refuse(ctx, msg, claim)
        return None

    async def _refuse(self, ctx: KernelContext, msg: InboundMessage, claim: Claim) -> None:
        """Say the area is not theirs; someone with only a guest area hears they have none (R-E5)."""
        if ctx.areas and ctx.areas <= GUEST_AREAS:
            to = Addressee(msg.channel, msg.profile_id)
            text = fit(self.texts[_DB_PERSON_NO_AREAS])
            await queue_message(ctx.conn, to, text, rule_id=_DB_PERSON_NO_AREAS)
        else:
            await ctx.reply(_NO_ACCESS, area=AREA_TITLES[claim.module.area])
        if claim.reason in _FOCUS_REASONS:
            # The area was taken during the focus; end it so the next text is capture's (R-K8).
            await ctx.close_focus()

    async def _run(self, ctx: KernelContext, msg: InboundMessage, claim: Claim) -> None:
        """Run the handler and keep its focus alive (R-K8, R-K14).

        Only its own: a button of one module never moves another module's conversation.
        """
        if claim.reason == "command" and ctx.focus is not None and ctx.focus.module != claim.module.name:
            await ctx.set_focus(FOCUS_START, {})
        if claim.reason in ("file_question", "file_press"):
            await self._file_question(ctx, msg, claim)
            return
        if await _handle_safely(ctx, msg) and ctx.focus is not None and ctx.focus.module == ctx.module.name:
            await ctx.set_focus(ctx.focus.step, ctx.focus.state)

    async def _file_question(self, ctx: KernelContext, msg: InboundMessage, claim: Claim) -> None:
        """Ask what to do with a file (R-G26), or act on the answer: attach it or drop it (D3)."""
        files = claim.module.files
        if files is None:
            return
        if claim.reason == "file_question":
            if await self._to_capture_unasked(ctx, msg, files):
                return
            await file_question.ask(ctx, msg, files)
            return
        await self._answer_file_question(ctx, msg, files)

    async def _to_capture_unasked(self, ctx: KernelContext, msg: InboundMessage, files: FileSteps) -> bool:
        """Hand the file to capture unasked when the module takes none now; the focus ends (R-G26)."""
        if files.takes_none is None or ctx.focus is None or ctx.services.capture is None:
            return False
        if self._is_db_person(ctx.person) or not await self._module_takes_none(ctx, files, ctx.focus):
            return False
        # shortcut: a file still pending from an earlier K-010 is dropped with the focus (rare).
        await ctx.close_focus()
        await ctx.services.capture(ctx.conn, capture_copy(msg))
        return True

    async def _module_takes_none(self, ctx: KernelContext, files: FileSteps, focus: Focus) -> bool:
        """Ask the module whether it takes no file now; a failing check says no (R-K14)."""
        if files.takes_none is None:
            return False
        try:
            async with ctx.conn.transaction():
                return await files.takes_none(ctx.conn, focus)
        except Exception as exc:  # R-K14: a module failure is contained here
            logger.error(
                "ERP module %s failed to check its file steps",
                ctx.module.name,
                extra={
                    "erp_module": ctx.module.name,
                    "error_type": type(exc).__name__,
                    "where": error_where(exc),
                },
            )
            return False

    async def _answer_file_question(self, ctx: KernelContext, msg: InboundMessage, files: FileSteps) -> None:
        """Attach the pending file at the module's attach step, hand it to capture, or forget it (D3, D4)."""
        press = msg.button_id
        if press == PRESS_CAPTURE and ctx.services.db_senders.is_db(ctx.person):
            return  # a database person is never offered "Es una factura"
        if press == PRESS_ATTACH and file_question.sent_elsewhere(ctx.focus, files):
            return  # never attach to a record the file was not sent at; the file still waits
        pending = await file_question.take_pending(ctx)
        if pending is None:
            return
        if press == PRESS_ATTACH and ctx.focus is not None:
            await ctx.set_focus(files.attach_step, ctx.focus.state)
            if await _handle_safely(ctx, pending) and ctx.focus is not None:
                await ctx.set_focus(ctx.focus.step, ctx.focus.state)
        elif press == PRESS_CAPTURE and ctx.services.capture is not None:
            # D4: the copy is a new message for capture, so a redelivery of the press adds nothing.
            await ctx.services.capture(ctx.conn, capture_copy(pending))

    async def _context(
        self, conn: AsyncConnection[Any], msg: InboundMessage, module: Module
    ) -> KernelContext:
        """Build the context under the lock, so the focus and grants are current."""
        focus = await self._live_focus(conn, msg)
        return await context_for(conn, msg, module, focus, self.texts, self.services)

    async def _live_focus(self, conn: AsyncConnection[Any], msg: InboundMessage) -> Focus | None:
        """The person's focus, or None once timed out, so a late button press can't revive it (R-K8)."""
        focus = await store.get_focus(conn, msg.profile_id)
        if focus is None or msg.received_at - focus.last_activity_at > self.focus_timeout:
            return None
        return focus


async def _guest_may_press(ctx: KernelContext, msg: InboundMessage, claim: Claim) -> bool:
    """Whether this is a press the module opens to a guest area the person holds (R-E5).

    Only a press: a command, a typed answer or a file is never a guest's. A failing check refuses.
    """
    guest, button = claim.module.guest, msg.button_id
    if guest is None or button is None or claim.reason != "button":
        return False
    if guest.area not in ctx.areas or not button.startswith(guest.button_prefixes):
        return False
    try:
        async with ctx.conn.transaction():
            return await guest.may_press(ctx.conn, ctx.person, button)
    except Exception as exc:  # R-K14: a module failure is contained here and refuses the press
        logger.error(
            "ERP module %s failed to check a guest press",
            claim.module.name,
            extra={
                "erp_module": claim.module.name,
                "error_type": type(exc).__name__,
                "where": error_where(exc),
            },
        )
        return False


async def _handle_safely(ctx: KernelContext, msg: InboundMessage, *, handler: Handler | None = None) -> bool:
    """Run a handler in a savepoint; on an error roll it back and send ``K-001`` (R-K14).

    ``handler`` is the module's ``handle`` unless one is given, so ``FileOffer.take`` runs the same way.
    """
    run = ctx.module.handle if handler is None else handler
    step = ctx.focus.step if ctx.focus is not None else None
    try:
        async with ctx.conn.transaction():
            await run(ctx, msg)
    except Exception as exc:  # R-K14: any module failure is contained here, logged and answered
        # The error type only: a database or format error can echo row values (people, RUCs).
        logger.error(
            "ERP module %s failed at step %s",
            ctx.module.name,
            step,
            extra={
                "erp_module": ctx.module.name,
                "step": step,
                "error_type": type(exc).__name__,
                "where": error_where(exc),
            },
        )
        _undo_after_commit_work(ctx)
        await ctx.reply(K_MODULE_FAILED)
        return False
    return True


def _use_changes(ctx: KernelContext) -> None:
    """Show the committed text and setting changes to every reader (E-D167, E-D172)."""
    for key, setting in ctx.setting_changes.items():
        ctx.settings.put(key, setting)
    for text_id, row in ctx.text_changes.items():
        if row is None:
            ctx.texts.drop(text_id)
        else:
            ctx.texts.put(row)


def _forget_removed(ctx: KernelContext) -> None:
    """Drop the people the committed message removed from the sender check (R-K34)."""
    for profile_id in ctx.removed_ids:
        ctx.services.db_senders.remove(profile_id)


def _undo_after_commit_work(ctx: KernelContext) -> None:
    """Forget the people the failed handler added; drop its Menú refreshes and jobs (R-K14, R-K24, D5)."""
    for person in ctx.added_people:
        ctx.services.db_senders.remove(person.profile_id)
    for person in ctx.dropped_people:
        ctx.services.db_senders.add(person)
    ctx.added_people.clear()
    ctx.dropped_people.clear()
    ctx.removed_ids.clear()
    ctx.text_changes.clear()
    ctx.setting_changes.clear()
    ctx.refresh_ids.clear()
    ctx.after_jobs.clear()
