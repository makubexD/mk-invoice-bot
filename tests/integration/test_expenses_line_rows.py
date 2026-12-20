"""The row of an answered bank line, against real Postgres and a fake sheet (R-G45)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest
import pytest_asyncio
from psycopg.rows import class_row

from integration.catalog_db import COMPANY_RUC, catalog_fake_sunat
from integration.expenses_db import clear_expenses
from integration.expenses_fakes import SETTINGS, FakeFolders, FakeMedia, FakeSheet
from integration.task_context import task_context
from invoicebot.kernel.access import Roles
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.registry import TaskContext
from invoicebot.kernel.storage import Cell
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules.expenses import book, itf, matching, module
from invoicebot.modules.expenses.records import BookRow, ExpensesEnv
from invoicebot.modules.expenses.settings import Account, ExpenseSettings

pytestmark = pytest.mark.asyncio(loop_scope="session")

NOW = datetime(2026, 11, 14, 15, 0, tzinfo=UTC)
DAY = date(2026, 11, 14)
BANK_PEN = {"code": "BA-PEN", "name": "Banco A", "currency": "PEN", "sheet_code": "BA"}
BANK_USD = {"code": "BA-USD", "name": "Banco A USD", "currency": "USD", "sheet_code": "BU"}


def _settings(**changes: Any) -> ExpenseSettings:
    return ExpenseSettings.model_validate(
        {**SETTINGS, "accounts": [BANK_PEN, BANK_USD], "itf_start": "01/11/2026", **changes}
    )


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


@pytest.fixture
def task(db_pool: Any, tmp_path: Path) -> TaskContext:
    deps = ModuleDeps(
        sunat=catalog_fake_sunat(),
        company_ruc=COMPANY_RUC,
        folders=FakeFolders("root"),
        sheets=FakeSheet(),
        media=FakeMedia(),
        data_dir=tmp_path,
    )
    erp = ErpConfig(enabled=("expenses",), modules={"expenses": SETTINGS})
    expenses = module.build(erp, Roles("ana", frozenset()), deps)
    return task_context(db_pool, expenses, NOW)


def _account(bank: dict[str, str]) -> Account:
    return Account.model_validate(bank)


def _movement(
    account: Account,
    *,
    direction: matching.Direction = "out",
    amount: str = "150.00",
    own: bool = False,
    concept: str = "Cambio de moneda",
    line_key: str = "BA-PEN:2026-11:7",
) -> book.NewMovement:
    return book.NewMovement(
        account,
        line_key,
        DAY,
        direction,
        Decimal(amount),
        concept,
        own,
    )


async def _rows(db_pool: Any) -> list[BookRow]:
    async with db_pool.connection() as conn, conn.cursor(row_factory=class_row(BookRow)) as cur:
        await cur.execute("SELECT * FROM expenses_book_rows ORDER BY id")
        return await cur.fetchall()


async def _actions(db_pool: Any) -> list[str]:
    async with db_pool.connection() as conn:
        cur = await conn.execute(
            "SELECT action FROM k_audit WHERE module = 'expenses' AND action = 'movement_added'"
        )
        return [str(found[0]) for found in await cur.fetchall()]


async def _cells(env: ExpensesEnv, row: int) -> list[Cell]:
    found = await env.sheets.read(env.settings.book.spreadsheet_id, env.settings.book.tab, row, row, "A", "G")
    return found[0] if found else []


@pytest.mark.parametrize(
    ("bank", "direction", "columns"),
    [
        (BANK_PEN, "out", (None, Decimal("150.00"), None, None)),
        (BANK_PEN, "in", (Decimal("150.00"), None, None, None)),
        (BANK_USD, "out", (None, None, None, Decimal("150.00"))),
        (BANK_USD, "in", (None, None, Decimal("150.00"), None)),
    ],
    ids=["PEN out", "PEN in", "USD out", "USD in"],
)
async def test_an_answered_line_writes_one_row_in_its_currency_and_direction(
    db_pool: Any, bank: dict[str, str], direction: matching.Direction, columns: tuple[Decimal | None, ...]
) -> None:
    """R-G45: a movement row takes its amount in the in or out column of the account's currency once."""
    movement = _movement(_account(bank), direction=direction)
    async with db_pool.connection() as conn:
        first = await book.record_movement(conn, movement, actor="ana", now=NOW)
        assert await book.record_movement(conn, movement, actor="ana", now=NOW) == first
        await conn.commit()

    rows = await _rows(db_pool)
    assert len(rows) == 1
    row = rows[0]
    assert (row.id, row.origin, row.kind, row.state) == (first, "bot", "movement", "pending")
    assert (row.idem_key, row.sheet_code, row.row_date, row.date_text, row.concept) == (
        "line:BA-PEN:2026-11:7",
        bank["sheet_code"],
        DAY,
        "14/11/2026",
        "Cambio de moneda",
    )
    assert (row.in_pen, row.out_pen, row.in_usd, row.out_usd) == columns
    assert await _actions(db_pool) == ["movement_added"]


async def test_an_own_account_exchange_is_a_transfer(db_pool: Any) -> None:
    """R-G45: an exchange between own accounts is one transfer row, written once."""
    movement = _movement(_account(BANK_PEN), own=True)
    async with db_pool.connection() as conn:
        first = await book.record_movement(conn, movement, actor="ana", now=NOW)
        assert await book.record_movement(conn, movement, actor="ana", now=NOW) == first
        await conn.commit()

    rows = await _rows(db_pool)
    assert [(row.id, row.kind, row.out_pen) for row in rows] == [(first, "transfer", Decimal("150.00"))]


async def test_append_pending_writes_a_movement_and_a_transfer_to_the_sheet(
    db_pool: Any, env: ExpensesEnv
) -> None:
    """R-G45: both a movement and a transfer row are appended to the sheet and become present."""
    async with db_pool.connection() as conn:
        await book.record_movement(conn, _movement(_account(BANK_PEN)), actor="ana", now=NOW)
        await book.record_movement(
            conn,
            _movement(
                _account(BANK_PEN), own=True, concept="Préstamo de socio -- Ana", line_key="BA:2026-11:8"
            ),
            actor="ana",
            now=NOW,
        )
        await conn.commit()

    result = await book.append_pending(db_pool.connection, env.sheets, env.settings.book, NOW)

    assert result.written == [7, 8]
    assert [row.state for row in await _rows(db_pool)] == ["present", "present"]
    assert await _cells(env, 7) == [
        "BA",
        "14/11/2026",
        "Cambio de moneda",
        None,
        Decimal("150.00"),
        None,
        None,
    ]
    assert await _cells(env, 8) == [
        "BA",
        "14/11/2026",
        "Préstamo de socio -- Ana",
        None,
        Decimal("150.00"),
        None,
        None,
    ]


async def test_itf_counts_a_movement_and_not_a_transfer(
    db_pool: Any, env: ExpensesEnv, task: TaskContext
) -> None:
    """R-G41: a S/ 2,000.00 movement pays 0.10 of ITF and a transfer of the same amount pays nothing."""
    async with db_pool.connection() as conn:
        await book.record_movement(
            conn, _movement(_account(BANK_PEN), amount="2000.00"), actor="ana", now=NOW
        )
        await book.record_movement(
            conn,
            _movement(_account(BANK_PEN), amount="2000.00", own=True, line_key="BA-PEN:2026-11:8"),
            actor="ana",
            now=NOW,
        )
        await conn.commit()

    await itf.refresh(env, task)

    itf_rows = [row for row in await _rows(db_pool) if row.kind == "itf"]
    assert [(row.row_date, row.out_pen) for row in itf_rows] == [(DAY, Decimal("0.10"))]
