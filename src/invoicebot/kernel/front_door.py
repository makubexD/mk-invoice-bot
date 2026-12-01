"""The front door: whether a module takes an inbound message, and running it when one does.

``decide`` is the pure claim decision (R-K6, R-K8); ``FrontDoor`` runs a claimed message
with capture's per-message guarantees (R-K7, R-K12, R-K14).
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import timedelta
from typing import Any, Literal

from psycopg import AsyncConnection

from invoicebot.channels.base import InboundMessage
from invoicebot.kernel import store
from invoicebot.kernel.access import areas_for
from invoicebot.kernel.context import DEFAULT_CHANNEL, KernelContext, KernelServices
from invoicebot.kernel.menu import MenuSlot, module_entries
from invoicebot.kernel.people import DbSenders
from invoicebot.kernel.registry import AREA_TITLES, Focus, Module, Registry, command_word
from invoicebot.pipeline.intake import LOCK_PREFIX
from invoicebot.pipeline.outgoing import Addressee, queue_message
from invoicebot.store.invoices import touch_window
from invoicebot.store.messages import store_inbound

logger = logging.getLogger(__name__)

#: The per-sender lock capture takes too, so a module and capture never interleave (R-K7).
#: It must stay the same statement and key as ``pipeline.intake``'s lock.
_LOCK_SQL = "SELECT pg_advisory_xact_lock(hashtext(%s))"

#: The step a focus starts at when another module's command takes it over (R-K8).
FOCUS_START = "start"

_NO_ACCESS = "K-002"
_MODULE_FAILED = "K-001"
_DB_PERSON_COMMANDS = "K-005"
_DB_PERSON_NO_AREAS = "K-006"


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
    reason: Literal["command", "button", "focus"]


type Decision = Pass | PassAndCloseFocus | Claim


def _focus_decision(msg: InboundMessage, registry: Registry, focus: Focus, timeout: timedelta) -> Decision:
    if msg.received_at - focus.last_activity_at > timeout:
        return Pass()
    stale = focus.module not in {module.name for module in registry.modules}
    if msg.attachments or stale:
        return PassAndCloseFocus()
    return Claim(registry.by_name(focus.module), "focus")


def decide(
    msg: InboundMessage,
    registry: Registry,
    focus: Focus | None,
    timeout: timedelta,
    bot_commands: frozenset[str],
) -> Decision:
    """Decide who handles ``msg``; "now" is ``msg.received_at``.

    Order: a button press, a module command, a bot command, then an open and fresh focus (R-K6, R-K8).
    """
    if msg.button_id is not None:
        module = registry.by_button(msg.button_id)
        return Pass() if module is None else Claim(module, "button")
    if msg.attachments:
        # R-K6, R-K8: in E1a every file is capture's, even when its caption starts with a module command.
        return Pass() if focus is None else PassAndCloseFocus()
    module = registry.by_command(msg.text)
    if module is not None:
        return Claim(module, "command")
    if command_word(msg.text) in bot_commands:
        return Pass() if focus is None else PassAndCloseFocus()
    if focus is None:
        return Pass()
    return _focus_decision(msg, registry, focus, timeout)


@dataclass(frozen=True)
class FrontDoor:
    """Claims module messages before capture sees them (E-D001).

    ``texts`` is the merged catalog (``merge(registry.catalogs())``). ``db_senders`` names the
    database people, whom the door never lets reach capture (R-K21).
    """

    registry: Registry
    focus_timeout: timedelta
    texts: Mapping[str, str]
    db_senders: DbSenders | None = None

    async def __call__(self, conn: AsyncConnection[Any], msg: InboundMessage) -> bool:
        """Run ``msg`` through a module and return True, or return False with the connection idle."""
        async with conn.transaction():
            focus = await store.get_focus(conn, msg.profile_id)
        decision = decide(msg, self.registry, focus, self.focus_timeout, self.registry.bot_commands)
        if isinstance(decision, Pass | PassAndCloseFocus):
            return await self._capture_or_db_person(
                conn, msg, close_focus=isinstance(decision, PassAndCloseFocus)
            )
        async with conn.transaction():
            await self._run(conn, msg, decision)
        return True

    async def _capture_or_db_person(
        self, conn: AsyncConnection[Any], msg: InboundMessage, *, close_focus: bool
    ) -> bool:
        """Answer a database person here (True); for anyone else end a stale focus and return False."""
        is_db_person = self.db_senders is not None and self.db_senders.is_db(msg.profile_id)
        if close_focus:
            async with conn.transaction():
                await store.close_focus(conn, msg.profile_id)
        if not is_db_person:
            return False
        async with conn.transaction():
            await self._answer_db_person(conn, msg)
        return True

    async def _answer_db_person(self, conn: AsyncConnection[Any], msg: InboundMessage) -> None:
        """Reply K-005 with the person's commands, or K-006 when they have none (R-K21)."""
        await conn.execute(_LOCK_SQL, (LOCK_PREFIX + msg.profile_id,))
        if not await store_inbound(conn, msg):
            return
        await touch_window(conn, msg.channel, msg.profile_id, msg.received_at)
        granted = await store.granted_areas(conn, msg.profile_id, msg.received_at)
        entries = module_entries(self.registry, areas_for("sender", granted))
        to = Addressee(msg.channel, msg.profile_id)
        if not entries:
            await queue_message(conn, to, self.texts[_DB_PERSON_NO_AREAS], rule_id=_DB_PERSON_NO_AREAS)
            return
        commands = ", ".join("/" + name for name, _ in entries)
        text = self.texts[_DB_PERSON_COMMANDS].format(commands=commands)
        await queue_message(conn, to, text, rule_id=_DB_PERSON_COMMANDS)

    async def _run(self, conn: AsyncConnection[Any], msg: InboundMessage, claim: Claim) -> None:
        """Lock, deduplicate, refresh the window, check the area, then run the handler (R-K7, R-K12)."""
        await conn.execute(_LOCK_SQL, (LOCK_PREFIX + msg.profile_id,))
        if not await store_inbound(conn, msg):
            return
        await touch_window(conn, msg.channel, msg.profile_id, msg.received_at)
        ctx = await self._context(conn, msg, claim.module)
        if claim.module.area not in ctx.areas:
            await ctx.reply(_NO_ACCESS, area=AREA_TITLES[claim.module.area])
            if claim.reason == "focus":
                # The area was taken during the focus; end it so the next text is capture's (R-K8).
                await ctx.close_focus()
            return
        if claim.reason == "command" and ctx.focus is not None and ctx.focus.module != claim.module.name:
            await ctx.set_focus(FOCUS_START, {})
        if await _handle_safely(ctx, msg) and ctx.focus is not None:
            await ctx.set_focus(ctx.focus.step, ctx.focus.state)

    async def _context(
        self, conn: AsyncConnection[Any], msg: InboundMessage, module: Module
    ) -> KernelContext:
        """Build the context under the lock, so the focus and grants are current."""
        granted = await store.granted_areas(conn, msg.profile_id, msg.received_at)
        return KernelContext(
            conn=conn,
            person=msg.profile_id,
            role=msg.sender_role,
            areas=areas_for(msg.sender_role, granted),
            now=msg.received_at,
            focus=await self._live_focus(conn, msg),
            module=module,
            channel=msg.channel,
            texts=self.texts,
            services=self._services(),
        )

    def _services(self) -> KernelServices:
        """Placeholder services until Step 9 gives the door the real ones (no config here yet)."""
        # shortcut: Step 9 replaces db_senders with real services; until then no module calls notify.
        senders = self.db_senders if self.db_senders is not None else DbSenders()
        return KernelServices(senders, lambda _id: DEFAULT_CHANNEL, lambda _c, _s: False, "UTC", MenuSlot())

    async def _live_focus(self, conn: AsyncConnection[Any], msg: InboundMessage) -> Focus | None:
        """The person's focus, or None once timed out, so a late button press can't revive it (R-K8)."""
        focus = await store.get_focus(conn, msg.profile_id)
        if focus is None or msg.received_at - focus.last_activity_at > self.focus_timeout:
            return None
        return focus


async def _handle_safely(ctx: KernelContext, msg: InboundMessage) -> bool:
    """Run the handler in a savepoint; on an error roll it back and send ``K-001`` (R-K14)."""
    step = ctx.focus.step if ctx.focus is not None else None
    try:
        async with ctx.conn.transaction():
            await ctx.module.handle(ctx, msg)
    except Exception as exc:  # R-K14: any module failure is contained here, logged and answered
        # The error type only: a database or format error can echo row values (people, RUCs).
        logger.error(
            "ERP module %s failed at step %s",
            ctx.module.name,
            step,
            extra={"erp_module": ctx.module.name, "step": step, "error_type": type(exc).__name__},
        )
        await ctx.reply(_MODULE_FAILED)
        return False
    return True
