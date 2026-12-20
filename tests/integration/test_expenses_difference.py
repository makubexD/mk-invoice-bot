"""R-G44: the two buttons that answer a difference between the statement and the book."""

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
from psycopg import AsyncConnection
from psycopg.rows import class_row
from psycopg_pool import AsyncConnectionPool

from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    DB_CHATTER,
    OWNER,
    SENDER,
    CatalogChat,
    Replies,
    clean_catalog_chat,
)
from integration.catalog_db import COMPANY_RUC, catalog_fake_sunat
from integration.expenses_db import clear_expenses
from integration.expenses_fakes import SETTINGS, FakeFolders, FakeMedia, FakeSheet
from integration.task_context import task_context
from invoicebot.kernel import store
from invoicebot.kernel.access import Roles
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.registry import TaskContext
from invoicebot.kernel.storage import Cell, StorageRefused
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules import AVAILABLE
from invoicebot.modules.bank import store as bank_store
from invoicebot.modules.bank.lines import Line, Read
from invoicebot.modules.expenses import book, module, reconcile, sync
from invoicebot.modules.expenses.records import BookRow, ExpensesEnv
from invoicebot.modules.expenses.settings import ExpenseSettings

pytestmark = pytest.mark.asyncio(loop_scope="session")

Pool = AsyncConnectionPool[AsyncConnection[Any]]

NOW = datetime(2026, 11, 14, 15, 0, tzinfo=UTC)
BANK_PEN = {"code": "BA-PEN", "name": "Banco A", "currency": "PEN", "sheet_code": "BA"}
FACTORIES = {name: AVAILABLE[name] for name in ("admin", "catalog", "expenses")}


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def _no_expenses(db_pool: Pool) -> AsyncIterator[None]:
    async with db_pool.connection() as conn:
        await clear_expenses(conn)
    yield
    async with db_pool.connection() as conn:
        await clear_expenses(conn)
        await conn.execute("DELETE FROM k_grants")
        await conn.execute("DELETE FROM k_people")
        await conn.commit()


class _Sheet(FakeSheet):
    """A sheet that can refuse its next write with ``StorageRefused``."""

    def __init__(self) -> None:
        super().__init__()
        self.refuse_writes = 0

    async def write(
        self,
        spreadsheet_id: str,
        tab: str,
        row: int,
        first_col: str,
        values: Sequence[Cell],
    ) -> None:
        if self.refuse_writes:
            self.refuse_writes -= 1
            raise StorageRefused("refused")
        await super().write(spreadsheet_id, tab, row, first_col, values)


def _settings() -> ExpenseSettings:
    return ExpenseSettings.model_validate({**SETTINGS, "accounts": [BANK_PEN], "itf_start": "01/11/2026"})


def _env(sheet: FakeSheet, folders: FakeFolders, tmp_path: Path) -> ExpensesEnv:
    return ExpensesEnv(
        folders,
        sheet,
        _settings(),
        tmp_path,
        ZoneInfo("America/Lima"),
        asyncio.Lock(),
        asyncio.Lock(),
    )


def _task(db_pool: Pool, tmp_path: Path, folders: FakeFolders, sheet: FakeSheet) -> TaskContext:
    deps = ModuleDeps(
        sunat=catalog_fake_sunat(),
        company_ruc=COMPANY_RUC,
        folders=folders,
        sheets=sheet,
        media=FakeMedia(),
        data_dir=tmp_path,
    )
    erp = ErpConfig(enabled=("expenses",), modules={"expenses": SETTINGS})
    return task_context(db_pool, module.build(erp, Roles("yo", frozenset()), deps), NOW)


def _chat(
    db_pool: Pool,
    tmp_path: Path,
    *,
    sheet: FakeSheet,
    folders: FakeFolders,
    sender: str = OWNER,
    accounts: Sequence[dict[str, str]] = (BANK_PEN,),
) -> CatalogChat:
    deps = ModuleDeps(
        sunat=catalog_fake_sunat(),
        company_ruc=COMPANY_RUC,
        folders=folders,
        sheets=sheet,
        media=FakeMedia(),
        data_dir=tmp_path,
    )
    chat = CatalogChat(db_pool, tmp_path, "telegram", factories=FACTORIES, deps=deps, sender=sender)
    chat.erp_modules = {
        "expenses": {**SETTINGS, "itf_start": "01/11/2026"},
        "bank": {"accounts": list(accounts)},
    }
    return chat


def _seed(env: ExpensesEnv, row: int, *values: Cell) -> None:
    env.sheets.seed(env.settings.book.spreadsheet_id, env.settings.book.tab, row, values)


async def _cells(env: ExpensesEnv, row: int) -> list[Cell]:
    found = await env.sheets.read(env.settings.book.spreadsheet_id, env.settings.book.tab, row, row, "A", "G")
    return found[0] if found else []


async def _rows(db_pool: Pool) -> list[BookRow]:
    async with db_pool.connection() as conn, conn.cursor(row_factory=class_row(BookRow)) as cur:
        await cur.execute("SELECT * FROM expenses_book_rows ORDER BY id")
        return await cur.fetchall()


async def _file_statement(db_pool: Pool, lines: Sequence[Line]) -> None:
    total_in = sum((line.amount for line in lines if line.direction == "in"), Decimal("0.00"))
    total_out = sum((line.amount for line in lines if line.direction == "out"), Decimal("0.00"))
    read = Read(lines=tuple(lines), total_in=total_in, total_out=total_out, closing=-total_out)
    async with db_pool.connection() as conn:
        await bank_store.record_statement(
            conn,
            account_code="BA-PEN",
            year=2026,
            month=11,
            file_id="f1",
            file_name="2026-11.pdf",
            total_in=total_in,
            total_out=total_out,
            closing_balance=-total_out,
            filed_by="yo",
        )
        assert await bank_store.save_lines(conn, "BA-PEN", 2026, 11, read)
        await conn.commit()


async def _itf_question(db_pool: Pool, env: ExpensesEnv, task: TaskContext) -> None:
    day = datetime(2026, 11, 14, tzinfo=UTC).date()
    _seed(env, 7, "BA", "14/11/2026", "Pago", None, Decimal("2500.00"))
    await sync.run(env, task, itf_on=True)
    await _file_statement(
        db_pool,
        (
            Line(day, "PAGO PROVEEDOR EJEMPLO", "out", Decimal("2500.00")),
            Line(day, "IMPUESTO ITF", "out", Decimal("0.15")),
        ),
    )
    await sync.run(env, task, itf_on=True)


async def _expense_question(db_pool: Pool, env: ExpensesEnv, task: TaskContext) -> None:
    day = datetime(2026, 11, 14, tzinfo=UTC).date()
    _seed(env, 7, "BA", "14/11/2026", "Taxi centro", None, Decimal("120.00"))
    await sync.run(env, task, itf_on=True)
    await _file_statement(db_pool, (Line(day, "TAXI EJEMPLO", "out", Decimal("125.00")),))
    await sync.run(env, task, itf_on=True)


async def _line(db_pool: Pool, nn: int) -> tuple[str | None, int | None, int | None]:
    async with db_pool.connection() as conn:
        cur = await conn.execute(
            "SELECT answer, book_row_id, asked_row_id FROM bank_lines "
            "WHERE account_code = 'BA-PEN' AND year = 2026 AND month = 11 AND nn = %s",
            (nn,),
        )
        found = await cur.fetchone()
    assert found is not None
    return found


async def _audits(db_pool: Pool, action: str) -> list[tuple[str, str, dict[str, Any]]]:
    async with db_pool.connection() as conn:
        cur = await conn.execute(
            "SELECT actor_profile_id, subject, detail FROM k_audit "
            "WHERE module = 'expenses' AND action = %s ORDER BY id",
            (action,),
        )
        return [tuple(found) for found in await cur.fetchall()]


async def test_fix_on_an_itf_row_writes_the_banks_amount_and_itf(db_pool: Pool, tmp_path: Path) -> None:
    """R-G44: "Corregir" on an ITF difference writes the bank's amount and the ITF concept."""
    sheet, folders = _Sheet(), FakeFolders("root")
    env, task = _env(sheet, folders, tmp_path), _task(db_pool, tmp_path, folders, sheet)
    await _itf_question(db_pool, env, task)
    chat = _chat(db_pool, tmp_path, sheet=sheet, folders=folders)
    itf_row = next(row for row in await _rows(db_pool) if row.kind == "itf")

    replies = await chat.press(reconcile.difference_ids("BA-PEN", 2026, 11, 2)[1])

    assert [(r.rule_id, r.text) for r in replies] == [
        ("GA-569", "Gastos\nCorregido: el libro tiene S/ 0.15.")
    ]
    stored = next(row for row in await _rows(db_pool) if row.id == itf_row.id)
    assert (stored.concept, stored.out_pen) == (book.ITF_CONFIRMED, Decimal("0.15"))
    cells = await _cells(env, 8)
    assert (cells[2], cells[4]) == (book.ITF_CONFIRMED, Decimal("0.15"))
    asked, linked, _ = await _line(db_pool, 2)
    assert (asked, linked) == ("fix", itf_row.id)


async def test_keep_on_an_itf_row_leaves_the_amount_and_writes_itf(db_pool: Pool, tmp_path: Path) -> None:
    """R-G44: "Está bien" on an ITF difference keeps the amount and confirms the ITF concept."""
    sheet, folders = _Sheet(), FakeFolders("root")
    env, task = _env(sheet, folders, tmp_path), _task(db_pool, tmp_path, folders, sheet)
    await _itf_question(db_pool, env, task)
    chat = _chat(db_pool, tmp_path, sheet=sheet, folders=folders)
    itf_row = next(row for row in await _rows(db_pool) if row.kind == "itf")

    replies = await chat.press(reconcile.difference_ids("BA-PEN", 2026, 11, 2)[0])

    assert [(r.rule_id, r.text) for r in replies] == [
        ("GA-570", "Gastos\nListo: el libro queda con S/ 0.10.")
    ]
    stored = next(row for row in await _rows(db_pool) if row.id == itf_row.id)
    assert (stored.concept, stored.out_pen) == (book.ITF_CONFIRMED, Decimal("0.10"))
    cells = await _cells(env, 8)
    assert (cells[2], cells[4]) == (book.ITF_CONFIRMED, Decimal("0.10"))
    answered, linked, _ = await _line(db_pool, 2)
    assert (answered, linked) == ("keep", itf_row.id)


async def test_fix_on_an_expense_row_changes_its_amount(db_pool: Pool, tmp_path: Path) -> None:
    """R-G44: "Corregir" on another difference writes the bank's amount to the row."""
    sheet, folders = _Sheet(), FakeFolders("root")
    env, task = _env(sheet, folders, tmp_path), _task(db_pool, tmp_path, folders, sheet)
    await _expense_question(db_pool, env, task)
    chat = _chat(db_pool, tmp_path, sheet=sheet, folders=folders)
    (row,) = await _rows(db_pool)
    before = await _cells(env, 7)

    replies = await chat.press(reconcile.difference_ids("BA-PEN", 2026, 11, 1)[1])

    assert [(r.rule_id, r.text) for r in replies] == [
        ("GA-569", "Gastos\nCorregido: el libro tiene S/ 125.00.")
    ]
    cells = await _cells(env, 7)
    assert cells[:4] == before[:4]
    assert cells[5:] == before[5:]
    assert cells[4] == Decimal("125.00")
    stored = (await _rows(db_pool))[0]
    assert (stored.id, stored.concept, stored.out_pen) == (row.id, "Taxi centro", Decimal("125.00"))
    answered, linked, _ = await _line(db_pool, 1)
    assert (answered, linked) == ("fix", row.id)


async def test_keep_when_the_book_already_holds_the_banks_amount_answers_fix(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G44: "Está bien" after an earlier fix wrote the amount answers fix and replies GA-569."""
    sheet, folders = _Sheet(), FakeFolders("root")
    env, task = _env(sheet, folders, tmp_path), _task(db_pool, tmp_path, folders, sheet)
    await _expense_question(db_pool, env, task)
    chat = _chat(db_pool, tmp_path, sheet=sheet, folders=folders)
    (row,) = await _rows(db_pool)
    async with db_pool.connection() as conn:
        await conn.execute(
            "UPDATE expenses_book_rows SET out_pen = %s WHERE id = %s",
            (Decimal("125.00"), row.id),
        )
        await conn.commit()
    cells = list(await _cells(env, 7))
    cells[4] = Decimal("125.00")
    _seed(env, 7, *cells)
    writes = len(sheet.writes)

    replies = await chat.press(reconcile.difference_ids("BA-PEN", 2026, 11, 1)[0])

    assert [(r.rule_id, r.text) for r in replies] == [
        ("GA-569", "Gastos\nCorregido: el libro tiene S/ 125.00.")
    ]
    assert len(sheet.writes) == writes
    stored = (await _rows(db_pool))[0]
    assert stored.out_pen == Decimal("125.00")
    assert await _line(db_pool, 1) == ("fix", row.id, row.id)
    assert [(a, d["answer"]) for a, _, d in await _audits(db_pool, "difference_answered")] == [(OWNER, "fix")]


async def test_keep_on_an_expense_row_writes_nothing(db_pool: Pool, tmp_path: Path) -> None:
    """R-G44: "Está bien" keeps the book's amount and leaves the sheet and the row as they were."""
    sheet, folders = _Sheet(), FakeFolders("root")
    env, task = _env(sheet, folders, tmp_path), _task(db_pool, tmp_path, folders, sheet)
    await _expense_question(db_pool, env, task)
    chat = _chat(db_pool, tmp_path, sheet=sheet, folders=folders)
    (row,) = await _rows(db_pool)
    writes = len(sheet.writes)

    replies = await chat.press(reconcile.difference_ids("BA-PEN", 2026, 11, 1)[0])

    assert [(r.rule_id, r.text) for r in replies] == [
        ("GA-570", "Gastos\nListo: el libro queda con S/ 120.00.")
    ]
    assert len(sheet.writes) == writes
    stored = (await _rows(db_pool))[0]
    assert (stored.out_pen, stored.idem_key, stored.occurrence) == (
        Decimal("120.00"),
        row.idem_key,
        row.occurrence,
    )
    answered, linked, _ = await _line(db_pool, 1)
    assert (answered, linked) == ("keep", row.id)


async def test_a_second_press_replies_ga_571_and_writes_nothing(db_pool: Pool, tmp_path: Path) -> None:
    """R-G44: once answered, the same button replies GA-571 and changes nothing."""
    sheet, folders = _Sheet(), FakeFolders("root")
    env, task = _env(sheet, folders, tmp_path), _task(db_pool, tmp_path, folders, sheet)
    await _expense_question(db_pool, env, task)
    chat = _chat(db_pool, tmp_path, sheet=sheet, folders=folders)
    fix = reconcile.difference_ids("BA-PEN", 2026, 11, 1)[1]
    assert [r.rule_id for r in await chat.press(fix)] == ["GA-569"]
    writes = len(sheet.writes)

    replies = await chat.press(fix)

    assert [(r.rule_id, r.text) for r in replies] == [("GA-571", "Gastos\nEsa pregunta ya no está abierta.")]
    assert len(sheet.writes) == writes
    assert (await _line(db_pool, 1))[:2] == ("fix", (await _rows(db_pool))[0].id)
    assert len(await _audits(db_pool, "difference_answered")) == 1


async def test_a_refused_sheet_leaves_the_question_open_and_a_later_press_succeeds(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G44: a refused write replies GA-572, keeps the question open, and a retry answers it."""
    sheet, folders = _Sheet(), FakeFolders("root")
    env, task = _env(sheet, folders, tmp_path), _task(db_pool, tmp_path, folders, sheet)
    await _expense_question(db_pool, env, task)
    chat = _chat(db_pool, tmp_path, sheet=sheet, folders=folders)
    fix = reconcile.difference_ids("BA-PEN", 2026, 11, 1)[1]
    sheet.refuse_writes = 1

    refused = await chat.press(fix)

    assert [(r.rule_id, r.text) for r in refused] == [
        ("GA-572", "Gastos\nNo pude cambiar la fila. Toca el botón en un momento, o corrígela en la hoja.")
    ]
    assert await _line(db_pool, 1) == (None, None, (await _rows(db_pool))[0].id)
    assert (await _cells(env, 7))[4] == Decimal("120.00")
    assert await _audits(db_pool, "difference_answered") == []

    replies = await chat.press(fix)

    assert [r.rule_id for r in replies] == ["GA-569"]
    assert (await _cells(env, 7))[4] == Decimal("125.00")
    assert (await _line(db_pool, 1))[0] == "fix"


async def test_a_row_deleted_from_the_sheet_closes_the_question_with_ga_576(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G44: a row no longer on the sheet closes the question as gone and replies GA-576."""
    sheet, folders = _Sheet(), FakeFolders("root")
    env, task = _env(sheet, folders, tmp_path), _task(db_pool, tmp_path, folders, sheet)
    await _expense_question(db_pool, env, task)
    chat = _chat(db_pool, tmp_path, sheet=sheet, folders=folders)
    (row,) = await _rows(db_pool)
    del sheet.grid[(env.settings.book.spreadsheet_id, env.settings.book.tab)][7]
    writes = len(sheet.writes)

    replies = await chat.press(reconcile.difference_ids("BA-PEN", 2026, 11, 1)[1])

    assert [(r.rule_id, r.text) for r in replies] == [
        ("GA-576", "Gastos\nEsa fila ya no está en el libro: no cambié nada.")
    ]
    assert len(sheet.writes) == writes
    assert await _line(db_pool, 1) == ("gone", None, row.id)
    assert [(a, d["answer"]) for a, _, d in await _audits(db_pool, "difference_answered")] == [
        (OWNER, "gone")
    ]


async def test_an_amount_moved_to_another_currency_closes_the_question(db_pool: Pool, tmp_path: Path) -> None:
    """R-G44: a row that no longer holds an amount in the account's currency closes as gone."""
    sheet, folders = _Sheet(), FakeFolders("root")
    env, task = _env(sheet, folders, tmp_path), _task(db_pool, tmp_path, folders, sheet)
    await _expense_question(db_pool, env, task)
    chat = _chat(db_pool, tmp_path, sheet=sheet, folders=folders)
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE expenses_book_rows SET out_usd = out_pen, out_pen = NULL")
    writes = len(sheet.writes)

    replies = await chat.press(reconcile.difference_ids("BA-PEN", 2026, 11, 1)[1])

    assert [r.rule_id for r in replies] == ["GA-576"]
    assert len(sheet.writes) == writes


async def test_a_removed_account_replies_ga_571(db_pool: Pool, tmp_path: Path) -> None:
    """R-G44: a question of an account no longer in the settings replies GA-571 and changes nothing."""
    sheet, folders = _Sheet(), FakeFolders("root")
    env, task = _env(sheet, folders, tmp_path), _task(db_pool, tmp_path, folders, sheet)
    await _expense_question(db_pool, env, task)
    chat = _chat(db_pool, tmp_path, sheet=sheet, folders=folders, accounts=())
    (row,) = await _rows(db_pool)
    writes = len(sheet.writes)

    replies = await chat.press(reconcile.difference_ids("BA-PEN", 2026, 11, 1)[1])

    assert [r.rule_id for r in replies] == ["GA-571"]
    assert len(sheet.writes) == writes
    assert (await _rows(db_pool))[0].out_pen == Decimal("120.00")
    assert await _line(db_pool, 1) == (None, None, row.id)


async def test_the_audit_of_an_answer_names_the_person(db_pool: Pool, tmp_path: Path) -> None:
    """R-G44: the audit of ``difference_answered`` names the person who pressed the button."""
    sheet, folders = _Sheet(), FakeFolders("root")
    env, task = _env(sheet, folders, tmp_path), _task(db_pool, tmp_path, folders, sheet)
    await _expense_question(db_pool, env, task)
    chat = _chat(db_pool, tmp_path, sheet=sheet, folders=folders, sender=DB_CHATTER)
    person = await chat.ready()
    async with db_pool.connection() as conn:
        await store.grant(conn, person, "admin", OWNER, await store.db_now(conn))
        await conn.commit()
    row = (await _rows(db_pool))[0]

    replies = await chat.press(reconcile.difference_ids("BA-PEN", 2026, 11, 1)[1])

    assert [r.rule_id for r in replies] == ["GA-569"]
    assert await _audits(db_pool, "difference_answered") == [
        (
            person,
            f"book:{row.id}",
            {"code": "BA-PEN", "year": 2026, "month": 11, "nn": 1, "book_row": row.id, "answer": "fix"},
        )
    ]
    assert [actor for actor, _, _ in await _audits(db_pool, "amount_corrected")] == [person]


@pytest.mark.parametrize("grant", ["gastos", "admin"])
async def test_a_sender_lacking_an_area_changes_nothing(db_pool: Pool, tmp_path: Path, grant: str) -> None:
    """R-G44: a sender without admin, or with admin but not gastos, is refused and changes nothing."""
    sheet, folders = _Sheet(), FakeFolders("root")
    env, task = _env(sheet, folders, tmp_path), _task(db_pool, tmp_path, folders, sheet)
    await _expense_question(db_pool, env, task)
    chat = _chat(db_pool, tmp_path, sheet=sheet, folders=folders, sender=SENDER)
    await chat.ready()
    async with db_pool.connection() as conn:
        await store.grant(conn, SENDER, grant, OWNER, await store.db_now(conn))
        await conn.commit()
    (row,) = await _rows(db_pool)
    writes = len(sheet.writes)

    replies = await chat.press(reconcile.difference_ids("BA-PEN", 2026, 11, 1)[1])

    assert [r.rule_id for r in replies] == ["K-002"]
    assert len(sheet.writes) == writes
    assert (await _rows(db_pool))[0].out_pen == Decimal("120.00")
    assert await _line(db_pool, 1) == (None, None, row.id)
    assert await _audits(db_pool, "difference_answered") == []


async def test_later_on_a_difference_replies_ga_601_and_leaves_it_pending(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-K46: "Después" on a difference replies GA-601 and leaves the difference in the pending list."""
    sheet, folders = _Sheet(), FakeFolders("root")
    env, task = _env(sheet, folders, tmp_path), _task(db_pool, tmp_path, folders, sheet)
    await _expense_question(db_pool, env, task)
    chat = _chat(db_pool, tmp_path, sheet=sheet, folders=folders)
    row = (await _rows(db_pool))[0]
    writes = len(sheet.writes)

    replies = await chat.press("gas_later")

    assert [(r.rule_id, r.text) for r in replies] == [
        ("GA-601", "Gastos\nQueda para después. Los botones de arriba siguen sirviendo.")
    ]
    assert len(sheet.writes) == writes
    assert (await _rows(db_pool))[0].out_pen == Decimal("120.00")
    assert await _line(db_pool, 1) == (None, None, row.id)
