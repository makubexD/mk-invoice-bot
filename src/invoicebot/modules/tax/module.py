"""The tax module as the kernel registers it (R-TX1). Only the admin is answered."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta

from invoicebot.channels.base import InboundMessage
from invoicebot.kernel.access import Roles
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.live_settings import FILES, SCHEDULES, FolderKind, LiveSection, Setting, TextKind
from invoicebot.kernel.registry import (
    FileSteps,
    Focus,
    MenuEntry,
    Module,
    ModuleContext,
    ModuleOff,
    PeriodicTask,
    TaskContext,
)
from invoicebot.kernel.wiring import ModuleDeps, SeamSlot
from invoicebot.modules.tax import (  # noqa: F401  imports register their screens
    api,
    ids,
    proposal,
    refund_proposal,
    screens,
    screens_files,
    screens_mail,
    screens_pay,
    screens_proposal,
    screens_refunds,
    screens_resolution,
    screens_search,
    texts_es,
)
from invoicebot.modules.tax import mail as tax_mail
from invoicebot.modules.tax.search import MailSearcher
from invoicebot.modules.tax.settings import NAME_MAX_CHARS, TaxSettings
from invoicebot.modules.tax.summary import TaxSummary
from invoicebot.modules.tax.way import WAY_BACK

NAME = ids.NAME
#: How often the open SUNAT lines are looked at for a month they pay (R-TX16, R-TX17).
_PROPOSAL_EVERY = timedelta(minutes=1)


def _no_record(_focus: Focus) -> str | None:
    """A tax file joins no record: the month and its kind live in the focus state."""
    return None


@dataclass(frozen=True)
class Handler:
    """The tax module's handler, holding the seams its screens need."""

    seams: screens.Seams

    async def __call__(self, ctx: ModuleContext, msg: InboundMessage) -> None:
        """Open the pressed screen, or open the home."""
        await screens.TABLE.dispatch(ctx, self.seams, msg, ids.COMMAND)


async def _offer_all(task: TaskContext, slot: SeamSlot, searcher: MailSearcher | None) -> None:
    """The periodic pass: the tax payments (R-TX16), then the refund credits (R-TX20)."""
    try:
        await refund_proposal.offer(task, slot)  # first: a failed mail search must not starve it
    finally:
        await proposal.offer(task, slot, searcher)


def build(erp: ErpConfig, _roles: Roles, deps: ModuleDeps | None) -> Module:
    """Return the tax module, needing ``expenses`` and Drive.

    Raises:
        ModuleOff: ``expenses`` is not enabled, or the server lacks Drive or the media seam.
        ValueError: ``modules.tax`` is missing or bad.
    """
    if "expenses" not in erp.enabled:
        raise ModuleOff("expenses is not enabled", "needs", ("expenses",))
    if deps is None or deps.folders is None or deps.media is None:
        raise ModuleOff("tax needs Drive folders and the media seam")
    TaxSettings.from_erp(erp)
    folders = deps.folders
    media = deps.media
    settings = LiveSection(
        erp.modules["tax"],
        TaxSettings.model_validate,
        (
            Setting("tax.folder_id", FILES, "IM-060", FolderKind(folders.look)),
            Setting("tax.first_month", SCHEDULES, "IM-061", TextKind(max_chars=7), "IM-062"),
            Setting("tax.mail_senders", FILES, "IM-063", TextKind(), "IM-064", owner_only=True),
            Setting("tax.mail_subject_words", FILES, "IM-065", TextKind(), "IM-066", owner_only=True),
            Setting(
                "tax.payment_name",
                FILES,
                "IM-067",
                TextKind(max_chars=NAME_MAX_CHARS),
                "IM-068",
                owner_only=True,
            ),
        ),
    )
    if isinstance(deps, ModuleDeps):
        deps.tax_seams.held = api.Seams(settings, folders)
    taker: tax_mail.TaxMail | None = None
    expenses_slot = deps.expenses_seams if isinstance(deps, ModuleDeps) else SeamSlot()
    searcher: MailSearcher | None = None
    mail_periodic: tuple[PeriodicTask, ...] = ()
    if erp.mail is not None and deps.company_mail is not None and deps.reader is not None:
        taker = tax_mail.TaxMail(settings)
        mail_seams = tax_mail.MailSeams(
            settings, folders, deps.company_mail, deps.reader, deps.mail_pdf_bytes
        )
        # Filing a guide runs the proposal of the open SUNAT lines at once, with no search of its own.
        searcher = MailSearcher(mail_seams, lambda task: proposal.offer(task, expenses_slot))
        mail_periodic = (tax_mail.mail_task(mail_seams, erp.mail.poll_minutes),)
    periodic = (
        PeriodicTask(
            "tax_proposals", _PROPOSAL_EVERY, lambda task: _offer_all(task, expenses_slot, searcher)
        ),
        *mail_periodic,
    )
    return Module(
        name=NAME,
        area=ids.AREA,
        title=texts_es.TAX.title,
        commands=(MenuEntry(ids.COMMAND, "IM-101"),),
        button_prefix=ids.PREFIX,
        handle=Handler(screens.Seams(settings, folders, media, expenses_slot, searcher, deps.reader)),
        catalog=texts_es.TAX,
        way_back=WAY_BACK,
        settings=settings,
        mail=taker,
        periodic=periodic,
        summary=TaxSummary(),
        files=FileSteps(
            frozenset(
                {screens_files.FILE_STEP, screens_refunds.RESOLUTION_STEP, screens_resolution.CONFIRM_STEP}
            ),
            _no_record,
            screens_files.FILE_STEP,
        ),
        text_steps=frozenset(
            {
                screens_files.AMOUNT_STEP,
                screens_refunds.REFUND_STEP,
                screens_refunds.APPROVE_STEP,
                screens_resolution.CONFIRM_STEP,
            }
        ),
    )
