"""The inbox module as the kernel registers it (R-I1). Only the admin is answered."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from datetime import timedelta
from functools import partial

from pydantic import ValidationError

from invoicebot.channels.base import InboundMessage
from invoicebot.kernel.access import Roles
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.registry import (
    Handler,
    MenuEntry,
    Module,
    ModuleContext,
    ModuleOff,
    PeriodicTask,
    TaskContext,
)
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules.inbox import auto, ids, pickup, records, screens, texts_es, vouch
from invoicebot.modules.inbox.intake import Intake
from invoicebot.modules.inbox.scan import Scanner
from invoicebot.modules.inbox.screens_link import Linking
from invoicebot.modules.inbox.screens_scan import LookBack
from invoicebot.modules.inbox.screens_tax import TaxFiling
from invoicebot.modules.inbox.settings import InboxSettings
from invoicebot.modules.inbox.summary import InboxSummary
from invoicebot.modules.inbox.way import WAY_BACK

NAME = ids.NAME
logger = logging.getLogger(__name__)


async def _release_stale(task: TaskContext) -> None:
    """Clear the ``linking`` state of a filing a restart cut off, and log it.

    The list shows the mail again after 10 minutes.
    """
    async with task.transaction() as conn:
        freed = await records.release_stale(conn)
    if freed:
        logger.warning(
            "%s: %d held mail(s) cleared after a filing never ended (a restart cut it off)", NAME, freed
        )


def _handler(buttons: Mapping[str, screens.Screen], *, look_back: bool = False) -> Handler:
    async def handle(ctx: ModuleContext, msg: InboundMessage) -> None:
        """Open the pressed screen; anything else opens the list."""
        function = None
        arg = ""
        if msg.button_id is not None:
            name, _, arg = msg.button_id.removeprefix(ids.PREFIX).partition("_")
            function = buttons.get(name)
        if function is None:
            await screens.listing(ctx, look_back=look_back)
            return
        await function(ctx, msg, arg)

    return handle


def _settings(erp: ErpConfig) -> InboxSettings:
    """The module's section; a bad one keeps the module on with the mail-invoice scan off (R-I14)."""
    try:
        return InboxSettings.from_erp(erp)
    except ValidationError as err:
        # Only the keys are named: the values are the admin's own, but a log keeps names, not content.
        keys = sorted({".".join(str(part) for part in e["loc"]) for e in err.errors()})
        logger.warning("%s: modules.inbox is invalid (%s); the mail-invoice scan stays off", NAME, keys)
        return InboxSettings()


def _scanner(settings: InboxSettings, deps: ModuleDeps) -> Scanner | None:
    """The mail-invoice scan, or None when it is off or lacks what it needs (R-I14)."""
    if not settings.mail_invoices:
        return None
    if deps.company_mail is None or deps.mail_invoices is None or deps.invoices is None:
        logger.warning(
            "%s: mail_invoices is on but the SUNAT check or capture's door is missing; scan off", NAME
        )
        return None
    return Scanner(deps.company_mail, deps.mail_invoices, deps.invoices, settings)


def build(erp: ErpConfig, _roles: Roles, deps: ModuleDeps | None) -> Module:
    """Return the inbox module.

    Raises:
        ModuleOff: the config has no company mailbox, or the server cannot reach one.
    """
    if erp.mail is None:
        raise ModuleOff("inbox needs the mail section", "missing", ("mail",))
    if deps is None or deps.company_mail is None:
        raise ModuleOff("inbox needs the company mailbox")
    settings = _settings(erp)
    scanner = _scanner(settings, deps)
    base = screens.SCREENS if scanner is None else screens.with_look_back()
    extra = {} if scanner is None else LookBack(deps.company_mail, scanner).screens | vouch.SCREENS
    return Module(
        name=NAME,
        area=ids.AREA,
        title=texts_es.INBOX.title,
        commands=(MenuEntry(ids.COMMAND, "BZ-101"),),
        button_prefix=ids.PREFIX,
        handle=_handler(
            base
            | extra
            | Linking(deps.company_mail, deps.expenses_seams).screens
            | TaxFiling(deps.company_mail, deps.tax_seams).screens,
            look_back=scanner is not None,
        ),
        catalog=texts_es.INBOX,
        way_back=WAY_BACK,
        mail=Intake(scan=scanner is not None),
        summary=InboxSummary(),
        periodic=(
            PeriodicTask("release_stale", timedelta(minutes=10), _release_stale),
            PeriodicTask("pick_up_addresses", timedelta(minutes=10), pickup.run),
            # R-I25: a receipt from abroad registers by itself only while the mail-invoice scan is on.
            *(
                (PeriodicTask("auto_receipts", timedelta(minutes=1), partial(auto.run, deps.expenses_seams)),)
                if settings.mail_invoices
                else ()
            ),
            *(() if scanner is None else (PeriodicTask("scan_mail", timedelta(minutes=1), scanner.run),)),
        ),
    )
