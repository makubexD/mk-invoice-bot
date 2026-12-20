"""R-G43: the ITF pass with matched months and fee rows, and the bot's fee rows."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Sequence
from datetime import UTC, datetime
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
from invoicebot.modules.bank import store as bank_store
from invoicebot.modules.bank.lines import Line, Read
from invoicebot.modules.expenses import book, module, sync
from invoicebot.modules.expenses.records import BookRow, ExpensesEnv
from invoicebot.modules.expenses.settings import Account, ExpenseSettings

pytestmark = pytest.mark.asyncio(loop_scope="session")

NOW = datetime(2026, 11, 14, 15, 0, tzinfo=UTC)
TODAY = "14/11/2026"
START = "01/11/2026"
BANK_PEN = {"code": "BA-PEN", "name": "Banco A", "currency": "PEN", "sheet_code": "BA"}


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def _no_expenses(db_pool: Any) -> AsyncIterator[None]:
    async with db_pool.connection() as conn:
        await clear_expenses(conn)
    yield
    async with db_pool.connection() as conn:
        await clear_expenses(conn)


def _settings(**changes: Any) -> ExpenseSettings:
    return ExpenseSettings.model_validate({**SETTINGS, "accounts": [BANK_PEN], "itf_start": START, **changes})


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


def _task(db_pool: Any, tmp_path: Path, now: datetime = NOW) -> TaskContext:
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
    return task_context(db_pool, expenses, now)


@pytest.fixture
def task(db_pool: Any, tmp_path: Path) -> TaskContext:
    return _task(db_pool, tmp_path)


def _seed(env: ExpensesEnv, row: int, *values: Cell) -> None:
    env.sheets.seed(env.settings.book.spreadsheet_id, env.settings.book.tab, row, values)


async def _cells(env: ExpensesEnv, row: int) -> list[Cell]:
    found = await env.sheets.read(env.settings.book.spreadsheet_id, env.settings.book.tab, row, row, "A", "G")
    return found[0] if found else []


async def _rows(db_pool: Any) -> list[BookRow]:
    async with db_pool.connection() as conn, conn.cursor(row_factory=class_row(BookRow)) as cur:
        await cur.execute("SELECT * FROM expenses_book_rows ORDER BY id")
        return await cur.fetchall()


async def _run(env: ExpensesEnv, task: TaskContext) -> None:
    await sync.run(env, task, itf_on=True)


async def _match_month(db_pool: Any, code: str, year: int, month: int) -> None:
    async with db_pool.connection() as conn:
        await bank_store.record_statement(
            conn,
            account_code=code,
            year=year,
            month=month,
            file_id="f1",
            file_name="2026-11.pdf",
            total_in=None,
            total_out=None,
            closing_balance=None,
            filed_by="yo",
        )
        assert await bank_store.save_matches(conn, code, year, month, {})
        await conn.commit()


def _account() -> Account:
    return Account.model_validate(BANK_PEN)


async def _file_statement(db_pool: Any, year: int, month: int, lines: Sequence[Line]) -> None:
    total_in = sum((line.amount for line in lines if line.direction == "in"), Decimal("0.00"))
    total_out = sum((line.amount for line in lines if line.direction == "out"), Decimal("0.00"))
    read = Read(lines=tuple(lines), total_in=total_in, total_out=total_out, closing=-total_out)
    async with db_pool.connection() as conn:
        await bank_store.record_statement(
            conn,
            account_code="BA-PEN",
            year=year,
            month=month,
            file_id="f1",
            file_name="2026-12.pdf",
            total_in=total_in,
            total_out=total_out,
            closing_balance=-total_out,
            filed_by="yo",
        )
        assert await bank_store.save_lines(conn, "BA-PEN", year, month, read)
        await conn.commit()


async def test_a_matched_month_freezes_its_itf_rows_and_its_other_days(
    db_pool: Any, env: ExpensesEnv, task: TaskContext
) -> None:
    """R-G43: a matched month changes no ITF row and a day with no row gets none."""
    _seed(env, 7, "BA", TODAY, "Pago", None, Decimal("2500.00"))
    await _run(env, task)
    await _match_month(db_pool, "BA-PEN", 2026, 11)
    _seed(env, 9, "BA", TODAY, "Pago 2", None, Decimal("1000.00"))
    _seed(env, 10, "BA", "10/11/2026", "Pago 3", None, Decimal("2500.00"))

    await _run(env, task)

    itf_rows = [row for row in await _rows(db_pool) if row.kind == "itf"]
    assert [(row.row_date, row.out_pen, row.concept) for row in itf_rows] == [
        (datetime(2026, 11, 14, tzinfo=UTC).date(), Decimal("0.10"), book.ITF_CONCEPT)
    ]
    assert (await _cells(env, 8))[4] == Decimal("0.10")
    assert not any(await _cells(env, 11))


async def test_a_confirmed_itf_row_stays_as_it_is_in_a_matched_month(
    db_pool: Any, env: ExpensesEnv, task: TaskContext
) -> None:
    """R-G43: an ITF row reading 'ITF' keeps its concept and amount."""
    _seed(env, 7, "BA", TODAY, "Pago", None, Decimal("2500.00"))
    await _match_month(db_pool, "BA-PEN", 2026, 11)
    async with db_pool.connection() as conn:
        await book.record_itf(
            conn,
            _account(),
            datetime(2026, 11, 14, tzinfo=UTC).date(),
            Decimal("0.07"),
            NOW,
            concept=book.ITF_CONFIRMED,
        )
        await conn.commit()

    await _run(env, task)

    itf_rows = [row for row in await _rows(db_pool) if row.kind == "itf"]
    assert [(row.concept, row.out_pen, row.state) for row in itf_rows] == [
        (book.ITF_CONFIRMED, Decimal("0.07"), "present")
    ]
    assert (await _cells(env, 8))[2] == book.ITF_CONFIRMED


async def test_a_confirmed_itf_row_at_the_month_boundary_is_not_rewritten(
    db_pool: Any, env: ExpensesEnv, tmp_path: Path
) -> None:
    """R-G43: a row confirmed by December stays ITF with its amount after a new 30 Nov movement."""
    task = _task(db_pool, tmp_path, datetime(2026, 12, 2, 15, 0, tzinfo=UTC))
    day = datetime(2026, 11, 30, tzinfo=UTC).date()
    _seed(env, 7, "BA", "30/11/2026", "Pago", None, Decimal("2500.00"))
    await _run(env, task)
    await _file_statement(
        db_pool,
        2026,
        12,
        (Line(datetime(2026, 12, 1, tzinfo=UTC).date(), "IMPUESTO ITF", "out", Decimal("0.10")),),
    )
    await _run(env, task)
    _seed(env, 9, "BA", "30/11/2026", "Pago 2", None, Decimal("1000.00"))

    await _run(env, task)

    itf_rows = [row for row in await _rows(db_pool) if row.kind == "itf"]
    assert [(row.row_date, row.concept, row.out_pen) for row in itf_rows] == [
        (day, book.ITF_CONFIRMED, Decimal("0.10"))
    ]
    assert (await _cells(env, 8))[2] == book.ITF_CONFIRMED
    assert (await _cells(env, 8))[4] == Decimal("0.10")
    async with db_pool.connection() as conn:
        assert await bank_store.matched_months(conn) == {("BA-PEN", 2026, 12)}


async def test_a_fee_row_adds_no_itf(db_pool: Any, env: ExpensesEnv, task: TaskContext) -> None:
    """R-G43: a fee row is not a movement and pays no ITF."""
    async with db_pool.connection() as conn:
        await book.record_fee(
            conn,
            _account(),
            "BA-PEN:2026-11:1",
            datetime(2026, 11, 14, tzinfo=UTC).date(),
            Decimal("2500.00"),
            NOW,
        )
        await conn.commit()

    await _run(env, task)

    assert [row.kind for row in await _rows(db_pool)] == ["fee"]
    assert not any(row.kind == "itf" for row in await _rows(db_pool))


async def test_record_fee_twice_gives_one_row_and_the_same_id(db_pool: Any) -> None:
    """R-G43: recording the same fee line twice is idempotent and audited once."""
    day = datetime(2026, 11, 14, tzinfo=UTC).date()
    async with db_pool.connection() as conn:
        first = await book.record_fee(conn, _account(), "BA-PEN:2026-11:1", day, Decimal("12.50"), NOW)
        second = await book.record_fee(conn, _account(), "BA-PEN:2026-11:1", day, Decimal("12.50"), NOW)
        await conn.commit()
        cur = await conn.execute(
            "SELECT detail->>'amount' FROM k_audit WHERE module = 'expenses' AND action = 'fee_added'"
        )
        audited = await cur.fetchall()

    rows = await _rows(db_pool)
    assert first == second
    assert [
        (row.id, row.origin, row.kind, row.idem_key, row.concept, row.out_pen, row.state) for row in rows
    ] == [(first, "bot", "fee", "fee:BA-PEN:2026-11:1", "Comisión bancaria", Decimal("12.50"), "pending")]
    assert audited == [("12.50",)]


async def test_a_pending_fee_row_is_appended_to_the_sheet(
    db_pool: Any, env: ExpensesEnv, task: TaskContext
) -> None:
    """R-G43: a pending fee row is appended to the sheet as a money-out row."""
    day = datetime(2026, 11, 14, tzinfo=UTC).date()
    async with db_pool.connection() as conn:
        await book.record_fee(conn, _account(), "BA-PEN:2026-11:1", day, Decimal("12.50"), NOW)
        await conn.commit()

    result = await book.append_pending(task.transaction, env.sheets, env.settings.book, NOW)

    assert result.written == [7]
    assert await _cells(env, 7) == [
        "BA",
        TODAY,
        "Comisión bancaria",
        None,
        Decimal("12.50"),
        None,
        None,
    ]
    assert [row.state for row in await _rows(db_pool)] == ["present"]
