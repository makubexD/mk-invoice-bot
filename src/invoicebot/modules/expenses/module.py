"""The expenses module as the kernel registers it (R-G1)."""

from __future__ import annotations

import asyncio
from datetime import timedelta
from functools import partial

from invoicebot.kernel import live_settings
from invoicebot.kernel.access import Roles
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.live_settings import (
    FILES,
    SCHEDULES,
    DayKind,
    FolderKind,
    LiveSection,
    NumberKind,
    Setting,
    SheetKind,
    TextKind,
    TimeKind,
)
from invoicebot.kernel.registry import (
    AREA_TITLES,
    FileSteps,
    Focus,
    MenuEntry,
    Module,
    ModuleTask,
    PeriodicTask,
    TaskContext,
)
from invoicebot.kernel.storage import Folders, SheetValues
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules.bank import api as bank_api
from invoicebot.modules.expenses import (
    copy,
    daily,
    handler,
    month_message,
    rights,
    screens,
    screens_actions,
    screens_attach,
    screens_new,
    sync,
)
from invoicebot.modules.expenses.format import record_name
from invoicebot.modules.expenses.settings import ExpenseSettings
from invoicebot.modules.expenses.texts_es import EXPENSES, PIECES

NAME = "expenses"


def _record(focus: Focus) -> str | None:
    """Name the expense a file sent now would join, when the focus is on one (R-G26)."""
    number = focus.state.get("number")
    return None if number is None else str(number)


async def _sync(seams: screens.Seams, task: TaskContext) -> None:
    await sync.run(seams.env(task.timezone), task)


async def _daily(seams: screens.Seams, erp: ErpConfig, task: TaskContext) -> None:
    env = seams.env(task.timezone)
    # Against an unread book every folder looks unpaid, and a saved check never runs again.
    if await daily.run(env, task):
        await month_message.run(env, erp, task)


def _settings_items(folders: Folders, sheets: SheetValues) -> tuple[Setting, ...]:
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


def build(erp: ErpConfig, roles: Roles, deps: ModuleDeps | None) -> Module:  # noqa: ARG001  # ModuleFactory
    """Return the expenses module (R-G1).

    Raises:
        ValueError: a seam the module needs is not wired, or ``modules.expenses`` is missing or bad.
    """
    if (
        deps is None
        or deps.folders is None
        or deps.sheets is None
        or deps.media is None
        or deps.data_dir is None
    ):
        raise ValueError("expenses needs Drive folders, the book sheet, the media seam and a data folder")
    items = _settings_items(deps.folders, deps.sheets)
    live = LiveSection(
        ExpenseSettings.section(erp), ExpenseSettings.model_validate, items, follows=bank_api.ACCOUNT_KEYS
    )
    seams = screens.Seams(
        deps.folders,
        deps.sheets,
        live,
        deps.data_dir,
        deps.media,
        deps.reader,
        deps.sunat,
        deps.slots,
        asyncio.Lock(),
        asyncio.Lock(),
        deps.mail,
    )
    every = timedelta(minutes=live.current.copy_delay_minutes)
    return Module(
        name=NAME,
        area=rights.AREA,
        title=AREA_TITLES[rights.AREA],
        commands=(MenuEntry(handler.COMMAND, PIECES["menu_title"]),),
        button_prefix=screens.PREFIX,
        handle=handler.ExpensesHandler(seams),
        catalog=EXPENSES,
        files=FileSteps(
            frozenset({screens_new.PROOF_STEP, screens_actions.PAY_STEP, screens_attach.ATTACH_STEP}),
            _record,
            screens_attach.ATTACH_STEP,
            named=record_name,
        ),
        daily=(ModuleTask("daily", lambda: live.current.daily_at, partial(_daily, seams, erp)),),
        periodic=(PeriodicTask("sync", every, partial(_sync, seams)),),
        settings=live,
        summary=daily.MissingSummary(),
    )
