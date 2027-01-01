"""The expenses module as the kernel registers it (R-G1)."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Collection, Sequence
from datetime import timedelta
from functools import partial
from typing import Any

from psycopg import AsyncConnection

from invoicebot.kernel import guides
from invoicebot.kernel.access import Roles
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.registry import (
    AREA_TITLES,
    FileSteps,
    Focus,
    MenuEntry,
    Module,
    ModuleOff,
    ModuleTask,
    PeriodicTask,
    TaskContext,
    TaskDegraded,
)
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules.expenses import (
    capture_task,
    daily,
    handler,
    live,
    month_message,
    proof_offer,
    rights,
    screens,
    screens_actions,
    screens_attach,
    screens_card,
    screens_new,
    screens_refund,
    sync,
)
from invoicebot.modules.expenses.format import record_name
from invoicebot.modules.expenses.mail_door import MailDoor
from invoicebot.modules.expenses.settings import ExpenseSettings
from invoicebot.modules.expenses.texts_es import EXPENSES, PIECES
from invoicebot.modules.expenses.way import WAY_BACK

NAME = "expenses"


def _record(focus: Focus) -> str | None:
    """Name the expense a file sent now would join, when the focus is on one (R-G26)."""
    number = focus.state.get("number")
    return None if number is None else str(number)


async def _sync(seams: screens.Seams, erp: ErpConfig, task: TaskContext) -> None:
    await sync.run(seams.env(task.timezone), task, itf_on="bank" in erp.enabled)


async def _daily(seams: screens.Seams, erp: ErpConfig, held: asyncio.Event, task: TaskContext) -> None:
    env = seams.env(task.timezone)
    held.clear()
    # Against an unread book every folder looks unpaid, and a saved check never runs again.
    outcome = await daily.run(env, task)
    checked = await month_message.run(env, erp, task, held) if outcome.read else True
    if not (outcome.complete and checked):
        raise TaskDegraded("the expenses daily run left work undone")


async def _month_retry(seams: screens.Seams, erp: ErpConfig, held: asyncio.Event, task: TaskContext) -> None:
    """Run a monthly check held for unread statement lines once they are read (E-D751).

    Only a run that left the check waiting for unread lines follows up: the daily run claims its day,
    so the check would otherwise wait until tomorrow. A Drive or book failure is left to the next daily
    run (E-D090).
    """
    if not held.is_set():
        return
    env = seams.env(task.timezone)
    if await month_message.still_unread(env, erp, task):
        return
    held.clear()
    outcome = await daily.read_book(env, task)
    checked = await month_message.run(env, erp, task, held) if outcome.read else True
    if not (outcome.complete and checked):
        raise TaskDegraded("the expenses monthly retry left work undone")


async def _capture(seams: screens.Seams, task: TaskContext) -> None:
    """Open the company's receipts that capture delivered, or ask about them (R-G57)."""
    await capture_task.run(seams.env(task.timezone), task)


def build(
    erp: ErpConfig,
    roles: Roles,  # noqa: ARG001  # ModuleFactory
    deps: ModuleDeps | None,
    *,
    containers: Callable[[AsyncConnection[Any]], Awaitable[Sequence[tuple[int, str]]]] | None = None,
    goods: Callable[[AsyncConnection[Any]], Awaitable[Collection[int]]] | None = None,
    mail_door: MailDoor | None = None,
) -> Module:
    """Return the expenses module (R-G1); ``containers`` lists what a gasto may belong to (R-W6).

    ``goods`` lists the gastos Compras opened, which no container takes (R-W8); left out, nothing is
    refused, so wire it wherever ``containers`` is. ``mail_door`` is the company-mail list, for R-G80.

    Raises:
        ValueError: a seam the module needs is not wired, or ``modules.expenses`` is missing or bad.
    """
    ExpenseSettings.from_erp(erp)  # a bad section is named before what the server lacks
    if (
        deps is None
        or deps.folders is None
        or deps.sheets is None
        or deps.media is None
        or deps.data_dir is None
    ):
        raise ModuleOff("expenses needs Drive folders, the book sheet, the media seam and a data folder")
    settings = live.section(erp, deps.folders, deps.sheets)
    seams = screens.Seams(
        deps.folders,
        deps.sheets,
        settings,
        deps.data_dir,
        deps.media,
        deps.reader,
        deps.sunat,
        deps.slots,
        asyncio.Lock(),
        asyncio.Lock(),
        deps.mail,
        containers,
        goods,
        deps.invoices,
        deps.company_ruc,
        deps.company_mail,
        mail_door,
        deps.company_address,
    )
    deps.expenses_seams.held = seams  # the payer's door (R-Q65)
    held = asyncio.Event()
    every = timedelta(minutes=settings.current.copy_delay_minutes)
    return Module(
        name=NAME,
        reads_date_format=True,
        area=rights.AREA,
        title=AREA_TITLES[rights.AREA],
        commands=(MenuEntry(handler.COMMAND, PIECES["menu_title"]), guides.entry(guides.EXPENSES)),
        button_prefix=screens.PREFIX,
        handle=guides.WithGuide(handler.ExpensesHandler(seams), guides.EXPENSES),
        catalog=EXPENSES,
        way_back=WAY_BACK,
        files=FileSteps(
            frozenset(
                {
                    screens_new.PROOF_STEP,
                    screens_actions.PAY_STEP,
                    screens_attach.ATTACH_STEP,
                    screens_refund.PROOF_STEP,
                }
            ),
            _record,
            screens_attach.ATTACH_STEP,
            named=record_name,
            takes_none=screens_card.is_complete,
        ),
        daily=(ModuleTask("daily", lambda: settings.current.daily_at, partial(_daily, seams, erp, held)),),
        periodic=(
            PeriodicTask("sync", every, partial(_sync, seams, erp)),
            PeriodicTask("month_check", timedelta(minutes=10), partial(_month_retry, seams, erp, held)),
            PeriodicTask("capture", timedelta(minutes=1), partial(_capture, seams)),
        ),
        settings=settings,
        summary=daily.MissingSummary(),
        offer=proof_offer.build(seams),
    )
