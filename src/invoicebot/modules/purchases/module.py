"""The purchases module as the kernel registers it (R-Q51)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import timedelta
from functools import partial

from invoicebot.kernel import guides
from invoicebot.kernel.access import Roles
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.live_settings import (
    PURCHASES,
    ChoiceKind,
    LiveSection,
    NumberKind,
    PairsKind,
    Setting,
)
from invoicebot.kernel.numbers import PREFIX_KEY
from invoicebot.kernel.registry import (
    AREA_TITLES,
    FileSteps,
    MenuEntry,
    Module,
    ModuleOff,
    PeriodicTask,
)
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules.bank import api as bank_api
from invoicebot.modules.catalog import api as catalog_api
from invoicebot.modules.purchases import (
    assembly,
    handler,
    ids,
    quote_files,
    screens,
    screens_credit,
    screens_invoice,
    screens_pay,
)
from invoicebot.modules.purchases.mail_events import PurchasesMail, tell_held
from invoicebot.modules.purchases.settings import PurchasesSettings, missing_keys, purchases_section
from invoicebot.modules.purchases.summary import PurchasesSummary
from invoicebot.modules.purchases.texts_es import PURCHASES as CATALOG
from invoicebot.modules.purchases.way import WAY_BACK

NAME = ids.NAME
_FILES_EVERY = timedelta(minutes=10)
#: How often held reply notices are looked at (question 42).
_HELD_EVERY = timedelta(minutes=5)


def _live(erp: ErpConfig) -> LiveSection[PurchasesSettings]:
    """The settings of §3 over the host section, with the accounts and prefix /admin changes."""

    def accounts(_texts: Mapping[str, str]) -> Sequence[tuple[str, str]]:
        return [(a.code, a.name) for a in live.current.accounts if a.active]

    items = (
        Setting("purchases.default_account", PURCHASES, "CP-530", ChoiceKind(accounts)),
        Setting("purchases.unanswered_hours", PURCHASES, "CP-531", NumberKind(), "CP-532"),
        Setting(
            "purchases.assembly",
            PURCHASES,
            "CP-533",
            PairsKind("CP-534", "CP-535", assembly.search, assembly.names),
        ),
    )
    follows = (bank_api.ACCOUNT_KEYS, PREFIX_KEY)
    live = LiveSection(purchases_section(erp), PurchasesSettings.model_validate, items, follows=follows)
    return live


def build(
    erp: ErpConfig, roles: Roles, deps: ModuleDeps | None, *, sale_cancelled: screens.SaleCancelled
) -> Module:
    """Return the purchases module; ``sale_cancelled`` is sales' answer (E-D354).

    Raises:
        ModuleOff: a key of ``erp.yaml`` or a seam it needs is missing; the others still start.
        ValueError: ``modules.purchases`` holds a bad value or an unknown key.
    """
    if missing := missing_keys(erp):
        raise ModuleOff(f"missing {', '.join(missing)}", "missing", tuple(missing))
    if deps is None or deps.folders is None or erp.operations_folder_id is None:
        raise ModuleOff("Drive is not wired")
    if deps.media is None:
        raise ModuleOff("the channels' files are not wired")
    if deps.company_mail is None:
        raise ModuleOff("the company mailbox is not wired")
    settings = _live(erp)
    seams = screens.Seams(
        settings,
        deps.folders,
        erp.operations_folder_id,
        catalog_api.load_matching(erp),
        roles,
        deps.media,
        deps.slots,
        deps.expenses_seams,
        deps.sunat,
        deps.reader,
        sale_cancelled=sale_cancelled,
        mail=deps.mail_sender,
        mailbox=deps.company_mail,
    )
    return Module(
        name=NAME,
        area=ids.AREA,
        title=AREA_TITLES[ids.AREA],
        commands=(MenuEntry(ids.COMMAND, "CP-109"), guides.entry(guides.PURCHASES)),
        button_prefix=ids.PREFIX,
        handle=guides.WithGuide(handler.PurchasesHandler(seams), guides.PURCHASES),
        text_steps=frozenset(screens.STEPS),
        files=FileSteps(
            screens_pay.FILE_STEPS | screens_invoice.FILE_STEPS | screens_credit.FILE_STEPS,
            lambda _focus: None,
            "invfile",
        ),
        catalog=CATALOG,
        way_back=WAY_BACK,
        settings=settings,
        reads_igv=True,
        periodic=(
            PeriodicTask("quote_files", _FILES_EVERY, partial(quote_files.save_waiting, seams)),
            PeriodicTask("held_replies", _HELD_EVERY, partial(tell_held, roles)),
        ),
        summary=PurchasesSummary(settings),
        mail=PurchasesMail(roles),
    )
