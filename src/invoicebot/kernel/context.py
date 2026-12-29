"""The kernel's ``ModuleContext``: what one claimed message lets a module do (R-K8, R-K10, R-K13)."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime
from enum import Enum
from typing import Any

from psycopg import AsyncConnection

from invoicebot.channels.base import (
    BUTTONS_LABEL_MAX_CHARS,
    INTERACTIVE_BODY_MAX_CHARS,
    TEXT_MAX_CHARS,
    Button,
    ChannelName,
    Document,
    InboundMessage,
    Link,
    SenderRole,
)
from invoicebot.channels.sender_hash import sender_hash
from invoicebot.config.models import Config
from invoicebot.kernel import store
from invoicebot.kernel.access import areas_for
from invoicebot.kernel.config import JoinLimits
from invoicebot.kernel.live_settings import LiveSettings
from invoicebot.kernel.menu import EVERYONE, MenuSlot, module_entries, receipts_on
from invoicebot.kernel.people import DbSenders, hash_code
from invoicebot.kernel.registry import (
    AREA_TITLES,
    K_BOT,
    K_FILE,
    K_HOLD,
    K_WARNED,
    PRESS_CAPTURE,
    RECEIPTS_AREA,
    Focus,
    Module,
    ModuleState,
    Registry,
    TaskContext,
    area_list,
)
from invoicebot.kernel.setting_store import StoredSetting
from invoicebot.kernel.text_store import StoredText
from invoicebot.kernel.texts import LiveTexts
from invoicebot.kernel.texts_es import BUTTON_IS_INVOICE, RECEIPTS_HELP, RECEIPTS_OFF
from invoicebot.pipeline.outgoing import Addressee, outbound, queue_document, queue_message, queue_outbound

DEFAULT_CHANNEL: ChannelName = "telegram"


def heading(area: str, record: str | None = None) -> str:
    """The first line of a module message: the area title, plus ``· record`` once one is shown (R-K10).

    An empty record is treated like None (e.g. a purchase request not yet numbered): no dangling ``·``.
    """
    title = AREA_TITLES[area]
    return f"{title} · {record}" if record else title


def fit(body: str, buttons: tuple[Button, ...] = ()) -> str:
    """Cut ``body`` to what can be sent, ending in "…": no changed text may stop a message (R-A8)."""
    limit = INTERACTIVE_BODY_MAX_CHARS if buttons else TEXT_MAX_CHARS
    # Telegram counts UTF-16 units, so an emoji is two; "ignore" drops one cut in half.
    units = body.encode("utf-16-le")
    if len(units) <= 2 * limit:
        return body
    return f"{units[: 2 * (limit - 1)].decode('utf-16-le', 'ignore')}…"


def fit_buttons(buttons: tuple[Button, ...]) -> tuple[Button, ...]:
    """Cut each title to what a button holds and number a repeated one, which WhatsApp refuses (R-A24)."""
    seen: set[str] = set()
    fitted: list[Button] = []
    for button in buttons:
        title, number = _cut(button.title, BUTTONS_LABEL_MAX_CHARS), 1
        while title.casefold() in seen:
            number += 1
            suffix = f" {number}"
            title = _cut(button.title, BUTTONS_LABEL_MAX_CHARS - len(suffix)) + suffix
        seen.add(title.casefold())
        fitted.append(button.model_copy(update={"title": title}))
    return tuple(fitted)


def _cut(title: str, limit: int) -> str:
    return title if len(title) <= limit else f"{title[: limit - 1]}…"


#: The suffix of the copy handed to capture, so a redelivery of a press adds nothing (D4).
_CAPTURE_COPY_SUFFIX = "#k"


def capture_copy(msg: InboundMessage) -> InboundMessage:
    """Return the ``#k`` copy of ``msg`` that capture takes (D4)."""
    return msg.model_copy(update={"external_id": f"{msg.external_id}{_CAPTURE_COPY_SUFFIX}"})


class ReceiptTake(Enum):
    """What capture did with a receipt user's message (R-U3)."""

    #: Capture does not take this message from them, so the kernel answers it.
    REFUSED = "refused"
    TAKEN = "taken"
    #: Capture stored a plain text and said nothing: the kernel may send its help (E-D504).
    UNREAD = "unread"


#: Hand a receipt user's message to capture in the caller's transaction.
type ReceiptIntake = Callable[[AsyncConnection[Any], InboundMessage], Awaitable[ReceiptTake]]


@dataclass(frozen=True)
class KernelServices:
    """What the kernel shares across messages: database people, addresses, time zone and the Menú hook."""

    db_senders: DbSenders
    recipient_channel: Callable[[str], ChannelName]
    address_taken: Callable[[str, str], bool]
    timezone: str
    menu_slot: MenuSlot
    #: D4: capture's ``handle_inbound``, so "Es una factura" hands a file to it; None when not wired.
    capture: Callable[[AsyncConnection[Any], InboundMessage], Awaitable[object]] | None = None
    #: The modules' settings in use (R-A16).
    settings: LiveSettings = field(default_factory=lambda: LiveSettings(()))
    #: ``sender_hash_key``: keys the stored codes and sender digests (E-D222).
    code_key: str = field(kw_only=True, repr=False)
    #: The enabled modules and their texts, for a message built outside a module (R-K30, R-K33).
    registry: Registry = field(kw_only=True, default_factory=lambda: Registry.build([], frozenset()))
    join_limits: JoinLimits = field(kw_only=True, default_factory=JoinLimits)
    #: Capture for a receipt user (R-U3); None while the receipts module is off (R-U2).
    receipts: ReceiptIntake | None = field(kw_only=True, default=None)


def recipient_channel_for(cfg: Config, db_senders: DbSenders) -> Callable[[str], ChannelName]:
    """Build ``recipient_channel``: a database person's only channel, else the profile's preferred one."""

    def channel_of(profile_id: str) -> ChannelName:
        if db_senders.is_db(profile_id):
            return "telegram" if profile_id in db_senders.telegram_ids else "whatsapp"
        profile = cfg.profiles.get(profile_id)
        if profile is None:
            return DEFAULT_CHANNEL
        if profile.preferred_channel is not None:
            return profile.preferred_channel
        has_ids: list[ChannelName] = [c for c in ("telegram", "whatsapp") if profile.sender_id(c) is not None]
        return has_ids[0] if len(has_ids) == 1 else DEFAULT_CHANNEL

    return channel_of


def address_taken_for(cfg: Config, db_senders: DbSenders) -> Callable[[str, str], bool]:
    """Build ``address_taken`` over config profiles and the people in ``db_senders``.

    Inactive database people are not in ``db_senders``; the admin's number check asks the database too.
    """

    def taken(channel: str, sender_id: str) -> bool:
        if any(p.sender_id(channel) == sender_id for p in cfg.profiles.values()):
            return True
        return db_senders.resolve(channel, sender_id) is not None

    return taken


async def context_for(
    conn: AsyncConnection[Any],
    msg: InboundMessage,
    module: Module,
    focus: Focus | None,
    texts: LiveTexts,
    services: KernelServices,
) -> KernelContext:
    """Build ``msg``'s context with the sender's areas as of its arrival; the caller holds their lock."""
    granted = await store.granted_areas(conn, msg.profile_id, msg.received_at)
    return KernelContext(
        conn=conn,
        person=msg.profile_id,
        role=msg.sender_role,
        areas=areas_for(msg.sender_role, granted),
        now=msg.received_at,
        focus=focus,
        module=module,
        channel=msg.channel,
        texts=texts,
        services=services,
    )


@dataclass(eq=False)
class ButtonsSent:
    """Whether the message's handler answered the person with buttons: the mark of an open screen (R-K47)."""

    shown: bool = False


@dataclass(eq=False)
class KernelContext:
    """The context for one claimed message; every write lands in the caller's transaction.

    ``focus`` follows the handler's ``set_focus`` and ``close_focus`` calls, so the
    kernel can stamp the focus the handler leaves behind.
    """

    conn: AsyncConnection[Any]
    person: str
    role: SenderRole
    areas: frozenset[str]
    now: datetime
    focus: Focus | None
    module: Module
    channel: ChannelName
    texts: LiveTexts
    services: KernelServices
    refresh_ids: list[str] = field(default_factory=list)
    added_people: list[store.DbPerson] = field(default_factory=list)
    removed_ids: list[str] = field(default_factory=list)
    #: People as they were before an address was dropped, to put back when the message fails.
    dropped_people: list[store.DbPerson] = field(default_factory=list)
    #: Each job with the module that queued it, whose heading and texts it runs under.
    after_jobs: list[tuple[Module, Callable[[TaskContext], Awaitable[None]]]] = field(default_factory=list)
    text_changes: dict[str, StoredText | None] = field(default_factory=dict)
    setting_changes: dict[str, StoredSetting | None] = field(default_factory=dict)
    #: Set by ``reply``, shared with a hand-over's context: the front door reads it to find an open screen.
    buttons_sent: ButtonsSent = field(default_factory=ButtonsSent)

    @property
    def timezone(self) -> str:
        """The owner's time zone."""
        return self.services.timezone

    def address_taken(self, channel: str, sender_id: str) -> bool:
        """True when a config profile or a database person already uses this address (R-K19)."""
        return self.services.address_taken(channel, sender_id)

    async def notify(
        self,
        profile_id: str,
        text_id: str,
        *,
        record: str | None = None,
        buttons: tuple[Button, ...] = (),
        **values: object,
    ) -> None:
        """Queue the catalog text, under the area and ``record`` heading, to ``profile_id`` (R-K10)."""
        to = Addressee(self.services.recipient_channel(profile_id), profile_id)
        buttons = fit_buttons(buttons)
        body = fit(self._headed(text_id, record, values), buttons)
        await queue_message(self.conn, to, body, rule_id=text_id, buttons=buttons)

    async def send_file(self, profile_id: str, text_id: str, document: Document, **values: object) -> None:
        """Queue ``document``, captioned with the headed catalog text, to ``profile_id`` (R-U11, R-U19)."""
        to = Addressee(self.services.recipient_channel(profile_id), profile_id)
        caption = self._headed(text_id, None, values)[
            :INTERACTIVE_BODY_MAX_CHARS
        ]  # both channels cap a caption at 1024
        await queue_document(self.conn, to, document, caption=caption, rule_id=text_id)

    async def capture_button(self, msg: InboundMessage) -> Button | None:
        """Keep ``msg``'s file for "Es una factura" and return that button; None for a database person."""
        if not msg.attachments or self.focus is None or self.services.db_senders.is_db(self.person):
            return None
        pending = {"channel": msg.channel, "external_id": msg.external_id}
        await self.set_focus(self.focus.step, {**self.focus.state, K_FILE: pending})
        return Button(id=PRESS_CAPTURE, title=self.texts[BUTTON_IS_INVOICE])

    async def capture_file(self, msg: InboundMessage) -> None:
        """Hand ``msg``'s file to capture as the ``#k`` copy; nothing when capture is off (D4, R-G54)."""
        if self.services.capture is not None:
            await self.services.capture(self.conn, capture_copy(msg))

    def hash_code(self, code: str) -> str:
        """The digest to store for an invite or link code, never the code (E-D222)."""
        return hash_code(self.services.code_key, code)

    def sender_key(self, address: str) -> str:
        """The digest of ``<channel>:<address>`` that a request to join is kept under (R-K34)."""
        return sender_hash(self.services.code_key, address)

    async def welcome(self, to: ChannelName, person: store.DbPerson, areas: frozenset[str]) -> None:
        """Queue the new person's welcome on the channel they came from (K-007, K-008)."""
        addressee = Addressee(to, person.profile_id)
        await queue_welcome(self.conn, addressee, person.display_name, areas, self.services.registry)

    def refresh_menu(self, profile_id: str) -> None:
        """Remember ``profile_id`` for a Menú republish after the commit (R-K15)."""
        self.refresh_ids.append(profile_id)

    def refresh_all_menus(self) -> None:
        """Republish every Menú after the commit: a description changed (R-A3)."""
        self.refresh_ids.append(EVERYONE)

    def after_commit(self, job: Callable[[TaskContext], Awaitable[None]]) -> None:
        """Remember ``job`` to run after the message commits (D5)."""
        self.after_jobs.append((self.module, job))

    def module_on(self, name: str) -> bool:
        """Whether the module ``name`` is enabled (E-D292)."""
        return self.services.registry.has(name)

    def module_states(self) -> Mapping[str, ModuleState]:
        """Every module the bot has: on, off or why it did not start (R-A30)."""
        return self.services.registry.states()

    def hand_over(self, name: str) -> KernelContext:
        """This person's context as the enabled module ``name``, in the same transaction (E-D283).

        The focus is the other module's from now on: this context drops it, so the front door does
        not store it again over what the other module sets.
        """
        other = replace(self, module=self.services.registry.by_name(name))
        self.focus = None
        return other

    def person_added(self, person: store.DbPerson) -> None:
        """Let the sender check know ``person`` now, so a queued message to them can be delivered."""
        self.services.db_senders.add(person)
        self.added_people.append(person)

    def address_dropped(self, person: store.DbPerson) -> None:
        """Replace ``person`` in the sender check now, so the old address is unheard at once.

        A failed handler or commit puts the person back.
        """
        before = self.services.db_senders.get(person.profile_id)
        if before is not None:
            self.dropped_people.append(before)
        self.services.db_senders.add(person)

    def person_removed(self, profile_id: str) -> None:
        """Remember a removed person, to forget them once the message commits (R-K34)."""
        self.removed_ids.append(profile_id)

    def text_changed(self, text_id: str, row: StoredText | None) -> None:
        """Remember a saved or restored text, to use it once the message commits (E-D167)."""
        self.text_changes[text_id] = row

    @property
    def settings(self) -> LiveSettings:
        """Every enabled module's settings as they are now (R-A16)."""
        return self.services.settings

    def setting_changed(self, key: str, row: StoredSetting | None) -> None:
        """Remember a saved or restored setting, to use it once the message commits (E-D172)."""
        self.setting_changes[key] = row

    def _headed(self, text_id: str, record: str | None, values: Mapping[str, object]) -> str:
        return f"{heading(self.module.area, record)}\n{self.texts[text_id].format(**values)}"

    async def reply(
        self, text_id: str, *, buttons: tuple[Button, ...] = (), record: str | None = None, **values: object
    ) -> None:
        """Queue the catalog text under the area and ``record`` heading, with ``rule_id=text_id`` (R-K10)."""
        to = Addressee(self.channel, self.person)
        body = self._headed(text_id, record, values)
        buttons = fit_buttons(buttons)
        self.buttons_sent.shown = self.buttons_sent.shown or bool(buttons)
        await queue_message(self.conn, to, fit(body, buttons), rule_id=text_id, buttons=buttons)

    async def reply_file(self, text_id: str, document: Document) -> None:
        """Queue ``document`` to the chat the message came from, captioned with the headed text."""
        to = Addressee(self.channel, self.person)
        caption = self._headed(text_id, None, {})[:INTERACTIVE_BODY_MAX_CHARS]
        await queue_document(self.conn, to, document, caption=caption, rule_id=text_id)

    async def reply_link(self, text_id: str, link: Link, **values: object) -> None:
        """Queue the catalog text with one address button under it (D194)."""
        to = Addressee(self.channel, self.person)
        body = fit(self._headed(text_id, None, values), ())
        await queue_outbound(self.conn, outbound(to, body, rule_id=text_id, links=(link,)))

    async def set_focus(self, step: str, state: dict[str, Any]) -> None:
        """Open or move the person's focus to ``step`` of this module (R-K8)."""
        if self.focus is not None and K_FILE in self.focus.state and K_FILE not in state:
            state = {
                **state,
                K_FILE: self.focus.state[K_FILE],
            }  # R-G26: a module cannot drop the pending file
        state = {
            key: value for key, value in state.items() if key not in (K_WARNED, K_BOT, K_HOLD)
        }  # activity: a new clock
        await store.set_focus(self.conn, self.person, self.module.name, step, state, self.now)
        self.focus = Focus(module=self.module.name, step=step, state=state, last_activity_at=self.now)

    async def close_focus(self) -> None:
        """End the person's focus, when it is this module's: a press never ends another module's (R-K8)."""
        if self.focus is not None and self.focus.module != self.module.name:
            return
        await store.close_focus(self.conn, self.person)
        self.focus = None

    async def audit(self, action: str, subject: str, detail: dict[str, Any]) -> None:
        """Write one audit row for a change this person made through this module (R-K13)."""
        entry = store.AuditEntry(self.person, self.module.name, action, subject, detail)
        await store.audit(self.conn, self.now, entry)


async def queue_welcome(
    conn: AsyncConnection[Any], to: Addressee, name: str, areas: frozenset[str], registry: Registry
) -> None:
    """Greet a new person: ``K-018`` for a receipt user, else ``K-007`` with their commands (R-U8).

    ``K-019`` replaces ``K-018`` while receipts are off (R-U2).

    A receipt user with another module's commands too gets ``K-007``. ``K-008`` is for areas that
    have neither.
    """
    held = areas_for("sender", areas)
    entries = module_entries(registry, held)
    if entries and (RECEIPTS_AREA not in areas or module_entries(registry, held - {RECEIPTS_AREA})):
        rule_id = "K-007"
        text = registry.texts[rule_id].format(
            name=name, commands=", ".join("/" + command for command, _ in entries)
        )
    elif RECEIPTS_AREA in areas:
        rule_id = RECEIPTS_HELP if receipts_on(registry) else RECEIPTS_OFF
        text = registry.texts[rule_id]
    else:
        rule_id = "K-008"
        text = registry.texts[rule_id].format(name=name, areas=area_list(areas, registry.texts))
    await queue_message(conn, to, fit(text), rule_id=rule_id)
