"""The ``invoicebot expenses-month-move`` command: move expenses to the month of their first payment (R-G8).

Without ``--apply`` it only prints what each move would do. The lines carry numbers and folder and file names,
no amounts; they go to the terminal only (R-9.16: no data in a log).
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import psycopg
import psycopg_pool
from psycopg import AsyncConnection

from invoicebot.auth.msal_cache import AuthRequired
from invoicebot.config.models import Config
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.storage import Folders, SheetValues, StorageUnavailable
from invoicebot.modules.expenses import month_move, month_renumber
from invoicebot.modules.expenses.records import ExpensesEnv
from invoicebot.modules.expenses.settings import ExpenseSettings
from invoicebot.settings import Settings
from invoicebot.sinks.google_api import GoogleError
from invoicebot.store.db import create_pool

_UNREADABLE = "expenses-month-move: Drive, the sheet or the database failed ({kind}); run it again"
_STOPPED = "{number}: stopped ({kind}); run the same command again, it finishes what is left"
_UNKNOWN = "{number}: no such expense"
_REFUSED = "{number}: not moved, {reason}"
_PREVIEW_END = "vista previa: no se cambió nada (agregue --apply para mover)"

#: Opens the Drive and Sheets of the ERP's Google account for one run.
type Opener = Callable[[Settings, Config, str], AbstractAsyncContextManager[tuple[Folders, SheetValues]]]


@dataclass(frozen=True)
class MoveRun:
    """What one command run was asked to do."""

    numbers: Sequence[str]
    apply: bool


async def expense_ids(conn: AsyncConnection[Any], numbers: Sequence[str]) -> dict[str, int | None]:
    """Find each expense by its number; an old number finds the expense a stopped run already renumbered."""
    found: dict[str, int | None] = {}
    for number in numbers:
        cur = await conn.execute("SELECT id FROM expenses_expenses WHERE number = %s", (number,))
        row = await cur.fetchone()
        if row is None:
            cur = await conn.execute(
                "SELECT e.id FROM k_audit a JOIN expenses_expenses e ON e.number = a.detail->>'to' "
                "WHERE a.module = 'expenses' AND a.action = %s AND a.detail->>'from' = %s "
                "ORDER BY a.id DESC LIMIT 1",
                (month_move.ACTION, number),
            )
            row = await cur.fetchone()
        found[number] = None if row is None else int(row[0])
    return found


async def run_move(
    settings: Settings,
    cfg: Config,
    erp: ErpConfig,
    run: MoveRun,
    *,
    opener: Opener,
    show: Callable[[str], None],
) -> int:
    """Preview or move the expenses; return 0 when all went well, 1 when one was refused or Drive failed."""
    if settings.database_url is None:
        raise ValueError("expenses-month-move needs DATABASE_URL")
    expense_settings = ExpenseSettings.from_erp(erp)
    pool = create_pool(settings.database_url)
    await pool.open(wait=True)

    @asynccontextmanager
    async def tx() -> AsyncIterator[AsyncConnection[Any]]:
        async with pool.connection() as conn, conn.transaction():
            yield conn

    status = 0
    try:
        async with opener(settings, cfg, expense_settings.account) as (folders, sheets):
            env = ExpensesEnv(
                folders,
                sheets,
                expense_settings,
                settings.data_dir,
                ZoneInfo(cfg.owner.timezone),
                asyncio.Lock(),
                asyncio.Lock(),
            )
            async with tx() as conn:
                ids = await expense_ids(conn, run.numbers)
            for number, expense_id in ids.items():
                if expense_id is None:
                    show(_UNKNOWN.format(number=number))
                    status = 1
                    continue
                status = max(status, await _one(tx, env, expense_id, number, run, show))
    except (
        AuthRequired,
        GoogleError,
        StorageUnavailable,
        httpx.HTTPError,
        psycopg.Error,
        psycopg_pool.PoolTimeout,
    ) as err:
        show(_UNREADABLE.format(kind=type(err).__name__))
        return 1
    finally:
        await pool.close()
    if not run.apply:
        show(_PREVIEW_END)
    return status


async def _one(
    tx: Callable[[], AbstractAsyncContextManager[AsyncConnection[Any]]],
    env: ExpensesEnv,
    expense_id: int,
    number: str,
    run: MoveRun,
    show: Callable[[str], None],
) -> int:
    try:
        if run.apply:
            done = await month_move.apply(tx, env, expense_id, now=datetime.now(UTC))
            show(f"movido: {done.old_number} -> {done.number}")
        else:
            done = await month_move.plan(tx, env, expense_id)
        for line in done.lines():
            show(line)
    except month_move.MoveRefused as err:
        show(_REFUSED.format(number=number, reason=err))
        return 1
    except (StorageUnavailable, GoogleError, httpx.HTTPError) as err:
        show(_STOPPED.format(number=number, kind=type(err).__name__))
        return 1
    return 0


@dataclass(frozen=True)
class RenumberRun:
    """What one ``expenses-month-renumber`` run was asked to do."""

    year: int
    month: int
    retire: Sequence[str]
    apply: bool


_RENUMBER_UNREADABLE = (
    "expenses-month-renumber: Drive, the sheet or the database failed ({kind}); run it again"
)
_RENUMBER_END = "vista previa: no se cambió nada (agregue --apply para renumerar)"
_RENUMBER_REFUSED = "mes {month}: not renumbered, {reason}"


async def run_renumber(
    settings: Settings,
    cfg: Config,
    erp: ErpConfig,
    run: RenumberRun,
    *,
    opener: Opener,
    show: Callable[[str], None],
) -> int:
    """Preview or renumber one month; return 0 when it went well, 1 when it was refused or Drive failed."""
    if settings.database_url is None:
        raise ValueError("expenses-month-renumber needs DATABASE_URL")
    expense_settings = ExpenseSettings.from_erp(erp)
    pool = create_pool(settings.database_url)
    await pool.open(wait=True)

    @asynccontextmanager
    async def tx() -> AsyncIterator[AsyncConnection[Any]]:
        async with pool.connection() as conn, conn.transaction():
            yield conn

    try:
        async with opener(settings, cfg, expense_settings.account) as (folders, sheets):
            env = ExpensesEnv(
                folders,
                sheets,
                expense_settings,
                settings.data_dir,
                ZoneInfo(cfg.owner.timezone),
                asyncio.Lock(),
                asyncio.Lock(),
            )
            retire = tuple(run.retire)
            if run.apply:
                done = await month_renumber.apply(
                    tx, env, (run.year, run.month), retire, now=datetime.now(UTC)
                )
                show("renumerado")
            else:
                done = await month_renumber.plan(tx, env, run.year, run.month, retire)
            for line in done.lines():
                show(line)
    except month_renumber.RenumberRefused as err:
        show(_RENUMBER_REFUSED.format(month=f"{run.year}-{run.month:02d}", reason=err))
        return 1
    except (
        AuthRequired,
        GoogleError,
        StorageUnavailable,
        httpx.HTTPError,
        psycopg.Error,
        psycopg_pool.PoolTimeout,
    ) as err:
        show(_RENUMBER_UNREADABLE.format(kind=type(err).__name__))
        return 1
    finally:
        await pool.close()
    if not run.apply:
        show(_RENUMBER_END)
    return 0
