"""The module registry: validates ERP modules and finds the one that owns a command or a button (E-D008)."""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from functools import cached_property
from typing import TYPE_CHECKING, Any, Literal, Protocol, runtime_checkable

from psycopg import AsyncConnection

from invoicebot.channels.base import Button, ChannelName, Document, InboundMessage, Link, SenderRole
from invoicebot.kernel.idle_settings import IdleHost, idle_section
from invoicebot.kernel.igv import igv_section
from invoicebot.kernel.live_settings import LiveSection, LiveSettings
from invoicebot.kernel.mail import ReadMail
from invoicebot.kernel.notices import notice_section
from invoicebot.kernel.report_format import report_section
from invoicebot.kernel.setting_store import StoredSetting
from invoicebot.kernel.text_store import StoredText
from invoicebot.kernel.texts import Catalog, LiveTexts
from invoicebot.kernel.texts_es import AND, KERNEL, NO_AREAS
from invoicebot.ops.daily import DailyTime as DailyTime  # modules name it from here (R-C2)

if TYPE_CHECKING:
    from invoicebot.kernel.store import DbPerson

AREAS = (
    "admin",
    "ventas",
    "compras",
    "embarques",
    "catalogo",
    "gastos",
    "recibos",
    "contenedor",
    "colaborador",
)
#: The areas of the business, without ``admin``: what K-009 names.
BUSINESS_AREAS = tuple(area for area in AREAS if area != "admin")
#: A person who holds this sends receipts to capture (R-U1).
RECEIPTS_AREA = "recibos"
#: The customer's representative: an outsider who only answers about their containers (R-E5).
CONTAINER_AREA = "contenedor"
#: The partner's collaborator: an outsider who works in the partner desk (R-PD1).
PARTNER_AREA = "colaborador"
#: Areas that open no module of their own, only what a module names in its ``GuestAccess``. K-009
#: never names them, and alone they are answered as a person with no area (R-E5).
GUEST_AREAS = frozenset({CONTAINER_AREA, PARTNER_AREA})
#: What a cover passes on (R-K23). Never receipts, filed under the sender's name (R-U1), nor a
#: guest area, which is a person's own link to a customer (R-E5).
COVER_AREAS = tuple(area for area in BUSINESS_AREAS if area not in GUEST_AREAS | {RECEIPTS_AREA})
#: The areas whose modules send notices and have lines in the daily summary (R-Q5), in its order.
NOTICE_AREAS = ("ventas", "compras", "gastos")
#: What an invite grants (R-K22). Not ``catalogo``: an invite link works for whoever opens it (R-C1);
#: never ``colaborador``: it is given by the owner, an invite is not offered (R-PD1).
INVITE_AREAS = tuple(area for area in BUSINESS_AREAS if area != "catalogo" and area != PARTNER_AREA)
AREA_TITLES = {
    "admin": "Admin",
    "ventas": "Ventas",
    "compras": "Compras",
    "embarques": "Embarques",
    "catalogo": "Catálogo",
    "gastos": "Gastos",
    "recibos": "Recibos",
    "contenedor": "Contenedor",
    "colaborador": "Colaborador",
}


def area_list(areas: frozenset[str] | Sequence[str], texts: Mapping[str, str]) -> str:
    """The area titles in their fixed order joined "Ventas, Compras y Embarques", or "sin áreas"."""
    titles = [AREA_TITLES[area] for area in AREAS if area in areas]
    if not titles:
        return texts[NO_AREAS]
    if len(titles) == 1:
        return titles[0]
    return f"{', '.join(titles[:-1])} {texts[AND]} {titles[-1]}"


_PREFIX = re.compile(r"[a-z]{2,10}_")
_KERNEL_PREFIX = "k_"
#: R-G26: the focus state key holding the file a person sent at a step that takes none.
K_FILE = "k_file"
#: R-K47: the focus state key counting the warnings sent to an idle step; any activity drops it.
K_WARNED = "k_warned"
#: R-K47: the minutes "Necesito más tiempo" holds the clock for; the due test adds them to the activity stamp.
K_HOLD = "k_hold"
#: R-K47: the ids of the two buttons of every warning.
PRESS_IDLE_HERE = "k_idle_here"
PRESS_IDLE_MORE = "k_idle_more"
#: R-K47: marks a focus the bot opened itself (a reminder); the sweep leaves it until the person acts.
K_BOT = "k_bot"
#: R-K47: marks a step whose person has work of the bot running (after-commit jobs); no clock runs until the
#: jobs end or the step moves.
K_WORKING = "k_working"
#: The text a person gets when a module fails (R-K14).
K_MODULE_FAILED = "K-001"

#: The step of a focus that only keeps the pending file: no text or new file goes to its module (R-G26).
PARKED_STEP = "k_parked"
#: R-G26: the ids of the file question's answer buttons.
PRESS_PREFIX = "k_fq_"
PRESS_ATTACH = "k_fq_att"
PRESS_CAPTURE = "k_fq_cap"
PRESS_DROP = "k_fq_drop"
_TASK_KEY = re.compile(r"[a-z_]{1,30}")


@dataclass(frozen=True)
class MenuEntry:
    """One command of a module: its name (no slash) and what the Menú says beside it.

    ``description`` is the id of a catalog text, so the admin can change it; words that are no id are shown
    as they are.
    """

    name: str
    description: str


@dataclass(frozen=True)
class Focus:
    """The one module conversation a person has open: module, step, its state and last activity."""

    module: str
    step: str
    state: dict[str, Any]
    last_activity_at: datetime


class ModuleContext(Protocol):
    """What the kernel hands a module handler for one claimed message.

    ``conn`` is inside the message's transaction; the module never commits it. ``now`` is the
    message's ``received_at`` (E-D007), never a Python clock.
    """

    conn: AsyncConnection[Any]
    person: str
    role: SenderRole
    module: Module
    #: The channel this message came by.
    channel: ChannelName
    areas: frozenset[str]
    now: datetime
    focus: Focus | None

    @property
    def timezone(self) -> str:
        """The owner's time zone, for dates a module shows or reads."""

    @property
    def texts(self) -> LiveTexts:
        """Every ERP text as it is sent now (admin spec R-A3)."""

    async def welcome(self, to: ChannelName, person: DbPerson, areas: frozenset[str]) -> None:
        """Greet a person this message let in, on their channel (R-K33)."""

    def hash_code(self, code: str) -> str:
        """The digest to store for an invite or link code, never the code (E-D222)."""

    def address_taken(self, channel: str, sender_id: str) -> bool:
        """True when a config profile or a database person already uses this address on ``channel``."""

    async def send_file(self, profile_id: str, text_id: str, document: Document, **values: object) -> None:
        """Queue ``document`` to ``profile_id`` with the catalog text as its caption (R-U11)."""
        ...

    async def reply_file(self, text_id: str, document: Document) -> None:
        """Queue ``document`` to the chat the message came from, with the catalog text as its caption."""
        ...

    async def notify(
        self,
        profile_id: str,
        text_id: str,
        *,
        record: str | None = None,
        buttons: tuple[Button, ...] = (),
        **values: object,
    ) -> None:
        """Queue the catalog text with the area (and ``record``) heading to ``profile_id``'s channel.

        ``buttons`` travel with the message (E-D290).
        """

    async def capture_button(self, msg: InboundMessage) -> Button | None:
        """Keep ``msg``'s file for "Es una factura" and return that button; None for a database person."""

    async def capture_file(self, msg: InboundMessage) -> None:
        """Hand ``msg``'s file to capture as the ``#k`` copy (R-G54)."""

    def refresh_all_menus(self) -> None:
        """Republish every person's Menú after the commit (R-A3)."""

    def refresh_menu(self, profile_id: str) -> None:
        """Ask for ``profile_id``'s Telegram Menú to be republished after the commit."""

    def sender_key(self, address: str) -> str:
        """The digest of ``<channel>:<address>`` that a request to join is kept under."""

    def person_added(self, person: DbPerson) -> None:
        """Make a just-added database person known to the sender check at once."""

    def address_dropped(self, person: DbPerson) -> None:
        """Have the sender check forget an address ``person`` no longer has, at once (R-K37)."""

    def person_removed(self, profile_id: str) -> None:
        """Have the sender check forget a removed person after the commit (R-K34)."""

    @property
    def settings(self) -> LiveSettings:
        """Every enabled module's settings as they are now (admin spec R-A16)."""

    def setting_changed(self, key: str, row: StoredSetting | None) -> None:
        """Use ``row`` (None: the host value) for ``key`` once this message commits (E-D172)."""

    def text_changed(self, text_id: str, row: StoredText | None) -> None:
        """Use ``row`` (None: the default) for ``text_id`` once this message commits (E-D167)."""

    async def reply(
        self, text_id: str, *, buttons: tuple[Button, ...] = (), record: str | None = None, **values: object
    ) -> None:
        """Queue the catalog text with its area (and ``record``) heading and ``rule_id=text_id``."""

    async def reply_link(self, text_id: str, link: Link, **values: object) -> None:
        """Queue the catalog text with one address button under it."""

    def after_commit(self, job: Callable[[TaskContext], Awaitable[None]]) -> None:
        """Run ``job`` after this message commits; a failed handler drops it (D5)."""

    def module_on(self, name: str) -> bool:
        """Whether the module ``name`` is enabled (E-D292)."""

    def module_states(self) -> Mapping[str, ModuleState]:
        """Every module the bot has: on, off or why it did not start (R-A30)."""

    def hand_over(self, name: str) -> ModuleContext:
        """The same person's context as the enabled module ``name``, which takes the focus (E-D283)."""

    async def set_focus(self, step: str, state: dict[str, Any]) -> None:
        """Open or move the person's focus on this module."""

    async def close_focus(self) -> None:
        """End the person's focus when it is this module's; another module's stays open (R-K8)."""

    async def audit(self, action: str, subject: str, detail: dict[str, Any]) -> None:
        """Write one audit row for a change, in the same transaction (R-K13)."""


class Handler(Protocol):
    """A module's entry point for a message the front door claimed for it."""

    async def __call__(self, ctx: ModuleContext, msg: InboundMessage) -> None: ...


class TaskContext(Protocol):
    """What the kernel hands a module's daily task (R-C21).

    Every write goes through a connection from ``transaction()``; ``notify`` queues in the
    caller's ``conn`` and never commits, so a message exists only if its transaction does.
    """

    owner: str

    @property
    def timezone(self) -> str:
        """The owner's time zone, for the dates a task reads."""

    @property
    def texts(self) -> LiveTexts:
        """Every ERP text as it is sent now (admin spec R-A3)."""

    @property
    def settings(self) -> LiveSettings:
        """Every enabled module's settings as they are now (admin spec R-A16)."""

    def transaction(self) -> AbstractAsyncContextManager[AsyncConnection[Any]]:
        """Open a connection in a transaction that commits when the ``with`` body ends without error."""

    def now(self) -> datetime:
        """The current time, aware."""

    def as_module(self, name: str) -> TaskContext | None:
        """This task's context as the module ``name``, for its notices; None while it is off (E-D292)."""

    async def notify(
        self,
        conn: AsyncConnection[Any],
        profile_id: str,
        text_id: str,
        *,
        record: str | None = None,
        buttons: tuple[Button, ...] = (),
        **values: object,
    ) -> None:
        """Queue the catalog text with the area (and ``record``) heading to ``profile_id``'s channel.

        ``buttons`` travel with the message (R-G20).
        """

    async def notify_links(
        self,
        conn: AsyncConnection[Any],
        profile_id: str,
        text_id: str,
        links: tuple[Link, ...],
        *,
        record: str | None = None,
        **values: object,
    ) -> None:
        """Queue the catalog text with the area (and ``record``) heading to ``profile_id``'s channel.

        ``links`` travel with the message, as the one of ``ModuleContext.reply_link`` does (D194, E-D861).
        """

    async def open_focus(
        self, conn: AsyncConnection[Any], profile_id: str, step: str, state: dict[str, Any]
    ) -> bool:
        """Put ``profile_id`` in this module's focus at ``step`` unless a live one is open; say if it did.

        Takes the person's intake lock first, so it never interleaves with a message (R-G32, R-K8).
        The focus is marked ``k_bot``: the idle sweep leaves it until the module moves the step (R-K47).
        """

    async def holders(self, conn: AsyncConnection[Any], area: str) -> tuple[str, ...]:
        """Return the profile ids that hold ``area`` now, each once (R-K11)."""

    async def message_context(self, conn: AsyncConnection[Any], msg: InboundMessage) -> ModuleContext:
        """Return a context to answer ``msg`` in ``conn``, for a job it left with ``after_commit``.

        Takes the person's intake lock in ``conn`` and holds it to the commit, so call it after any
        slow work. ``focus`` is None unless it is still this module's; one that timed out while the job
        waited is still given. Only answer, audit and move the focus with it: ``after_commit``,
        ``refresh_menu``, ``person_added``, ``text_changed`` and ``setting_changed`` are not honored here.
        """


@dataclass(frozen=True)
class ModuleTask:
    """A module's task that runs once per local date after ``at`` in the owner's time zone."""

    key: str
    at: DailyTime
    run: Callable[[TaskContext], Awaitable[None]]


#: The folder under the data directory that keeps the claimed files (R-U9).
RECEIPTS_FOLDER = "receipts"


@dataclass(frozen=True)
class ReadReceipt:
    """What capture read from a receipt user's document, for the module that claims it (R-U9)."""

    invoice_id: int
    sender: str
    ruc: str
    tipo: str
    serie: str
    numero: str
    vendor: str
    total: Decimal
    currency: str
    sha256: str
    #: The kept copy, a name under the module's folder in the data directory.
    file_name: str
    mime: str
    #: Another person's capture invoice holds this document (R-U17).
    seen_in_capture: bool
    #: The sender typed the type, issuer, number or total over what was read.
    typed_by_sender: bool = False
    #: SUNAT was asked and did not confirm the document.
    sunat_unconfirmed: bool = False


@dataclass(frozen=True)
class PeriodicTask:
    """A module's task that runs again ``every`` interval while the app is up (E-D050)."""

    key: str
    every: timedelta
    run: Callable[[TaskContext], Awaitable[None]]


@dataclass(frozen=True)
class FileSteps:
    """The focus steps of a module that take a file (R-G26).

    ``record`` identifies the record a file at another step would join, or None when the focus has none;
    ``named`` words it for the question with the texts in use ("el gasto G-2026-11-14"); ``attach_step`` is
    the step that attaches such a file. With ``ask_elsewhere`` off, a file at another step goes to capture
    as if the module took none. With ``zips``, a .zip sent at a file step reaches the module as its attachment
    (R-G55). ``takes_none`` says a focus outside ``steps`` takes no file now, so a
    capture person's file goes to capture with no question (R-G26). Focus state keys starting with ``k_``
    belong to the kernel.
    """

    steps: frozenset[str]
    record: Callable[[Focus], str | None]
    attach_step: str
    named: Callable[[str, Mapping[str, str]], str] | None = None
    ask_elsewhere: bool = True
    zips: bool = False
    takes_none: Callable[[AsyncConnection[Any], Focus], Awaitable[bool]] | None = None


@dataclass(frozen=True)
class FileOffer:
    """A module's question about a file sent with no step open, and how it files one (R-G54).

    ``recognise`` gives the values of the question, or None when the file is not the module's. ``take``
    files it as at the module's own step. The other fields are the text ids and the ``record`` heading.

    ``kinds`` are the attachment kinds the offer covers. ``capture_button`` is the text id of the button
    that hands the file to capture (default "Es una factura"). ``eligible``, when given, is asked by the
    front door first, with the message and the idle window; only a true answer holds the file for this
    module, and a failing check says no. ``keep_on_failure``: a ``take`` that fails (``K-001``) leaves the
    held row and its question, so the person can tap again; by default the file goes to capture.
    """

    recognise: Callable[[TaskContext, InboundMessage], Awaitable[Mapping[str, object] | None]]
    take: Handler
    question: str
    yes: str
    released: str
    record: str
    kinds: frozenset[str] = frozenset({"pdf"})
    capture_button: str | None = None
    eligible: Callable[[AsyncConnection[Any], InboundMessage, timedelta], Awaitable[bool]] | None = None
    keep_on_failure: bool = False


@dataclass(frozen=True)
class SummaryScope:
    """Whose summary is being built; ``everyone`` is True for an admin, who sees every record (R-Q5)."""

    person: str
    everyone: bool
    settings: LiveSettings
    #: The texts as they are sent now and the owner's time zone, for a line built from both.
    texts: Mapping[str, str] = field(default_factory=dict)
    timezone: str = "UTC"


@dataclass(frozen=True)
class SummaryLine:
    """One sentence of a module's summary: a text of its catalog and that text's values."""

    text_id: str
    values: Mapping[str, object] = field(default_factory=dict)


@dataclass(frozen=True)
class PendingItem:
    """One open record: the row's title and the module's button that opens it."""

    title: str
    button_id: str


class SummarySource(Protocol):
    """What a module has open, for the daily summary and "Ver pendientes" (R-Q5).

    Both read only, in the caller's transaction, and cover only ``scope.person``'s records unless
    ``scope.everyone``. A settled record is in neither.
    """

    async def lines(self, conn: AsyncConnection[Any], scope: SummaryScope) -> Sequence[SummaryLine]:
        """Return the module's sentences for the summary; none when it has nothing open."""
        ...

    async def pending(self, conn: AsyncConnection[Any], scope: SummaryScope) -> Sequence[PendingItem]:
        """Return the open records as they are now."""
        ...


@dataclass(frozen=True)
class GuestAccess:
    """What a holder of ``area``, a guest area, may use of another area's module (R-E5).

    Everything not named here is refused. ``button_prefixes`` are the presses they may make and
    ``text_ids`` the messages they may receive. ``may_press(conn, profile_id, button_id)`` decides
    each press for that person and record, in the message's transaction: False when unsure.
    """

    area: str
    button_prefixes: tuple[str, ...]
    text_ids: frozenset[str]
    may_press: Callable[[AsyncConnection[Any], str, str], Awaitable[bool]]


@dataclass(frozen=True)
class MailSend:
    """One mail the bot sends for a module's record; ``sent_by`` is who pressed send."""

    send_id: str
    record: str
    sent_by: str
    #: On a bounce, the addresses delivery failed for: a copy can fail while the mail arrives.
    failed_to: tuple[str, ...] = ()
    #: On a bounce, the report says every failed address does not exist.
    address_unknown: bool = False
    #: On ``failed``, the kernel text that says why when the mail was held back on purpose (the
    #: send switch, the recipient list): it stays a Gmail draft and is not tried again.
    held_text: str | None = None


class MailHandler(Protocol):
    """What a module does about its record's mail (R-Q9 to R-Q11).

    Every method writes in the caller's transaction and never commits; ``task`` is the module's own,
    for its notices. A raised error rolls the whole of it back and the kernel calls again later.
    """

    async def sent(self, task: TaskContext, conn: AsyncConnection[Any], send: MailSend) -> None:
        """The mail left. Called once for each send."""
        ...

    async def failed(self, task: TaskContext, conn: AsyncConnection[Any], send: MailSend) -> None:
        """The mail did not leave and will not be tried again: leave the record as it was and say so."""
        ...

    async def message(
        self, task: TaskContext, conn: AsyncConnection[Any], record: str, mail: ReadMail
    ) -> bool | None:
        """A new message of the record's thread: a reply, or one :attr:`~ReadMail.sent` from Gmail.

        Returns False when the module does not take it, and the keepers get it then; None or True
        means it was taken.
        """
        ...

    async def bounced(self, task: TaskContext, conn: AsyncConnection[Any], send: MailSend) -> None:
        """A mail that left could not be delivered."""
        ...


@runtime_checkable
class MailClaimer(Protocol):
    """The optional hook of a :class:`MailHandler` for a message in no registered thread (R-Q10).

    The company's own mail and delivery reports are never offered, and everything in ``mail`` that
    :class:`~ReadMail` calls untrusted stays so.
    """

    async def claim(self, task: TaskContext, conn: AsyncConnection[Any], mail: ReadMail) -> bool:
        """Say whether the module takes the message, writing in the caller's transaction only if so."""
        ...


@dataclass(frozen=True)
class WayBack:
    """What a module says about a focus that went idle (R-K47).

    ``place`` completes "Sigo en ..." and "Estabas en ...": the module and, when the step has one, the record
    and what is missing ("Gastos, en el gasto G-2026-11-01: falta la constancia"). ``back`` completes "para
    seguir, ..." ("escribe /gastos"). ``buttons`` (at most 3, each a press of the module that opens a record
    on its own) go with the closing message.
    """

    place: str
    back: str
    buttons: tuple[Button, ...] = ()


#: A module's way back for a focus, read only; None leaves it to the kernel's fallback.
type WayBackFn = Callable[[AsyncConnection[Any], Focus, Mapping[str, str]], Awaitable[WayBack | None]]


@dataclass(frozen=True)
class Module:
    """An ERP module as the kernel sees it: identity, area, Menú, button prefix, handler, texts, tasks."""

    name: str
    area: str
    title: str
    commands: tuple[MenuEntry, ...]
    button_prefix: str
    handle: Handler
    catalog: Catalog
    daily: tuple[ModuleTask, ...] = ()
    files: FileSteps | None = None
    settings: LiveSection[Any] | None = None
    periodic: tuple[PeriodicTask, ...] = ()
    #: Steps where typed text is an answer even when it starts like a command (admin spec R-A23).
    text_steps: frozenset[str] = frozenset()
    summary: SummarySource | None = None
    #: The area whose holders read ``summary``, when it is not the module's own (E-D496).
    summary_area: str | None = None
    #: What the module does about its records' mail, when it sends any (R-Q10).
    mail: MailHandler | None = None
    #: Brings the records up to date before the day's summaries are written, given the owner's
    #: local time (E-D150). It runs on every pass after the summary hour: a repeat changes nothing.
    before_summary: Callable[[AsyncConnection[Any], datetime], Awaitable[None]] | None = None
    #: It works with the IGV rate, so the kernel offers that setting (E-D268).
    reads_igv: bool = False
    #: Writes dates in its documents or notices: the kernel declares the date format setting for it.
    reads_date_format: bool = False
    #: What holders of a guest area may use of it; None refuses them everything (R-E5).
    guest: GuestAccess | None = None
    #: Records what capture read from a receipt user's document, in the caller's transaction (R-U9).
    take_claim: Callable[[AsyncConnection[Any], ReadReceipt], Awaitable[None]] | None = None
    #: Asks about a file sent with no step open and files it if the person says so (R-G54).
    offer: FileOffer | None = None
    #: Says where an idle focus of the module was and how to pick it up (R-K47); None: the fallback.
    way_back: WayBackFn | None = None


#: Why a module did not start: a key is missing, unknown or has a bad value, another module is
#: needed, something is missing on the server, or ``enabled`` names no module.
type ProblemKind = Literal["missing", "unknown_key", "invalid", "needs", "server", "unknown"]


@dataclass(frozen=True, slots=True)
class ModuleProblem:
    """Why one module is off. ``names`` are keys or module names, never a value of the file."""

    kind: ProblemKind
    names: tuple[str, ...] = ()


#: A module as the admin sees it: running, not asked for, or why it did not start (R-A30).
type ModuleState = Literal["on", "off"] | ModuleProblem


class TaskDegraded(Exception):
    """A run left work undone for a lasting reason (Drive refused, a mailbox needs signing in).

    A task raises it at the end of the run, after the rest of its work, so ``repeat`` counts the run as
    a failure and the third one in a row tells the admins (BR-O08).
    A daily task may raise it too: its first failure sends BR-O06. The text never holds personal data.
    """


class ModuleOff(ValueError):
    """A factory's refusal; the message is for the log and ``problem`` for the admin."""

    def __init__(self, message: str, kind: ProblemKind = "server", names: tuple[str, ...] = ()) -> None:
        super().__init__(message)
        self.problem = ModuleProblem(kind, names)


def _check_prefixes(modules: Iterable[Module]) -> None:
    prefixes: list[str] = []
    for module in modules:
        prefix = module.button_prefix
        if not _PREFIX.fullmatch(prefix):
            raise ValueError(f"button prefix {prefix!r} of {module.name} must match [a-z]{{2,10}}_")
        if prefix == _KERNEL_PREFIX:
            raise ValueError(f"button prefix {prefix!r} of {module.name} is reserved for the kernel")
        for other in prefixes:
            if prefix.startswith(other) or other.startswith(prefix):
                raise ValueError(f"button prefixes {other!r} and {prefix!r} overlap ({module.name})")
        prefixes.append(prefix)


def _check_identity(modules: Iterable[Module]) -> None:
    names: set[str] = set()
    for module in modules:
        if module.name in names:
            raise ValueError(f"duplicate module name {module.name!r}")
        names.add(module.name)
        if module.area not in AREAS:
            raise ValueError(f"module {module.name} has unknown area {module.area!r}")


def _check_file_steps(modules: Iterable[Module]) -> None:
    for module in modules:
        if module.files is not None and module.files.attach_step not in module.files.steps:
            raise ValueError(f"attach step {module.files.attach_step!r} of {module.name} is not a file step")


def _check_commands(modules: Iterable[Module], bot_commands: frozenset[str]) -> None:
    seen: set[str] = set()
    for module in modules:
        for entry in module.commands:
            if entry.name in bot_commands:
                raise ValueError(f"command {entry.name!r} of {module.name} clashes with a bot command")
            if entry.name in seen:
                raise ValueError(f"duplicate command {entry.name!r} ({module.name})")
            seen.add(entry.name)


def _check_tasks(modules: Iterable[Module]) -> None:
    for module in modules:
        keys: set[str] = set()
        for task in module.daily:
            if not _TASK_KEY.fullmatch(task.key):
                raise ValueError(f"task key {task.key!r} of {module.name} must match [a-z_]{{1,30}}")
            if task.key in keys:
                raise ValueError(f"duplicate task key {task.key!r} ({module.name})")
            keys.add(task.key)


def _check_guests(modules: Iterable[Module]) -> None:
    for module in modules:
        guest = module.guest
        if guest is None:
            continue
        if guest.area not in GUEST_AREAS:
            raise ValueError(f"module {module.name} opens itself to {guest.area!r}, not a guest area")
        foreign = [p for p in guest.button_prefixes if not p.startswith(module.button_prefix)]
        foreign += [t for t in guest.text_ids if not t.startswith(module.catalog.prefix)]
        if foreign:
            raise ValueError(f"module {module.name} opens ids that are not its own: {sorted(foreign)}")


def command_word(text: str) -> str | None:
    """Return the first word of ``text``, lower-cased, minus a leading ``/`` and ``@bot``; None if empty."""
    words = text.split(maxsplit=1)
    if not words:
        return None
    return words[0].lower().removeprefix("/").split("@", 1)[0]


class Registry:
    """The validated modules, indexed by name, command and button prefix."""

    def __init__(
        self,
        modules: tuple[Module, ...],
        bot_commands: frozenset[str],
        off: Mapping[str, ModuleProblem] | None = None,
        known: tuple[str, ...] = (),
        idle: IdleHost | None = None,
    ) -> None:
        #: The host file's idle numbers; None leaves them out of Ajustes (R-K47).
        self.idle = idle
        #: Every module the bot has, enabled or not (R-A30).
        self.known = known
        #: The enabled modules that did not start, and why (R-K17).
        self.off: Mapping[str, ModuleProblem] = off or {}
        self.modules = modules
        self.bot_commands = bot_commands
        self._by_name = {m.name: m for m in modules}
        self._by_command = {c.name: m for m in modules for c in m.commands}

    @classmethod
    def build(
        cls,
        modules: Iterable[Module],
        bot_commands: frozenset[str],
        off: Mapping[str, ModuleProblem] | None = None,
        known: tuple[str, ...] = (),
        idle: IdleHost | None = None,
    ) -> Registry:
        """Validate ``modules`` (E-D008) and index them; raise ``ValueError`` naming the culprit."""
        built = tuple(modules)
        _check_identity(built)
        _check_prefixes(built)
        _check_commands(built, bot_commands)
        _check_tasks(built)
        _check_file_steps(built)
        _check_guests(built)
        return cls(built, bot_commands, off, known, idle)

    @cached_property
    def texts(self) -> LiveTexts:
        """The one live mapping of every catalog; raise ``ValueError`` on a bad or repeated id."""
        return LiveTexts(self.catalogs())

    @cached_property
    def settings(self) -> LiveSettings:
        """The settings the modules declare, plus the notices' when one of them has notices (R-A16, R-Q6)."""
        own = [module.settings for module in self.modules if module.settings is not None]
        if any(module.area in NOTICE_AREAS or module.summary is not None for module in self.modules):
            own.append(notice_section())
        if self.idle is not None:
            own.append(idle_section(self.idle))
        if any(module.reads_igv for module in self.modules):
            own.append(igv_section())
        if any(module.reads_date_format for module in self.modules):
            own.append(report_section())
        return LiveSettings(own)

    def by_name(self, name: str) -> Module:
        """Return the module called ``name``."""
        return self._by_name[name]

    def has(self, name: str) -> bool:
        """Whether a module called ``name`` is enabled."""
        return name in self._by_name

    def states(self) -> dict[str, ModuleState]:
        """Each known module's state, in the order the bot lists them (R-A30)."""
        return {name: "on" if self.has(name) else self.off.get(name, "off") for name in self.known}

    def by_command(self, text: str) -> Module | None:
        """Return the module owning the first word of ``text``, ignoring case, a ``/`` and an ``@bot``."""
        word = command_word(text)
        return None if word is None else self._by_command.get(word)

    def by_button(self, button_id: str) -> Module | None:
        """Return the module whose button prefix starts ``button_id``."""
        for module in self.modules:
            if button_id.startswith(module.button_prefix):
                return module
        return None

    def catalogs(self) -> list[Catalog]:
        """The kernel catalog followed by each module's."""
        return [KERNEL, *(m.catalog for m in self.modules)]
