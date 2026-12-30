"""Build the ERP front door and kernel services from ``erp.yaml``, or nothing when ERP is off (R-K17)."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path
from typing import Any, Protocol

import yaml
from psycopg import AsyncConnection
from pydantic import ValidationError

from invoicebot.channels.base import ChannelName, InboundMessage
from invoicebot.channels.whatsapp.transport import Notice
from invoicebot.config.models import Config, MediaLimits
from invoicebot.kernel.access import Roles
from invoicebot.kernel.after import AfterCommit
from invoicebot.kernel.capture_docs import effective_flow
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.context import KernelServices, ReceiptIntake, address_taken_for, recipient_channel_for
from invoicebot.kernel.daily import (
    DailySettings,
    module_daily_tasks,
    module_periodic_loops,
    repeat,
    task_context,
)
from invoicebot.kernel.files import FileReader, Media, SlowSlots
from invoicebot.kernel.front_door import FrontDoor
from invoicebot.kernel.held import HeldNotice
from invoicebot.kernel.held_files import release_due
from invoicebot.kernel.idle_settings import IdleHost, idle_settings
from invoicebot.kernel.mail import CompanyMail, MailSearch
from invoicebot.kernel.mail_invoice import MailInvoiceChecker
from invoicebot.kernel.mail_send import MailSender, SendPolicy
from invoicebot.kernel.mail_watch import MailWatch
from invoicebot.kernel.menu import MenuSlot
from invoicebot.kernel.module_control import ModuleControl
from invoicebot.kernel.module_health import build_modules
from invoicebot.kernel.module_setup import effective_erp_config
from invoicebot.kernel.pdf_unlock import PdfUnlocker
from invoicebot.kernel.people import DbSenders
from invoicebot.kernel.question_sweep import QuestionWindows, sweep
from invoicebot.kernel.registry import Module, Registry
from invoicebot.kernel.setting_store import StoredSetting, stored_settings
from invoicebot.kernel.storage import Folders, SheetValues
from invoicebot.kernel.store import DbPerson, db_now, db_people, sync_config_people
from invoicebot.kernel.summary import Summary
from invoicebot.kernel.text_store import stored_texts
from invoicebot.ops.daily import DailyTask, stuck_alert
from invoicebot.ops.supervision import FailingTasks
from invoicebot.pipeline.commands import COMMANDS
from invoicebot.pipeline.intake import handle_inbound
from invoicebot.pipeline.intake_config import admin_profiles, intake_settings
from invoicebot.store.db import Pool
from invoicebot.sunat.issue_port import Issuer
from invoicebot.sunat.port import SunatPort

logger = logging.getLogger(__name__)


@dataclass
class SeamSlot:
    """What one module hands another once it is built; the kernel never looks inside."""

    held: object = None


@dataclass(slots=True)
class MailSenderSlot:
    """Where a module finds the sender, built after the modules; None when no mail is wired."""

    held: MailSender | None = None


@dataclass(slots=True)
class CallableSlot[T]:
    """Where a module finds a callable another module hands it; None until that module is built."""

    held: T | None = None


class InvoiceRefused(ValueError):
    """The file is not one capture takes: over its PDF cap, or not a PDF."""


class InvoiceRegistrar(Protocol):
    """Capture's door for a module that holds an invoice's PDF (R-W19); ``api`` implements it."""

    @property
    def max_pdf_bytes(self) -> int:
        """The largest PDF capture takes."""

    def can_register(self, profile_id: str) -> bool:
        """Whether this person's invoices can enter capture."""

    async def lock(self, conn: AsyncConnection[Any], profile_id: str) -> None:
        """Serialise with capture's intake for this person; take it before reading what to register."""

    async def register(
        self,
        conn: AsyncConnection[Any],
        profile_id: str,
        channel: ChannelName,
        pdf: bytes,
        *,
        ack: bool = True,
    ) -> int:
        """Return the new invoice's id; ``InvoiceRefused`` for a file capture refuses.

        ``ack=False`` leaves capture's acknowledgement out: the caller sends its own message.
        """


@dataclass(frozen=True, slots=True)
class ModuleDeps:
    """What a module needs from outside the ERP config: SUNAT, the RUC and the file and mail seams."""

    sunat: SunatPort
    company_ruc: str
    folders: Folders | None = None
    sheets: SheetValues | None = None
    reader: FileReader | None = None
    media: Media | None = None
    media_limits: MediaLimits | None = None
    data_dir: Path | None = None
    slots: SlowSlots = field(default_factory=SlowSlots)
    #: The expenses module's seams, for a module that pays through it (R-Q65).
    expenses_seams: SeamSlot = field(default_factory=SeamSlot)
    mail: MailSearch | None = None
    #: The company mailbox, when ``erp.yaml`` has a ``mail`` section (R-Q9).
    company_mail: CompanyMail | None = None
    #: That mailbox's own address, left out of a reply to everyone (R-E32).
    company_address: str = ""
    #: The largest PDF a module files from the mailbox, from ``limits.media.max_bytes.pdf`` (R-G50).
    mail_pdf_bytes: int = 0
    mail_sender: MailSenderSlot = field(default_factory=MailSenderSlot)
    #: Writes the approved partner version's draft in a thread; sales fills it (R-PD10).
    partner_draft: CallableSlot[Callable[..., Awaitable[Any]]] = field(default_factory=CallableSlot)
    #: Takes a verified partner mail in a sales thread, True when taken; partner fills it (R-PD11).
    partner_mail: CallableSlot[Callable[..., Awaitable[bool]]] = field(default_factory=CallableSlot)
    pdf_unlocker: PdfUnlocker | None = None
    invoices: InvoiceRegistrar | None = None
    #: Reads a mailed PDF as capture would and asks SUNAT; None when there is no apiperu check (inbox R-I14).
    mail_invoices: MailInvoiceChecker | None = None
    #: Cancels the capture invoice behind a rejected claim, so it can be sent again (E-D495).
    receipt_release: Callable[[AsyncConnection[Any], int], Awaitable[None]] | None = None
    #: Not a module's need but the kernel's: capture for receipt users, from outside the ERP (R-U3).
    receipt_intake: ReceiptIntakeFactory | None = None
    #: The stored settings read at startup; the admin's module choices are among them (E-D520).
    choices: tuple[StoredSetting, ...] = ()
    #: How the admin turns a module on or off; None where nothing can restart (R-A32).
    control: ModuleControl | None = None
    #: The SUNAT doorway for issuing (R-E40); None when the host has no ``issuing`` key or cannot issue.
    issuer: Issuer | None = None
    #: What stops issuing while a kind is listed: secret names, ``env: production`` or ``issuer`` (R-E40).
    issuing_off: tuple[str, ...] = ()
    #: The names of the issuer's secrets the encrypted store holds, for /admin's read-only rows (E-D610).
    secrets_held: frozenset[str] = frozenset()
    #: The app's record of periodic tasks failing now, for ``/salud`` (R-9.14); None outside the app.
    failing: FailingTasks | None = None
    #: The tax module's seams, for the inbox's "Un mes de impuestos" (R-TX10).
    tax_seams: SeamSlot = field(default_factory=SeamSlot)


#: Builds the receipt users' intake from the enabled modules and the database people (R-U3).
type ReceiptIntakeFactory = Callable[[Registry, DbSenders], ReceiptIntake | None]

#: Builds one module from the ERP config, capture's roles and the deps (None when the caller wires
#: none); ``modules.AVAILABLE`` maps names to these.
type ModuleFactory = Callable[[ErpConfig, Roles, ModuleDeps | None], Module]

_MODULES_OFF = "every ERP module stays off"
#: How often a held file past its release time is released (R-G54).
_HELD_FILES_EVERY = timedelta(minutes=1)
#: How often unanswered file questions are looked at (R-K47).
_QUESTION_SWEEP_EVERY = timedelta(minutes=1)


@dataclass(frozen=True, slots=True)
class ErpWiring:
    """The front door, the services shared with the channel builders (R-K19) and the modules' tasks."""

    front_door: FrontDoor
    services: KernelServices
    daily_tasks: tuple[DailyTask, ...] = ()
    periodic: tuple[Callable[[], Awaitable[None]], ...] = ()
    #: Announces held module messages with the paid template; None without a notice template (R-Q8).
    notice: Notice | None = None


async def erp_wiring(
    pool: Pool,
    config_dir: Path,
    cfg: Config,
    available: Mapping[str, ModuleFactory],
    *,
    code_key: str,
    deps: ModuleDeps | None = None,
) -> ErpWiring | None:
    """Return the front door and services for the enabled modules, or None so capture runs alone.

    Only an enabled setup touches the database: it mirrors the config profiles into ``k_people``
    loads the database people into the one ``DbSenders`` the channels share (R-K19) and the
    changed texts and settings into the registry's live views (admin spec R-A3, R-A16).
    ``deps`` is handed to every module factory, and its ``receipt_intake`` builds capture's intake
    for receipt users from the modules and the database people (R-U3).
    """
    built = erp_registry(config_dir, cfg, available, deps=deps)
    if built is None:
        return None
    registry, erp = built
    try:
        texts = registry.texts
    except ValueError as err:
        logger.error("ERP modules rejected (%s): %s", err, _MODULES_OFF)
        return None
    async with pool.connection() as conn:
        now = await db_now(conn)
        await sync_config_people(conn, {pid: profile.name for pid, profile in cfg.profiles.items()}, now)
        people = await db_people(conn)
        texts.load(await stored_texts(conn))
        for key in registry.settings.load(await stored_settings(conn)):
            logger.warning("ERP setting %s is stored but not in use", key)
    _log_shadowed_people(cfg, people)
    senders = DbSenders()
    senders.load(people)
    services = KernelServices(
        senders,
        recipient_channel_for(cfg, senders),
        address_taken_for(cfg, senders),
        cfg.owner.timezone,
        MenuSlot(),
        _capture_for(cfg),
        registry.settings,
        code_key=code_key,
        registry=registry,
        join_limits=erp.join_requests,
        receipts=_receipt_intake(deps, registry, senders),
    )
    focus_timeout = timedelta(minutes=erp.focus_timeout_minutes)
    settings = DailySettings(cfg.owner.profile, _utc_now, focus_timeout, admin_profiles(cfg))
    after = AfterCommit(pool, services, texts, settings)
    # Before any message is taken, so every marker found is from an earlier run.
    await after.report_unfinished(registry.modules)
    front_door = FrontDoor(
        registry,
        focus_timeout,
        texts,
        services,
        after,
        cfg.limits.held_notices,
        held_file_minutes=erp.held_file_minutes,
        held_file_check_minutes=erp.held_file_check_minutes,
        idle_more_minutes=lambda: idle_settings(registry.settings).more_minutes,
    )
    daily_tasks = module_daily_tasks(registry, pool, services, texts, settings)
    on_stuck = stuck_alert(pool, cfg.profiles, timedelta(hours=cfg.ops.self_alerts.realert_hours))
    if deps is not None and deps.failing is not None:
        on_stuck = deps.failing.watch(on_stuck)

    def windows() -> QuestionWindows:
        """The gap in use now: a change from /admin applies at the next sweep (R-K47)."""
        return QuestionWindows(erp.focus_timeout_minutes, idle_settings(registry.settings).minutes)

    periodic = module_periodic_loops(registry, pool, services, texts, settings, on_stuck)
    periodic = (
        *periodic,
        partial(repeat, "held_files", _HELD_FILES_EVERY, partial(release_due, pool, services), on_stuck),
        partial(
            repeat,
            "question_sweep",
            _QUESTION_SWEEP_EVERY,
            partial(sweep, pool, services, texts, windows),
            on_stuck,
        ),
    )
    if any(module.summary is not None for module in registry.modules):
        periodic = (*periodic, Summary(registry, pool, texts, services, settings, on_stuck).run)
    if erp.mail is not None and deps is not None and deps.company_mail is not None:
        handlers = {m.name: m.mail for m in registry.modules if m.mail is not None}
        tasks = {
            m.name: task_context(m, pool, services, texts, settings)
            for m in registry.modules
            if m.name in handlers
        }
        if handlers:
            sender = MailSender(deps.company_mail, handlers, SendPolicy.from_config(erp.mail))
            deps.mail_sender.held = sender
            watch = MailWatch(deps.company_mail, sender, erp.mail.account, tasks, handlers)
            every = timedelta(minutes=erp.mail.poll_minutes)
            periodic = (*periodic, partial(repeat, "mail_watch", every, watch.tick, on_stuck))
    template = erp.notices.whatsapp_template
    notice = None if template is None else HeldNotice(pool, texts, template)
    return ErpWiring(front_door, services, daily_tasks, periodic, notice)


def _receipt_intake(deps: ModuleDeps | None, registry: Registry, senders: DbSenders) -> ReceiptIntake | None:
    if deps is None or deps.receipt_intake is None:
        return None
    return deps.receipt_intake(registry, senders)


def _capture_for(cfg: Config) -> Callable[[AsyncConnection[Any], InboundMessage], Awaitable[object]]:
    """Build the hook that hands a stored file to capture, with the settings the webhook uses (D4)."""
    intake = intake_settings(cfg, effective_flow)

    async def capture(conn: AsyncConnection[Any], msg: InboundMessage) -> object:
        return await handle_inbound(
            conn,
            msg,
            max_queued_per_sender=intake.max_queued_per_sender,
            media_max_bytes=intake.media_max_bytes,
            timezone=intake.timezone,
            roles=intake.roles,
        )

    return capture


def _utc_now() -> datetime:
    """The clock the daily and after-commit contexts share."""
    return datetime.now(UTC)


def _log_shadowed_people(cfg: Config, people: Iterable[DbPerson]) -> None:
    """Log each database person whose address a config profile also holds; the config one wins."""
    for person in people:
        addresses = {"telegram": person.telegram_user_id, "whatsapp": person.whatsapp}
        for channel, address in addresses.items():
            if address is None:
                continue
            for config_profile_id, profile in cfg.profiles.items():
                if profile.sender_id(channel) == str(address):
                    # Ids only: the number or Telegram id must never reach the log.
                    logger.error(
                        "erp database person shadowed by config",
                        extra={
                            "profile_id": person.profile_id,
                            "config_profile_id": config_profile_id,
                            "channel": channel,
                        },
                    )


def erp_registry(
    config_dir: Path,
    cfg: Config,
    available: Mapping[str, ModuleFactory],
    *,
    deps: ModuleDeps | None = None,
    level: int = logging.ERROR,
) -> tuple[Registry, ErpConfig] | None:
    """Return the registry of the enabled modules and their config, or None; no database access.

    ``level`` is how loudly a module that stays off is logged; a build that only asks is not an error.

    ERP config never stops capture (R-K17). A module that cannot start is left out and the
    others still start; ``registry.off`` says why. Every module stays off, with an error log,
    for a file that cannot be used as a whole or modules that clash.
    """
    erp = _load(config_dir, () if deps is None else deps.choices)
    if erp is None or not erp.enabled:
        return None
    roles = Roles(cfg.owner.profile, admin_profiles(cfg))
    modules, off = build_modules(erp, roles, available, deps, level)
    if not modules:
        return None
    try:
        idle = IdleHost(erp.idle_minutes, erp.idle_more_minutes, erp.focus_timeout_minutes)
        registry = Registry.build(modules, frozenset(COMMANDS), off, tuple(available), idle)
    except ValueError as err:
        logger.error("ERP modules rejected (%s): %s", err, _MODULES_OFF)
        return None
    return registry, erp


def _load(config_dir: Path, choices: Sequence[StoredSetting]) -> ErpConfig | None:
    """Load ``erp.yaml``, logging why an unreadable or invalid file turns ERP off."""
    try:
        erp = effective_erp_config(config_dir, choices)
    except (ValidationError, yaml.YAMLError, OSError, UnicodeDecodeError) as err:
        # The error type only: a validation message can echo the file's values.
        logger.error("erp.yaml rejected (%s): %s", type(err).__name__, _MODULES_OFF)
        return None
    if erp.rejected:
        logger.error("erp.yaml has a bad value, left out: %s", ", ".join(erp.rejected))
    return erp
