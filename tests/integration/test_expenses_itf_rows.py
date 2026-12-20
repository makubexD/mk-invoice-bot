"""A bot ITF row with no expense, against real Postgres and a fake sheet (R-G41)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest
import pytest_asyncio

from integration.catalog_db import COMPANY_RUC, catalog_fake_sunat
from integration.expenses_db import clear_expenses
from integration.expenses_fakes import SETTINGS, FakeFolders, FakeMedia, FakeSheet
from integration.task_context import task_context
from invoicebot.kernel.access import Roles
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.storage import Cell
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules.expenses import after, book, book_owner, module
from invoicebot.modules.expenses.records import ExpensesEnv
from invoicebot.modules.expenses.settings import ExpenseSettings

pytestmark = pytest.mark.asyncio(loop_scope="session")

NOW = datetime(2026, 11, 14, 15, 0, tzinfo=UTC)
BANK = {"code": "BA-PEN", "name": "Banco A", "currency": "PEN", "sheet_code": "BA"}


def _settings(**changes: Any) -> ExpenseSettings:
    return ExpenseSettings.model_validate({**SETTINGS, "accounts": [BANK], **changes})


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def _no_expenses(db_pool: Any) -> AsyncIterator[None]:
    async with db_pool.connection() as conn:
        await clear_expenses(conn)
    yield
    async with db_pool.connection() as conn:
        await clear_expenses(conn)


@pytest.fixture
def env(tmp_path: Path) -> ExpensesEnv:
    return ExpensesEnv(
        FakeFolders("root"),
        FakeSheet(),
        _settings(),
        tmp_path,
        ZoneInfo("America/Lima"),
        asyncio.Lock(),
        asyncio.Lock(),
    )


async def _add_itf(pool: Any) -> int:
    async with pool.connection() as conn:
        cur = await conn.execute(
            "INSERT INTO expenses_book_rows (origin, idem_key, sheet_code, row_date, date_text, "
            "concept, out_pen, state, kind) "
            "VALUES ('bot', 'itf:BA:2026-11-14', 'BA', '2026-11-14', '14/11/2026', "
            "'ITF -- calculado', 0.05, 'pending', 'itf') RETURNING id"
        )
        found = await cur.fetchone()
        assert found is not None
        return int(found[0])


async def _append(pool: Any, env: ExpensesEnv) -> book.AppendResult:
    return await book.append_pending(pool.connection, env.sheets, env.settings.book, NOW)


async def _cells(env: ExpensesEnv, row: int) -> list[Cell]:
    found = await env.sheets.read(env.settings.book.spreadsheet_id, env.settings.book.tab, row, row, "A", "G")
    return found[0] if found else []


async def _rows(pool: Any) -> list[tuple[str, str, str]]:
    async with pool.connection() as conn:
        cur = await conn.execute("SELECT origin, kind, state FROM expenses_book_rows ORDER BY id")
        return [tuple(found) for found in await cur.fetchall()]


async def test_a_pending_itf_row_is_written_to_the_sheet(db_pool: Any, env: ExpensesEnv) -> None:
    """R-G41: a pending ITF row with no expense is appended and becomes present."""
    await _add_itf(db_pool)

    result = await _append(db_pool, env)

    assert result.written == [7]
    assert await _cells(env, 7) == [
        "BA",
        "14/11/2026",
        "ITF -- calculado",
        None,
        Decimal("0.05"),
        None,
        None,
    ]
    assert await _rows(db_pool) == [("bot", "itf", "present")]


async def test_the_owner_sync_leaves_a_present_itf_row_alone(db_pool: Any, env: ExpensesEnv) -> None:
    """R-G41: the owner sync keeps a presented ITF row and creates no owner row for it."""
    await _add_itf(db_pool)
    await _append(db_pool, env)

    synced = await book_owner.sync_owner_rows(db_pool.connection, env.sheets, env.settings.book, NOW)

    assert (synced.added, synced.gone) == (0, [])
    assert await _rows(db_pool) == [("bot", "itf", "present")]


async def test_a_missing_itf_row_is_marked_gone_and_reported(
    db_pool: Any, env: ExpensesEnv, tmp_path: Path
) -> None:
    """R-G41: deleting the sheet row marks the ITF row gone, and GA-021 is queued without error."""
    row_id = await _add_itf(db_pool)
    await _append(db_pool, env)
    del env.sheets.grid[(env.settings.book.spreadsheet_id, env.settings.book.tab)][7]

    synced = await book_owner.sync_owner_rows(db_pool.connection, env.sheets, env.settings.book, NOW)
    deps = ModuleDeps(
        sunat=catalog_fake_sunat(),
        company_ruc=COMPANY_RUC,
        folders=env.folders,
        sheets=env.sheets,
        media=FakeMedia(),
        data_dir=tmp_path,
    )
    erp = ErpConfig(enabled=("expenses",), modules={"expenses": SETTINGS})
    expenses = module.build(erp, Roles("ana", frozenset()), deps)
    async with db_pool.connection() as conn:
        last = await (await conn.execute("SELECT coalesce(max(id), 0) FROM outbox")).fetchone()
        assert last is not None
        await after.report_gone(task_context(db_pool, expenses, NOW))
        cur = await conn.execute(
            "SELECT payload_json->>'rule_id' FROM outbox WHERE id > %s ORDER BY id", (last[0],)
        )
        assert await cur.fetchall() == [("GA-021",)]
        await conn.execute("DELETE FROM outbox WHERE id > %s", (last[0],))

    assert [row.id for row in synced.gone] == [row_id]
    assert await _rows(db_pool) == [("bot", "itf", "gone")]
