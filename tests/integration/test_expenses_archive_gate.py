"""E-D800: the gate that lets ``old_book_archived`` start and run once a books check matched."""

import asyncio
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg.rows import class_row
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

from integration.catalog_db import COMPANY_RUC, catalog_fake_sunat, clear_catalog
from integration.expenses_db import add_party, category_id, clear_expenses
from integration.expenses_fakes import SETTINGS, FakeFolders, FakeMedia, FakeSheet
from integration.task_context import task_context
from invoicebot.kernel.access import Roles
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.registry import TaskContext, TaskDegraded
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules.expenses import expenses, module, sync
from invoicebot.modules.expenses.records import BookRow, ExpensesEnv, NewExpense, NewPayment
from invoicebot.modules.expenses.settings import Account, ExpenseSettings

pytestmark = pytest.mark.asyncio(loop_scope="session")

Pool = AsyncConnectionPool[AsyncConnection[Any]]

NOW = datetime(2026, 11, 30, 15, 0, tzinfo=UTC)
ACCOUNT = Account(code="BA-PEN", name="Banco A soles", currency="PEN", sheet_code="BCP S/")
FIRST_DATA_ROW = 7


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def _clean(db_pool: Pool) -> None:
    async with db_pool.connection() as conn:
        await clear_expenses(conn)
        await clear_catalog(conn)


@pytest.fixture
def sheet() -> FakeSheet:
    """A book with a header in rows 1 to 6, like the one the switch tests use."""
    fake = FakeSheet()
    for row in range(1, FIRST_DATA_ROW):
        fake.seed("book-sheet-id", "2026", row, ["header"])
    return fake


async def _open(db_pool: Pool, short_name: str = "Grifo Sur") -> int:
    """Open an expense paid 1200.00 on 14/11/2026 and return its id."""
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT id FROM catalog_parties WHERE short_name = %s", (short_name,))
        found = await cur.fetchone()
        party_id = int(found[0]) if found else await add_party(conn, short_name)
        new = NewExpense(
            year=2026,
            month=11,
            folder_nns=frozenset(),
            party_id=party_id,
            short_name=short_name,
            category_id=await category_id(conn, "Combustible"),
            invoice_expected=True,
            payment=NewPayment(Decimal("1200.00"), "PEN", date(2026, 11, 14), ACCOUNT, None),
        )
        return (await expenses.open_expense(conn, new, actor="ana", now=NOW)).id


async def _rows(db_pool: Pool) -> list[BookRow]:
    async with db_pool.connection() as conn, conn.cursor(row_factory=class_row(BookRow)) as cur:
        await cur.execute("SELECT * FROM expenses_book_rows ORDER BY id")
        return await cur.fetchall()


def _settings(archived: bool) -> dict[str, Any]:
    return {
        **SETTINGS,
        "book": {**SETTINGS["book"], "old_book_archived": archived},
        "generated_book": "generated-sheet-id",
    }


def _env(sheet: FakeSheet, settings: dict[str, Any], tmp_path: Path) -> ExpensesEnv:
    return ExpensesEnv(
        FakeFolders("root"),
        sheet,
        ExpenseSettings.model_validate(settings),
        tmp_path,
        ZoneInfo("America/Lima"),
        asyncio.Lock(),
        asyncio.Lock(),
    )


def _task(db_pool: Pool, sheet: FakeSheet, settings: dict[str, Any], tmp_path: Path) -> TaskContext:
    deps = ModuleDeps(
        sunat=catalog_fake_sunat(),
        company_ruc=COMPANY_RUC,
        folders=FakeFolders("root"),
        sheets=sheet,
        media=FakeMedia(),
        data_dir=tmp_path,
    )
    erp = ErpConfig(enabled=("expenses",), modules={"expenses": settings})
    return task_context(db_pool, module.build(erp, Roles("yo", frozenset()), deps), NOW)


async def _insert_check(db_pool: Pool, ran_at: datetime, result: dict[str, Any]) -> None:
    async with db_pool.connection() as conn:
        await conn.execute(
            "INSERT INTO expenses_checks (year, month, ran_at, result) VALUES (2026, 10, %s, %s)",
            (ran_at, Jsonb(result)),
        )


async def _archive_audits(db_pool: Pool) -> int:
    async with db_pool.connection() as conn:
        cur = await conn.execute(
            "SELECT count(*) FROM k_audit "
            "WHERE module = 'expenses' AND action = 'old_book_archive_started' AND subject = 'old_book'"
        )
        row = await cur.fetchone()
    assert row is not None
    return int(row[0])


async def test_gate_without_any_check_refuses_and_writes_no_audit(
    db_pool: Pool, sheet: FakeSheet, tmp_path: Path
) -> None:
    """E-D800: flag on with no monthly check raises TaskDegraded before staging or writing anything."""
    settings = _settings(archived=True)
    env = _env(sheet, settings, tmp_path)
    await _open(db_pool)
    before = await _rows(db_pool)
    with pytest.raises(TaskDegraded, match="old book archived without a matched check"):
        await sync.run(env, _task(db_pool, sheet, settings, tmp_path))
    assert await _rows(db_pool) == before
    assert sheet.writes == []
    assert await _archive_audits(db_pool) == 0


async def test_gate_newest_books_check_mismatched_refuses_and_writes_no_audit(
    db_pool: Pool, sheet: FakeSheet, tmp_path: Path
) -> None:
    """E-D800: flag on with the newest books check unmatched raises TaskDegraded and writes no audit."""
    settings = _settings(archived=True)
    env = _env(sheet, settings, tmp_path)
    await _open(db_pool)
    await _insert_check(db_pool, NOW - timedelta(days=2), {"books": {"match": False}})
    before = await _rows(db_pool)
    with pytest.raises(TaskDegraded, match="old book archived without a matched check"):
        await sync.run(env, _task(db_pool, sheet, settings, tmp_path))
    assert await _rows(db_pool) == before
    assert sheet.writes == []
    assert await _archive_audits(db_pool) == 0


async def test_gate_matched_check_runs_and_later_mismatch_still_runs_once(
    db_pool: Pool, sheet: FakeSheet, tmp_path: Path
) -> None:
    """E-D800: a matched books check starts the archive audit, and a later mismatch still runs."""
    settings = _settings(archived=True)
    env = _env(sheet, settings, tmp_path)
    await _open(db_pool)
    await _insert_check(db_pool, NOW - timedelta(days=2), {"books": {"match": True}})
    await sync.run(env, _task(db_pool, sheet, settings, tmp_path))
    assert [row.state for row in await _rows(db_pool)] == ["present"]
    assert await _archive_audits(db_pool) == 1

    await _open(db_pool, "Taller Sur")
    await _insert_check(db_pool, NOW - timedelta(days=1), {"books": {"match": False}})
    await sync.run(env, _task(db_pool, sheet, settings, tmp_path))
    assert [row.state for row in await _rows(db_pool)] == ["present", "present"]
    assert await _archive_audits(db_pool) == 1


async def test_gate_matched_check_then_newer_mismatched_books_check_refuses(
    db_pool: Pool, sheet: FakeSheet, tmp_path: Path
) -> None:
    """E-D800: a newer mismatched books check over a matched one raises TaskDegraded, no audit."""
    settings = _settings(archived=True)
    env = _env(sheet, settings, tmp_path)
    await _insert_check(db_pool, NOW - timedelta(days=2), {"books": {"match": True}})
    await _insert_check(db_pool, NOW - timedelta(days=1), {"books": {"match": False}})
    with pytest.raises(TaskDegraded, match="old book archived without a matched check"):
        await sync.run(env, _task(db_pool, sheet, settings, tmp_path))
    assert await _archive_audits(db_pool) == 0


async def test_gate_matched_check_then_newer_check_without_books_refuses(
    db_pool: Pool, sheet: FakeSheet, tmp_path: Path
) -> None:
    """E-D800: a newer check that skipped the books comparison does not count, no audit."""
    settings = _settings(archived=True)
    env = _env(sheet, settings, tmp_path)
    await _insert_check(db_pool, NOW - timedelta(days=2), {"books": {"match": True}})
    await _insert_check(db_pool, NOW - timedelta(days=1), {"items": []})
    with pytest.raises(TaskDegraded, match="old book archived without a matched check"):
        await sync.run(env, _task(db_pool, sheet, settings, tmp_path))
    assert await _archive_audits(db_pool) == 0


async def test_gate_flag_off_runs_without_audit(db_pool: Pool, sheet: FakeSheet, tmp_path: Path) -> None:
    """E-D800: flag off queries no check, syncs the book and writes no archive audit."""
    settings = _settings(archived=False)
    env = _env(sheet, settings, tmp_path)
    await _open(db_pool)
    await sync.run(env, _task(db_pool, sheet, settings, tmp_path))
    assert [row.state for row in await _rows(db_pool)] == ["present"]
    assert await _archive_audits(db_pool) == 0
