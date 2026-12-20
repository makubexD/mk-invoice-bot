"""The expenses settings as they are now: the host file's section with the changes saved from the chat."""

from __future__ import annotations

from functools import partial

from invoicebot.kernel import live_settings
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.live_settings import (
    FILES,
    SCHEDULES,
    DayKind,
    FolderKind,
    LiveSection,
    NumberKind,
    PicksKind,
    Setting,
    SheetKind,
    TextKind,
    TimeKind,
)
from invoicebot.kernel.storage import Folders, SheetValues
from invoicebot.modules.bank import api as bank_api
from invoicebot.modules.expenses import containers, copy
from invoicebot.modules.expenses.settings import ExpenseSettings, itf_start_is_past

#: Named so ``kernel/readers.py`` is checked against it: its ``Setting`` call spans several lines.
_ITF_REFUSAL = "GA-560"


def _items(folders: Folders, sheets: SheetValues) -> tuple[Setting, ...]:
    """Files, cash's name, the daily times and the invoice window (R-A16, R-A25, R-Q17)."""
    sheet = SheetKind(sheets.tabs, folders.look)
    overwritten = SheetKind(sheets.tabs, folders.look, partial(copy.tab_refusal, sheets))
    return (
        Setting("expenses.book", FILES, "GA-536", sheet, "GA-540"),
        Setting("expenses.book.first_row", FILES, "GA-537", NumberKind(), "GA-541"),
        Setting("expenses.accountants_copy", FILES, "GA-538", overwritten, "GA-540"),
        Setting("expenses.facturas_folder_id", FILES, "GA-539", FolderKind(folders.look)),
        Setting("expenses.cash_sheet_code", live_settings.EXPENSES, "GA-543", TextKind(), "GA-544"),
        Setting("expenses.daily_at", SCHEDULES, "GA-545", TimeKind()),
        Setting("expenses.month_check_day", SCHEDULES, "GA-546", DayKind(monthly=True)),
        Setting("expenses.invoice_days_before", live_settings.EXPENSES, "GA-547", NumberKind(), "GA-548"),
    )


def section(erp: ErpConfig, folders: Folders, sheets: SheetValues) -> LiveSection[ExpenseSettings]:
    """Return ``modules.expenses`` as the host file has it; the caller loads the stored changes.

    Raises:
        ValueError: the section is missing or bad.
    """
    items = _items(folders, sheets)
    if "results" in erp.enabled:
        picks = PicksKind(containers.category_options, containers.default_categories)
        key = "expenses.container_categories"
        items += (Setting(key, live_settings.EXPENSES, "GA-551", picks, owner_only=True),)
    if "bank" in erp.enabled:
        itf = Setting(
            "expenses.itf_start",
            live_settings.EXPENSES,
            "GA-559",
            TextKind(falta_if_empty=True),
            _ITF_REFUSAL,
            owner_only=True,
            admin_refuses=itf_start_is_past,
        )
        items += (itf,)
    return LiveSection(
        ExpenseSettings.section(erp), ExpenseSettings.model_validate, items, follows=bank_api.ACCOUNT_KEYS
    )
