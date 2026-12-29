"""The sales module as the kernel registers it (R-Q21)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import timedelta
from functools import partial

from invoicebot.kernel import guides, notices
from invoicebot.kernel.access import Roles
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.live_settings import (
    SALES,
    ChoiceKind,
    LiveSection,
    NumberKind,
    PercentKind,
    Setting,
    TextKind,
)
from invoicebot.kernel.numbers import PREFIX_KEY
from invoicebot.kernel.registry import (
    AREA_TITLES,
    FileSteps,
    Focus,
    MenuEntry,
    Module,
    ModuleOff,
    PeriodicTask,
    TaskContext,
)
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules.bank import api as bank_api
from invoicebot.modules.catalog import api as catalog_api
from invoicebot.modules.expenses import api as expenses_api
from invoicebot.modules.sales import (
    evidence,
    handler,
    ids,
    lapse,
    mail_events,
    partner_draft,
    replies,
    reply_files,
    screens,
    screens_attach,
    screens_pay,
    summary,
)
from invoicebot.modules.sales.audit import By
from invoicebot.modules.sales.settings import SalesSettings, missing_keys, sales_section
from invoicebot.modules.sales.texts_es import SALES as CATALOG
from invoicebot.modules.sales.way import WAY_BACK

NAME = ids.NAME
#: How often an evidence Drive did not take is tried again.
_EVIDENCE_EVERY = timedelta(minutes=10)
#: VE-044 says its files are in Drive: they are filed soon after it.
_REPLY_FILES_EVERY = timedelta(minutes=1)
#: How often held reply notices are looked at (question 42).
_HELD_EVERY = timedelta(minutes=5)


def _no_record(_focus: Focus) -> str | None:
    """A file sent at another step joins no quotation: it is asked about as any file (R-G26)."""
    return None


async def _file_evidence(seams: screens.Seams, task: TaskContext) -> None:
    await evidence.file_waiting(screens.files_of(task, seams), seams.data_dir)


async def _file_replies(seams: screens.Seams, task: TaskContext) -> None:
    admins = notices.admins(seams.roles.owner_profile, seams.roles.admin_profiles)
    await reply_files.file_waiting(task, screens.files_of(task, seams), seams.mail, admins)


def _live(erp: ErpConfig) -> LiveSection[SalesSettings]:
    """The settings of §3 over the host section, with the accounts /admin changes."""

    def accounts(_texts: Mapping[str, str]) -> Sequence[tuple[str, str]]:
        return [(a.code, a.name) for a in live.current.accounts if a.active]

    items = (
        Setting(PREFIX_KEY, SALES, "VE-530", TextKind(), "VE-534"),
        Setting("sales.validity_days", SALES, "VE-531", NumberKind(), "VE-535"),
        Setting("sales.margin_pct", SALES, "VE-532", PercentKind(), "VE-536"),
        Setting("sales.default_account", SALES, "VE-533", ChoiceKind(accounts)),
    )
    live = LiveSection(
        sales_section(erp),
        SalesSettings.model_validate,
        items,
        follows=(bank_api.ACCOUNT_KEYS, *expenses_api.INCOME_KEYS),
    )
    return live


def build(erp: ErpConfig, roles: Roles, deps: ModuleDeps | None) -> Module:
    """Return the sales module.

    Raises:
        ModuleOff: a key of ``erp.yaml`` or a seam it needs is missing; the others still start.
        ValueError: ``modules.sales`` holds a bad value or an unknown key.
    """
    if missing := missing_keys(erp):
        raise ModuleOff(f"missing {', '.join(missing)}", "missing", tuple(missing))
    if deps is None or deps.folders is None or deps.sheets is None or erp.operations_folder_id is None:
        raise ModuleOff("Drive and Sheets are not wired")
    if deps.media is None or deps.data_dir is None:
        raise ModuleOff("the media seam and a data folder are not wired")
    if deps.company_mail is None or erp.mail is None:
        raise ModuleOff("the company mailbox is not wired")
    settings = _live(erp)
    seams = screens.Seams(
        settings,
        deps.folders,
        deps.sheets,
        deps.sunat,
        erp.operations_folder_id,
        catalog_api.load_matching(erp),
        deps.media,
        deps.data_dir,
        deps.slots,
        roles,
        deps.company_mail,
        deps.mail_sender,
        erp.mail.account,
    )

    async def write_approved(
        task: TaskContext, quote_id: int, thread_id: str | None, by: By
    ) -> partner_draft.ApprovedDraft | None:
        return await partner_draft.write_approved_draft(task, seams, quote_id, thread_id, by)

    deps.partner_draft.held = write_approved
    return Module(
        name=NAME,
        reads_date_format=True,
        area=ids.AREA,
        title=AREA_TITLES[ids.AREA],
        commands=(MenuEntry(ids.COMMAND, "VE-109"), guides.entry(guides.SALES)),
        button_prefix=ids.PREFIX,
        handle=guides.WithGuide(handler.SalesHandler(seams), guides.SALES),
        catalog=CATALOG,
        way_back=WAY_BACK,
        settings=settings,
        reads_igv=True,
        mail=mail_events.SalesMail(roles, erp.mail.account, deps.partner_mail),
        summary=summary.SalesSummary(),
        before_summary=lapse.lapse,
        periodic=(
            PeriodicTask("evidence", _EVIDENCE_EVERY, partial(_file_evidence, seams)),
            PeriodicTask("reply_files", _REPLY_FILES_EVERY, partial(_file_replies, seams)),
            PeriodicTask("held_replies", _HELD_EVERY, partial(replies.tell_held, roles)),
        ),
        files=FileSteps(frozenset({screens_pay.PROOF, screens_attach.ATTACH}), _no_record, screens_pay.PROOF),
    )
