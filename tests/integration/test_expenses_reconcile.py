"""R-G43: matching a statement's lines to the book and its summary message."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Sequence
from dataclasses import replace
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
from integration.task_context import CFG, task_context
from invoicebot.channels.base import OutboundMessage
from invoicebot.kernel import store as kernel_store
from invoicebot.kernel.access import Roles
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.registry import TaskContext, TaskDegraded
from invoicebot.kernel.storage import Cell, StorageRefused
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules.bank import store as bank_store
from invoicebot.modules.bank.lines import Line, Read
from invoicebot.modules.expenses import book, book_owner, module, reconcile, sync
from invoicebot.modules.expenses.records import BookRow, ExpensesEnv
from invoicebot.modules.expenses.settings import Account, ExpenseSettings

pytestmark = pytest.mark.asyncio(loop_scope="session")

NOW = datetime(2026, 11, 14, 15, 0, tzinfo=UTC)
OWNER = CFG.owner.profile
BANK_PEN = {"code": "BA-PEN", "name": "Banco A", "currency": "PEN", "sheet_code": "BA"}
BANK_USD = {"code": "BA-USD", "name": "Banco A USD", "currency": "USD", "sheet_code": "BA"}


class _Sheet(FakeSheet):
    """A sheet that can drop its next writes, refuse them, or refuse a read of a missing tab."""

    def __init__(self) -> None:
        super().__init__()
        self.drop_writes = 0
        self.refuse_writes = 0
        self.refuse_tabs = False

    async def tabs(self, spreadsheet_id: str) -> list[str]:
        if self.refuse_tabs:
            raise StorageRefused("refused")
        return await super().tabs(spreadsheet_id)

    async def read(
        self,
        spreadsheet_id: str,
        tab: str,
        first_row: int,
        last_row: int | None,
        first_col: str,
        last_col: str,
    ) -> list[list[Cell]]:
        if (spreadsheet_id, tab) not in self.grid:
            raise StorageRefused("missing tab")
        return await super().read(spreadsheet_id, tab, first_row, last_row, first_col, last_col)

    async def write(
        self,
        spreadsheet_id: str,
        tab: str,
        row: int,
        first_col: str,
        values: Sequence[Cell],
    ) -> None:
        if self.drop_writes:
            self.drop_writes -= 1
            return
        if self.refuse_writes:
            self.refuse_writes -= 1
            raise StorageRefused("refused")
        await super().write(spreadsheet_id, tab, row, first_col, values)


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def _no_expenses(db_pool: Any) -> AsyncIterator[None]:
    async with db_pool.connection() as conn:
        await clear_expenses(conn)
        await conn.execute(
            "INSERT INTO k_people (profile_id, display_name, source, active, created_at) "
            "VALUES (%s, %s, 'config', true, %s) "
            "ON CONFLICT (profile_id) DO UPDATE SET active = true",
            (OWNER, "Dueño", NOW),
        )
        await conn.commit()
    yield
    async with db_pool.connection() as conn:
        await clear_expenses(conn)


def _settings(**changes: Any) -> ExpenseSettings:
    return ExpenseSettings.model_validate(
        {**SETTINGS, "accounts": [BANK_PEN], "itf_start": "01/11/2026", **changes}
    )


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
    expenses = module.build(erp, Roles(OWNER, frozenset()), deps)
    return task_context(db_pool, expenses, NOW)


def _seed(env: ExpensesEnv, row: int, *values: Cell) -> None:
    env.sheets.seed(env.settings.book.spreadsheet_id, env.settings.book.tab, row, values)


async def _cells(env: ExpensesEnv, row: int) -> list[Cell]:
    found = await env.sheets.read(env.settings.book.spreadsheet_id, env.settings.book.tab, row, row, "A", "G")
    return found[0] if found else []


async def _rows(db_pool: Any) -> list[BookRow]:
    async with db_pool.connection() as conn, conn.cursor(row_factory=class_row(BookRow)) as cur:
        await cur.execute("SELECT * FROM expenses_book_rows ORDER BY id")
        return await cur.fetchall()


def _account() -> Account:
    return Account.model_validate(BANK_PEN)


def _statement_lines() -> tuple[Line, ...]:
    return (
        Line(datetime(2026, 11, 14, tzinfo=UTC).date(), "PAGO PROVEEDOR EJEMPLO", "out", Decimal("2500.00")),
        Line(datetime(2026, 11, 14, tzinfo=UTC).date(), "IMPUESTO ITF", "out", Decimal("0.10")),
        Line(datetime(2026, 11, 15, tzinfo=UTC).date(), "COMISION MANTENIMIENTO", "out", Decimal("12.50")),
        Line(datetime(2026, 11, 16, tzinfo=UTC).date(), "TRANSFERENCIA EJEMPLO", "out", Decimal("100.00")),
    )


async def _file_statement(db_pool: Any, code: str, year: int, month: int, lines: Sequence[Line]) -> None:
    total_in = sum((line.amount for line in lines if line.direction == "in"), Decimal("0.00"))
    total_out = sum((line.amount for line in lines if line.direction == "out"), Decimal("0.00"))
    read = Read(lines=tuple(lines), total_in=total_in, total_out=total_out, closing=-total_out)
    async with db_pool.connection() as conn:
        await bank_store.record_statement(
            conn,
            account_code=code,
            year=year,
            month=month,
            file_id="f1",
            file_name="2026-11.pdf",
            total_in=total_in,
            total_out=total_out,
            closing_balance=-total_out,
            filed_by="yo",
        )
        assert await bank_store.save_lines(conn, code, year, month, read)
        await conn.commit()


async def _max_outbox(db_pool: Any) -> int:
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT coalesce(max(id), 0) FROM outbox")
        found = await cur.fetchone()
        assert found is not None
        return int(found[0])


async def _sent(db_pool: Any, after_id: int) -> list[OutboundMessage]:
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT payload_json FROM outbox WHERE id > %s ORDER BY id", (after_id,))
        return [OutboundMessage.model_validate(found[0]) for found in await cur.fetchall()]


async def _prepared(env: ExpensesEnv, task: TaskContext) -> None:
    """An owner payment row in the book and its calculated ITF row, on the sheet."""
    _seed(env, 7, "BA", "14/11/2026", "Pago", None, Decimal("2500.00"))
    await sync.run(env, task, itf_on=True)


async def test_a_matched_statement_confirms_itf_adds_fees_and_sends_one_summary(
    db_pool: Any, env: ExpensesEnv, task: TaskContext
) -> None:
    """R-G43: one summary with matched, ITF, fees and left; the ITF and fee rows reach the sheet."""
    await _prepared(env, task)
    await _file_statement(db_pool, "BA-PEN", 2026, 11, _statement_lines())
    before = await _max_outbox(db_pool)

    await sync.run(env, task, itf_on=True)

    [sent] = [message for message in await _sent(db_pool, before) if not message.buttons]
    assert sent.text == (
        "Gastos · Banco A · PEN · noviembre 2026. Movimientos: 4. Coinciden: 2.\n"
        "ITF confirmado: 1 día.\n"
        "Comisiones agregadas: 1 (S/ 12.50).\n"
        "Por preguntar: 1."
    )
    rows = await _rows(db_pool)
    itf_row = next(row for row in rows if row.kind == "itf")
    fee_row = next(row for row in rows if row.kind == "fee")
    assert (itf_row.concept, itf_row.out_pen) == (book.ITF_CONFIRMED, Decimal("0.10"))
    assert (fee_row.concept, fee_row.out_pen, fee_row.state) == (
        "Comisión bancaria",
        Decimal("12.50"),
        "present",
    )
    assert (await _cells(env, 8))[2] == book.ITF_CONFIRMED
    assert await _cells(env, 9) == [
        "BA",
        "15/11/2026",
        "Comisión bancaria",
        None,
        Decimal("12.50"),
        None,
        None,
    ]
    async with db_pool.connection() as conn:
        assert await bank_store.unmatched_statements(conn) == []
        assert await bank_store.matched_months(conn) == {("BA-PEN", 2026, 11)}


async def test_a_confirmed_itf_row_of_an_unmatched_month_is_left_and_counted(
    db_pool: Any, env: ExpensesEnv, task: TaskContext
) -> None:
    """R-G43: a row already reading ITF is left by the pass and counted as confirmed in the summary."""
    day = datetime(2026, 11, 14, tzinfo=UTC).date()
    _seed(env, 7, "BA", "14/11/2026", "Pago", None, Decimal("2500.00"))
    _seed(env, 9, "BA", "14/11/2026", "Pago 2", None, Decimal("1000.00"))
    async with db_pool.connection() as conn:
        await book.record_itf(conn, _account(), day, Decimal("0.10"), NOW, concept=book.ITF_CONFIRMED)
        await conn.commit()
    await _file_statement(db_pool, "BA-PEN", 2026, 11, (Line(day, "IMPUESTO ITF", "out", Decimal("0.10")),))
    before = await _max_outbox(db_pool)

    await sync.run(env, task, itf_on=True)

    itf_row = next(row for row in await _rows(db_pool) if row.kind == "itf")
    assert (itf_row.concept, itf_row.out_pen) == (book.ITF_CONFIRMED, Decimal("0.10"))
    [sent] = await _sent(db_pool, before)
    assert sent.text == (
        "Gastos · Banco A · PEN · noviembre 2026. Movimientos: 1. Coinciden: 1.\n"
        "ITF confirmado: 1 día.\n"
        "En el libro y no en el estado:\n"
        "· 14/11/2026 · salida S/ 2,500.00 · Pago\n"
        "· 14/11/2026 · salida S/ 1,000.00 · Pago 2"
    )


async def test_an_unmatched_itf_line_with_no_row_is_not_in_por_preguntar(
    db_pool: Any, env: ExpensesEnv, task: TaskContext
) -> None:
    """R-G41: an unmatched ITF line with no ITF row is left out of "Por preguntar"."""
    day = datetime(2026, 11, 14, tzinfo=UTC).date()
    await _file_statement(db_pool, "BA-PEN", 2026, 11, (Line(day, "IMPUESTO ITF", "out", Decimal("0.10")),))
    before = await _max_outbox(db_pool)

    await sync.run(env, task, itf_on=True)

    [sent] = await _sent(db_pool, before)
    assert sent.text == "Gastos · Banco A · PEN · noviembre 2026. Movimientos: 1. Coinciden: 0.\n"


async def test_a_refusal_on_an_older_statement_still_matches_the_newer_and_raises(
    db_pool: Any, env: ExpensesEnv, task: TaskContext
) -> None:
    """R-G43: a refused older statement does not stop the newer one; reconcile.run re-raises it."""
    await _prepared(env, task)
    await _file_statement(
        db_pool,
        "BA-PEN",
        2026,
        11,
        (Line(datetime(2026, 11, 14, tzinfo=UTC).date(), "IMPUESTO ITF", "out", Decimal("0.10")),),
    )
    await _file_statement(
        db_pool,
        "BA-PEN",
        2026,
        12,
        (Line(datetime(2026, 12, 1, tzinfo=UTC).date(), "COMISION MANTENIMIENTO", "out", Decimal("12.50")),),
    )

    def _refuse_once() -> None:
        env.sheets.after_write = None
        raise StorageRefused("sheet refused")

    env.sheets.after_write = _refuse_once
    with pytest.raises(StorageRefused):
        await reconcile.run(env, task)

    async with db_pool.connection() as conn:
        assert await bank_store.matched_months(conn) == {("BA-PEN", 2026, 12)}
        assert await bank_store.unmatched_statements(conn) == [("BA-PEN", 2026, 11)]
    itf_row = next(row for row in await _rows(db_pool) if row.kind == "itf")
    assert itf_row.concept == book.ITF_CONCEPT


async def test_a_refused_statement_still_appends_the_other_statements_fee_row(
    db_pool: Any, env: ExpensesEnv, task: TaskContext
) -> None:
    """R-G43: a refused statement does not keep the other statement's fee row off the sheet."""
    await _prepared(env, task)
    await _file_statement(
        db_pool,
        "BA-PEN",
        2026,
        11,
        (Line(datetime(2026, 11, 14, tzinfo=UTC).date(), "IMPUESTO ITF", "out", Decimal("0.10")),),
    )
    await _file_statement(
        db_pool,
        "BA-PEN",
        2026,
        12,
        (Line(datetime(2026, 12, 1, tzinfo=UTC).date(), "COMISION MANTENIMIENTO", "out", Decimal("12.50")),),
    )

    def _refuse_once() -> None:
        env.sheets.after_write = None
        raise StorageRefused("sheet refused")

    env.sheets.after_write = _refuse_once
    with pytest.raises(TaskDegraded):
        await sync.run(env, task, itf_on=True)

    assert await _cells(env, 9) == [
        "BA",
        "01/12/2026",
        "Comisión bancaria",
        None,
        Decimal("12.50"),
        None,
        None,
    ]
    async with db_pool.connection() as conn:
        assert await bank_store.matched_months(conn) == {("BA-PEN", 2026, 12)}
        assert await bank_store.unmatched_statements(conn) == [("BA-PEN", 2026, 11)]


async def test_a_second_run_sends_nothing_and_adds_nothing(
    db_pool: Any, env: ExpensesEnv, task: TaskContext
) -> None:
    """R-G43: once matched, the statement is not read again; nothing is sent or added."""
    await _prepared(env, task)
    await _file_statement(db_pool, "BA-PEN", 2026, 11, _statement_lines())
    await sync.run(env, task, itf_on=True)
    before = await _max_outbox(db_pool)
    rows_before = len(await _rows(db_pool))
    writes_before = len(env.sheets.writes)

    await sync.run(env, task, itf_on=True)

    assert await _sent(db_pool, before) == []
    assert len(await _rows(db_pool)) == rows_before
    assert len(env.sheets.writes) == writes_before


async def test_a_statement_of_an_unknown_account_is_left_unmatched(
    db_pool: Any, env: ExpensesEnv, task: TaskContext
) -> None:
    """R-G43: a statement of an account expenses does not have is left as it is."""
    await _file_statement(
        db_pool,
        "ZX-OTHER",
        2026,
        11,
        (Line(datetime(2026, 11, 15, tzinfo=UTC).date(), "COMISION EJEMPLO", "out", Decimal("5.00")),),
    )
    before = await _max_outbox(db_pool)

    await sync.run(env, task, itf_on=True)

    assert await _sent(db_pool, before) == []
    assert await _rows(db_pool) == []
    async with db_pool.connection() as conn:
        assert await bank_store.unmatched_statements(conn) == [("ZX-OTHER", 2026, 11)]


async def test_with_itf_off_nothing_is_matched(db_pool: Any, env: ExpensesEnv, task: TaskContext) -> None:
    """R-G43: without itf_on the matching pass does not run."""
    _seed(env, 7, "BA", "14/11/2026", "Pago", None, Decimal("2500.00"))
    await sync.run(env, task)
    await _file_statement(
        db_pool,
        "BA-PEN",
        2026,
        11,
        (
            Line(
                datetime(2026, 11, 14, tzinfo=UTC).date(), "PAGO PROVEEDOR EJEMPLO", "out", Decimal("2500.00")
            ),
            Line(datetime(2026, 11, 15, tzinfo=UTC).date(), "COMISION EJEMPLO", "out", Decimal("5.00")),
        ),
    )
    before = await _max_outbox(db_pool)

    await sync.run(env, task, itf_on=False)

    assert await _sent(db_pool, before) == []
    assert [row.kind for row in await _rows(db_pool)] == ["expense"]
    async with db_pool.connection() as conn:
        assert await bank_store.unmatched_statements(conn) == [("BA-PEN", 2026, 11)]


async def test_difference_ids_round_trip_through_parse_difference() -> None:
    """R-G44: the button ids carry the account, month and line both ways and refuse malformed args."""
    keep, fix = reconcile.difference_ids("BA-PEN", 2026, 11, 7)
    assert (keep, fix) == ("gas_dfk_BA-PEN:2026-11:7", "gas_dfx_BA-PEN:2026-11:7")
    assert reconcile.parse_difference("BA-PEN:2026-11:7") == ("BA-PEN", 2026, 11, 7)
    assert reconcile.parse_difference("ba-pen:2026-11:7") is None
    assert reconcile.parse_difference("BA-PEN:2026-11") is None


async def test_an_itf_difference_sends_one_question_with_both_buttons(
    db_pool: Any, env: ExpensesEnv, task: TaskContext
) -> None:
    """R-G44: a differing ITF line is asked once with keep and fix buttons and its row stored."""
    await _prepared(env, task)
    day = datetime(2026, 11, 14, tzinfo=UTC).date()
    await _file_statement(
        db_pool,
        "BA-PEN",
        2026,
        11,
        (
            Line(day, "PAGO PROVEEDOR EJEMPLO", "out", Decimal("2500.00")),
            Line(day, "IMPUESTO ITF", "out", Decimal("0.15")),
        ),
    )
    before = await _max_outbox(db_pool)

    await sync.run(env, task, itf_on=True)

    sent = await _sent(db_pool, before)
    [summary] = [message for message in sent if not message.buttons]
    [question] = [message for message in sent if message.buttons]
    assert summary.text == (
        "Gastos · Banco A · PEN · noviembre 2026. Movimientos: 2. Coinciden: 1.\nPor preguntar: 1."
    )
    assert question.profile_id == OWNER
    assert question.text == (
        "Gastos · Banco A · PEN · 14/11/2026\nITF: el libro dice S/ 0.10, el banco S/ 0.15."
    )
    assert [(button.id, button.title) for button in question.buttons] == [
        ("gas_dfk_BA-PEN:2026-11:2", "Está bien"),
        ("gas_dfx_BA-PEN:2026-11:2", "Corregir"),
        ("gas_later", "Después"),
    ]
    itf_row = next(row for row in await _rows(db_pool) if row.kind == "itf")
    assert (itf_row.concept, itf_row.out_pen) == (book.ITF_CONCEPT, Decimal("0.10"))
    async with db_pool.connection() as conn:
        cur = await conn.execute(
            "SELECT asked_row_id, book_row_id FROM bank_lines "
            "WHERE account_code = 'BA-PEN' AND year = 2026 AND month = 11 AND nn = 2"
        )
        found = await cur.fetchone()
    assert found == (itf_row.id, None)


async def test_one_line_and_one_row_of_a_day_with_different_amounts_get_a_question(
    db_pool: Any, env: ExpensesEnv, task: TaskContext
) -> None:
    """R-G44: a lone line and row of the same day and direction with different amounts are asked."""
    _seed(env, 7, "BA", "14/11/2026", "Taxi centro", None, Decimal("120.00"))
    await sync.run(env, task, itf_on=True)
    day = datetime(2026, 11, 14, tzinfo=UTC).date()
    await _file_statement(db_pool, "BA-PEN", 2026, 11, (Line(day, "TAXI EJEMPLO", "out", Decimal("125.00")),))
    before = await _max_outbox(db_pool)

    await sync.run(env, task, itf_on=True)

    sent = await _sent(db_pool, before)
    [question] = [message for message in sent if message.buttons]
    assert question.text == (
        "Gastos · Banco A · PEN · 14/11/2026\nLibro: Taxi centro, S/ 120.00. Banco: TAXI EJEMPLO, S/ 125.00."
    )
    assert [button.id for button in question.buttons] == [
        "gas_dfk_BA-PEN:2026-11:1",
        "gas_dfx_BA-PEN:2026-11:1",
        "gas_later",
    ]
    [row] = await _rows(db_pool)
    assert (row.concept, row.out_pen) == ("Taxi centro", Decimal("120.00"))
    async with db_pool.connection() as conn:
        cur = await conn.execute(
            "SELECT asked_row_id, book_row_id FROM bank_lines "
            "WHERE account_code = 'BA-PEN' AND year = 2026 AND month = 11 AND nn = 1"
        )
        found = await cur.fetchone()
    assert found == (row.id, None)


async def test_an_unmatched_row_of_the_month_is_listed(
    db_pool: Any, env: ExpensesEnv, task: TaskContext
) -> None:
    """R-G44: a book row of the statement's month that no line matched or asked is listed and left."""
    _seed(env, 7, "BA", "14/11/2026", "Pago uno", None, Decimal("120.00"))
    _seed(env, 8, "BA", "20/11/2026", "Taxi", None, Decimal("80.00"))
    await sync.run(env, task, itf_on=True)
    day = datetime(2026, 11, 14, tzinfo=UTC).date()
    await _file_statement(db_pool, "BA-PEN", 2026, 11, (Line(day, "PAGO EJEMPLO", "out", Decimal("120.00")),))
    before = await _max_outbox(db_pool)

    await sync.run(env, task, itf_on=True)

    [summary] = await _sent(db_pool, before)
    assert summary.text == (
        "Gastos · Banco A · PEN · noviembre 2026. Movimientos: 1. Coinciden: 1.\n"
        "En el libro y no en el estado:\n"
        "· 20/11/2026 · salida S/ 80.00 · Taxi"
    )


async def test_a_row_of_the_previous_month_inside_the_window_is_not_listed(
    db_pool: Any, env: ExpensesEnv, task: TaskContext
) -> None:
    """R-G44: a row of the previous month within 3 days of the statement is neither matched nor listed."""
    _seed(env, 7, "BA", "31/10/2026", "Octubre", None, Decimal("50.00"))
    await sync.run(env, task, itf_on=True)
    day = datetime(2026, 11, 14, tzinfo=UTC).date()
    await _file_statement(db_pool, "BA-PEN", 2026, 11, (Line(day, "OTRO EJEMPLO", "out", Decimal("50.00")),))
    before = await _max_outbox(db_pool)

    await sync.run(env, task, itf_on=True)

    sent = await _sent(db_pool, before)
    [summary] = [message for message in sent if not message.buttons]
    assert "Octubre" not in summary.text
    assert "En el libro y no en el estado:" not in summary.text


async def test_twelve_unmatched_rows_list_ten_and_say_how_many_more(
    db_pool: Any, env: ExpensesEnv, task: TaskContext
) -> None:
    """R-G44: the summary lists at most ten unmatched rows and closes with how many remain."""
    for index in range(12):
        _seed(
            env,
            7 + index,
            "BA",
            f"{index + 1:02d}/11/2026",
            f"Fila {index + 1}",
            None,
            Decimal(f"{10 * (index + 1)}.00"),
        )
    await sync.run(env, task, itf_on=True)
    day = datetime(2026, 11, 20, tzinfo=UTC).date()
    await _file_statement(db_pool, "BA-PEN", 2026, 11, (Line(day, "OTRO EJEMPLO", "out", Decimal("50.00")),))
    before = await _max_outbox(db_pool)

    await sync.run(env, task, itf_on=True)

    [summary] = [message for message in await _sent(db_pool, before) if not message.buttons]
    lines = summary.text.splitlines()
    listed = [line for line in lines if line.startswith("· ")]
    assert len(listed) == 10
    assert listed[0] == "· 01/11/2026 · salida S/ 10.00 · Fila 1"
    assert listed[-1] == "· 10/11/2026 · salida S/ 100.00 · Fila 10"
    assert lines[-1] == "… y 2 más."
    assert "Fila 11" not in summary.text
    assert "Fila 12" not in summary.text


async def test_a_second_run_of_a_statement_with_a_difference_sends_nothing(
    db_pool: Any, env: ExpensesEnv, task: TaskContext
) -> None:
    """R-G44: a matched statement with its question asked is not read again."""
    await _prepared(env, task)
    day = datetime(2026, 11, 14, tzinfo=UTC).date()
    await _file_statement(
        db_pool,
        "BA-PEN",
        2026,
        11,
        (
            Line(day, "PAGO PROVEEDOR EJEMPLO", "out", Decimal("2500.00")),
            Line(day, "IMPUESTO ITF", "out", Decimal("0.15")),
        ),
    )
    await sync.run(env, task, itf_on=True)
    before = await _max_outbox(db_pool)
    rows_before = await _rows(db_pool)
    writes_before = len(env.sheets.writes)

    await sync.run(env, task, itf_on=True)

    assert await _sent(db_pool, before) == []
    assert await _rows(db_pool) == rows_before
    assert len(env.sheets.writes) == writes_before


async def test_a_fee_row_is_not_asked_about(db_pool: Any, env: ExpensesEnv, task: TaskContext) -> None:
    """R-G44: a fee row is never paired with a line, so no difference question is sent for it."""
    day = datetime(2026, 11, 14, tzinfo=UTC).date()
    async with db_pool.connection() as conn:
        await book.record_fee(conn, _account(), "BA-PEN:2026-11:1", day, Decimal("10.00"), NOW)
        await conn.commit()
    await sync.run(env, task, itf_on=True)
    await _file_statement(db_pool, "BA-PEN", 2026, 11, (Line(day, "PAGO EJEMPLO", "out", Decimal("12.00")),))
    before = await _max_outbox(db_pool)

    await sync.run(env, task, itf_on=True)

    [summary] = [message for message in await _sent(db_pool, before) if not message.buttons]
    assert summary.buttons == []
    assert "Comisión bancaria" in summary.text
    async with db_pool.connection() as conn:
        cur = await conn.execute(
            "SELECT asked_row_id FROM bank_lines "
            "WHERE account_code = 'BA-PEN' AND year = 2026 AND month = 11 AND nn = 1"
        )
        found = await cur.fetchone()
    assert found == (None,)


async def test_an_admin_without_gastos_gets_the_summary_without_the_listing(
    db_pool: Any, env: ExpensesEnv, task: TaskContext
) -> None:
    """R-G44: the unmatched-rows listing reaches only people holding admin and gastos."""
    async with db_pool.connection() as conn:
        await conn.execute(
            "INSERT INTO k_people (profile_id, display_name, source, active, created_at) "
            "VALUES ('ana', 'Ana', 'config', true, %s) "
            "ON CONFLICT (profile_id) DO UPDATE SET active = true",
            (NOW,),
        )
        await kernel_store.grant(conn, "ana", "admin", OWNER, NOW)
        await conn.commit()
    try:
        _seed(env, 7, "BA", "14/11/2026", "Pago uno", None, Decimal("120.00"))
        _seed(env, 8, "BA", "20/11/2026", "Taxi", None, Decimal("80.00"))
        await sync.run(env, task, itf_on=True)
        day = datetime(2026, 11, 14, tzinfo=UTC).date()
        await _file_statement(
            db_pool, "BA-PEN", 2026, 11, (Line(day, "PAGO EJEMPLO", "out", Decimal("120.00")),)
        )
        before = await _max_outbox(db_pool)

        await sync.run(env, task, itf_on=True)

        sent = await _sent(db_pool, before)
        owner = next(message for message in sent if message.profile_id == OWNER)
        ana = next(message for message in sent if message.profile_id == "ana")
        assert owner.text == (
            "Gastos · Banco A · PEN · noviembre 2026. Movimientos: 1. Coinciden: 1.\n"
            "En el libro y no en el estado:\n"
            "· 20/11/2026 · salida S/ 80.00 · Taxi"
        )
        assert ana.text == "Gastos · Banco A · PEN · noviembre 2026. Movimientos: 1. Coinciden: 1.\n"
        assert ana.buttons == []
    finally:
        async with db_pool.connection() as conn:
            await conn.execute("DELETE FROM k_grants WHERE profile_id = 'ana'")
            await conn.execute("DELETE FROM k_people WHERE profile_id = 'ana'")
            await conn.commit()


async def test_a_question_with_nobody_to_receive_it_is_logged_and_not_sent(
    db_pool: Any,
    env: ExpensesEnv,
    task: TaskContext,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """R-G44: with nobody holding admin and gastos the question is not sent and a warning says so."""

    async def nobody(*_args: Any) -> list[str]:
        return []

    monkeypatch.setattr(reconcile, "question_holders", nobody)
    _seed(env, 7, "BA", "14/11/2026", "Taxi centro", None, Decimal("120.00"))
    await sync.run(env, task, itf_on=True)
    day = datetime(2026, 11, 14, tzinfo=UTC).date()
    await _file_statement(db_pool, "BA-PEN", 2026, 11, (Line(day, "TAXI EJEMPLO", "out", Decimal("125.00")),))
    before = await _max_outbox(db_pool)

    await sync.run(env, task, itf_on=True)

    assert [message for message in await _sent(db_pool, before) if message.buttons] == []
    assert "nobody holding admin and gastos" in caplog.text


async def test_a_person_holding_only_admin_gets_no_question(
    db_pool: Any, env: ExpensesEnv, task: TaskContext
) -> None:
    """R-G44, E-D735: the summary reaches an admin, but a question needs both admin and gastos."""
    async with db_pool.connection() as conn:
        await conn.execute(
            "INSERT INTO k_people (profile_id, display_name, source, active, created_at) "
            "VALUES ('ana', 'Ana', 'config', true, %s) "
            "ON CONFLICT (profile_id) DO UPDATE SET active = true",
            (NOW,),
        )
        await kernel_store.grant(conn, "ana", "admin", OWNER, NOW)
        await conn.commit()
    try:
        _seed(env, 7, "BA", "14/11/2026", "Taxi centro", None, Decimal("120.00"))
        await sync.run(env, task, itf_on=True)
        day = datetime(2026, 11, 14, tzinfo=UTC).date()
        await _file_statement(
            db_pool, "BA-PEN", 2026, 11, (Line(day, "TAXI EJEMPLO", "out", Decimal("125.00")),)
        )
        before = await _max_outbox(db_pool)

        await sync.run(env, task, itf_on=True)

        sent = await _sent(db_pool, before)
        ana = [message for message in sent if message.profile_id == "ana"]
        owner_questions = [message for message in sent if message.profile_id == OWNER and message.buttons]
        assert len(ana) == 1
        assert ana[0].buttons == []
        assert "Banco A" in ana[0].text
        assert len(owner_questions) == 1
    finally:
        async with db_pool.connection() as conn:
            await conn.execute("DELETE FROM k_grants WHERE profile_id = 'ana'")
            await conn.execute("DELETE FROM k_people WHERE profile_id = 'ana'")
            await conn.commit()


async def test_a_confirmation_the_sheet_does_not_take_is_retried_next_run(
    db_pool: Any, env: ExpensesEnv, task: TaskContext
) -> None:
    """R-G43: a confirmation write that does nothing leaves the month matched and is retried once."""
    sheet = _Sheet()
    env = replace(env, sheets=sheet)
    await _prepared(env, task)
    day = datetime(2026, 11, 14, tzinfo=UTC).date()
    await _file_statement(db_pool, "BA-PEN", 2026, 11, (Line(day, "IMPUESTO ITF", "out", Decimal("0.10")),))
    sheet.drop_writes = 1

    await sync.run(env, task, itf_on=True)

    itf_row = next(row for row in await _rows(db_pool) if row.kind == "itf")
    assert itf_row.sheet_row is not None
    assert (itf_row.concept, itf_row.out_pen) == (book.ITF_CONCEPT, Decimal("0.10"))
    assert (await _cells(env, itf_row.sheet_row))[2] == book.ITF_CONCEPT
    async with db_pool.connection() as conn:
        assert await bank_store.matched_months(conn) == {("BA-PEN", 2026, 11)}

    await sync.run(env, task, itf_on=True)

    itf_row = next(row for row in await _rows(db_pool) if row.kind == "itf")
    assert (itf_row.concept, itf_row.out_pen) == (book.ITF_CONFIRMED, Decimal("0.10"))
    assert (await _cells(env, itf_row.sheet_row))[2] == book.ITF_CONFIRMED
    writes_before = len(sheet.writes)

    await sync.run(env, task, itf_on=True)

    itf_row = next(row for row in await _rows(db_pool) if row.kind == "itf")
    assert (itf_row.concept, itf_row.out_pen) == (book.ITF_CONFIRMED, Decimal("0.10"))
    assert len(sheet.writes) == writes_before


async def test_an_itf_row_with_an_open_difference_question_is_not_retried(
    db_pool: Any, env: ExpensesEnv, task: TaskContext
) -> None:
    """R-G43: a row only asked about by an open difference question is never retried."""
    await _prepared(env, task)
    day = datetime(2026, 11, 14, tzinfo=UTC).date()
    await _file_statement(db_pool, "BA-PEN", 2026, 11, (Line(day, "IMPUESTO ITF", "out", Decimal("0.15")),))
    await sync.run(env, task, itf_on=True)
    writes_before = len(env.sheets.writes)

    await sync.run(env, task, itf_on=True)

    itf_row = next(row for row in await _rows(db_pool) if row.kind == "itf")
    assert itf_row.sheet_row is not None
    assert (itf_row.concept, itf_row.out_pen) == (book.ITF_CONCEPT, Decimal("0.10"))
    assert (await _cells(env, itf_row.sheet_row))[2] == book.ITF_CONCEPT
    assert len(env.sheets.writes) == writes_before


async def test_an_itf_row_whose_difference_was_answered_gone_is_not_retried(
    db_pool: Any, env: ExpensesEnv, task: TaskContext
) -> None:
    """R-G43: a row whose difference question was answered gone is never retried."""
    await _prepared(env, task)
    day = datetime(2026, 11, 14, tzinfo=UTC).date()
    await _file_statement(db_pool, "BA-PEN", 2026, 11, (Line(day, "IMPUESTO ITF", "out", Decimal("0.15")),))
    await sync.run(env, task, itf_on=True)
    async with db_pool.connection() as conn:
        assert await bank_store.answer_difference(conn, "BA-PEN", 2026, 11, 1, "gone")
        await conn.commit()
    writes_before = len(env.sheets.writes)

    await sync.run(env, task, itf_on=True)

    itf_row = next(row for row in await _rows(db_pool) if row.kind == "itf")
    assert itf_row.sheet_row is not None
    assert (itf_row.concept, itf_row.out_pen) == (book.ITF_CONCEPT, Decimal("0.10"))
    assert (await _cells(env, itf_row.sheet_row))[2] == book.ITF_CONCEPT
    assert len(env.sheets.writes) == writes_before


async def test_a_confirmed_itf_row_the_owner_relabelled_is_left_alone(
    db_pool: Any, env: ExpensesEnv, task: TaskContext
) -> None:
    """R-G43: a row confirmed before and relabelled by the owner since is not confirmed again."""
    await _prepared(env, task)
    day = datetime(2026, 11, 14, tzinfo=UTC).date()
    await _file_statement(db_pool, "BA-PEN", 2026, 11, (Line(day, "IMPUESTO ITF", "out", Decimal("0.10")),))
    await sync.run(env, task, itf_on=True)
    itf_row = next(row for row in await _rows(db_pool) if row.kind == "itf")
    assert itf_row.sheet_row is not None
    _seed(
        env,
        itf_row.sheet_row,
        "BA",
        "14/11/2026",
        book.ITF_UNVERIFIED,
        None,
        Decimal("0.10"),
        None,
        None,
    )

    await sync.run(env, task, itf_on=True)

    itf_row = next(row for row in await _rows(db_pool) if row.kind == "itf")
    assert (itf_row.concept, itf_row.out_pen) == (book.ITF_UNVERIFIED, Decimal("0.10"))
    assert (await _cells(env, itf_row.sheet_row))[2] == book.ITF_UNVERIFIED
    async with db_pool.connection() as conn:
        cur = await conn.execute(
            "SELECT count(*) FROM k_audit WHERE module = 'expenses' AND action = 'itf_corrected' "
            "AND subject = %s AND detail->>'new_concept' = %s",
            (f"book:{itf_row.id}", book.ITF_CONFIRMED),
        )
        found = await cur.fetchone()
    assert found == (1,)


async def test_a_pen_row_sharing_a_sheet_code_with_usd_is_retried_in_pen(
    db_pool: Any, env: ExpensesEnv, task: TaskContext
) -> None:
    """R-G43: the retry takes the currency of the line's account when two accounts share a sheet code."""
    sheet = _Sheet()
    env = replace(env, sheets=sheet, settings=_settings(accounts=[BANK_PEN, BANK_USD]))
    _seed(env, 7, "BA", "14/11/2026", "Pago", None, Decimal("2500.00"))
    _seed(env, 8, "BA", "14/11/2026", "Pago USD", None, None, None, Decimal("3500.00"))
    await sync.run(env, task, itf_on=True)
    day = datetime(2026, 11, 14, tzinfo=UTC).date()
    await _file_statement(db_pool, "BA-PEN", 2026, 11, (Line(day, "IMPUESTO ITF", "out", Decimal("0.10")),))
    sheet.drop_writes = 1

    await sync.run(env, task, itf_on=True)

    rows = await _rows(db_pool)
    pen_itf = next(row for row in rows if row.kind == "itf" and row.out_pen is not None)
    usd_itf = next(row for row in rows if row.kind == "itf" and row.out_usd is not None)
    assert (pen_itf.concept, pen_itf.out_pen) == (book.ITF_CONCEPT, Decimal("0.10"))
    assert (usd_itf.concept, usd_itf.out_usd) == (book.ITF_CONCEPT, Decimal("0.15"))

    await sync.run(env, task, itf_on=True)

    rows = await _rows(db_pool)
    pen_itf = next(row for row in rows if row.kind == "itf" and row.out_pen is not None)
    usd_itf = next(row for row in rows if row.kind == "itf" and row.out_usd is not None)
    assert (pen_itf.concept, pen_itf.out_pen, pen_itf.out_usd) == (
        book.ITF_CONFIRMED,
        Decimal("0.10"),
        None,
    )
    assert (usd_itf.concept, usd_itf.out_usd, usd_itf.out_pen) == (
        book.ITF_CONCEPT,
        Decimal("0.15"),
        None,
    )
    assert pen_itf.sheet_row is not None
    assert (await _cells(env, pen_itf.sheet_row))[2] == book.ITF_CONFIRMED
    assert (await _cells(env, pen_itf.sheet_row))[4] == Decimal("0.10")
    assert usd_itf.sheet_row is not None
    assert (await _cells(env, usd_itf.sheet_row))[2] == book.ITF_CONCEPT


async def test_a_row_standing_on_two_sheet_lines_is_not_written(
    db_pool: Any, env: ExpensesEnv, task: TaskContext, caplog: pytest.LogCaptureFixture
) -> None:
    """R-G43: a row whose values appear on two sheet lines is ambiguous, warned and not written."""
    await _prepared(env, task)
    day = datetime(2026, 11, 14, tzinfo=UTC).date()
    await _file_statement(db_pool, "BA-PEN", 2026, 11, (Line(day, "IMPUESTO ITF", "out", Decimal("0.10")),))
    rows_before = await _rows(db_pool)
    itf_row = next(row for row in rows_before if row.kind == "itf")
    async with db_pool.connection() as conn:
        assert await bank_store.save_matches(conn, "BA-PEN", 2026, 11, {1: itf_row.id})
        await conn.commit()
    _seed(env, 8, "BA", "14/11/2026", "Otra", None, Decimal("1.00"), None, None)
    itf_cells: list[Cell] = ["BA", "14/11/2026", book.ITF_CONCEPT, None, Decimal("0.10"), None, None]
    _seed(env, 9, *itf_cells)
    _seed(env, 10, *itf_cells)
    writes_before = len(env.sheets.writes)

    with caplog.at_level(logging.WARNING):
        await reconcile.run(env, task)

    assert "ITF correction ambiguous" in caplog.text
    assert await _rows(db_pool) == rows_before
    assert len(env.sheets.writes) == writes_before


async def test_a_refused_retry_is_reported_and_the_other_statement_is_still_matched(
    db_pool: Any, env: ExpensesEnv, task: TaskContext
) -> None:
    """R-G43: a refused retry is raised after the other statement of the run is still matched."""
    sheet = _Sheet()
    env = replace(env, sheets=sheet)
    await _prepared(env, task)
    day = datetime(2026, 11, 14, tzinfo=UTC).date()
    await _file_statement(db_pool, "BA-PEN", 2026, 11, (Line(day, "IMPUESTO ITF", "out", Decimal("0.10")),))
    itf_row = next(row for row in await _rows(db_pool) if row.kind == "itf")
    async with db_pool.connection() as conn:
        assert await bank_store.save_matches(conn, "BA-PEN", 2026, 11, {1: itf_row.id})
        await conn.commit()
    await _file_statement(
        db_pool,
        "BA-PEN",
        2026,
        12,
        (Line(datetime(2026, 12, 1, tzinfo=UTC).date(), "COMISION MANTENIMIENTO", "out", Decimal("12.50")),),
    )
    sheet.refuse_writes = 1

    with pytest.raises(StorageRefused):
        await reconcile.run(env, task)

    async with db_pool.connection() as conn:
        assert await bank_store.matched_months(conn) == {("BA-PEN", 2026, 11), ("BA-PEN", 2026, 12)}
    itf_row = next(row for row in await _rows(db_pool) if row.kind == "itf")
    assert itf_row.concept == book.ITF_CONCEPT


async def test_a_skipped_owner_sync_leaves_a_linked_itf_line_unchanged(
    db_pool: Any, env: ExpensesEnv, task: TaskContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-G43: a skipped owner sync leaves stale places alone, so the linked ITF line is not confirmed."""
    await _prepared(env, task)
    itf_row = next(row for row in await _rows(db_pool) if row.kind == "itf")
    assert itf_row.sheet_row is not None
    day = datetime(2026, 11, 14, tzinfo=UTC).date()
    await _file_statement(db_pool, "BA-PEN", 2026, 11, (Line(day, "IMPUESTO ITF", "out", Decimal("0.10")),))
    async with db_pool.connection() as conn:
        assert await bank_store.save_matches(conn, "BA-PEN", 2026, 11, {1: itf_row.id})
        await conn.commit()
    before = await _cells(env, itf_row.sheet_row)

    async def skipped(*_args: Any, **_kwargs: Any) -> book_owner.OwnerSync:
        return book_owner.OwnerSync(0, [], skipped=True)

    monkeypatch.setattr(book_owner, "sync_owner_rows", skipped)
    await sync.run(env, task, itf_on=True)

    assert await _cells(env, itf_row.sheet_row) == before
    row = next(row for row in await _rows(db_pool) if row.id == itf_row.id)
    assert row.concept == book.ITF_CONCEPT


async def test_a_linked_itf_row_of_a_deleted_tab_is_left_alone(
    db_pool: Any, env: ExpensesEnv, task: TaskContext
) -> None:
    """R-G43: a linked ITF row whose tab was deleted is skipped without being read or written."""
    sheet = _Sheet()
    env = replace(env, sheets=sheet)
    await _prepared(env, task)
    itf_row = next(row for row in await _rows(db_pool) if row.kind == "itf")
    day = datetime(2026, 11, 14, tzinfo=UTC).date()
    await _file_statement(db_pool, "BA-PEN", 2026, 11, (Line(day, "IMPUESTO ITF", "out", Decimal("0.10")),))
    async with db_pool.connection() as conn:
        assert await bank_store.save_matches(conn, "BA-PEN", 2026, 11, {1: itf_row.id})
        await conn.commit()
    del sheet.grid[(env.settings.book.spreadsheet_id, env.settings.book.tab)]
    writes_before = len(sheet.writes)

    await reconcile.run(env, task)

    assert len(sheet.writes) == writes_before
    row = next(row for row in await _rows(db_pool) if row.id == itf_row.id)
    assert row.concept == book.ITF_CONCEPT


async def test_a_refused_tab_read_is_reported_and_the_other_statement_is_still_matched(
    db_pool: Any, env: ExpensesEnv, task: TaskContext
) -> None:
    """R-G43: a refused retry tab read is raised after the other statement of the run is still matched."""
    sheet = _Sheet()
    env = replace(env, sheets=sheet)
    await _prepared(env, task)
    day = datetime(2026, 11, 14, tzinfo=UTC).date()
    await _file_statement(db_pool, "BA-PEN", 2026, 11, (Line(day, "IMPUESTO ITF", "out", Decimal("0.10")),))
    itf_row = next(row for row in await _rows(db_pool) if row.kind == "itf")
    async with db_pool.connection() as conn:
        assert await bank_store.save_matches(conn, "BA-PEN", 2026, 11, {1: itf_row.id})
        await conn.commit()
    await _file_statement(
        db_pool,
        "BA-PEN",
        2026,
        12,
        (Line(datetime(2026, 12, 1, tzinfo=UTC).date(), "COMISION MANTENIMIENTO", "out", Decimal("12.50")),),
    )
    sheet.refuse_tabs = True

    with pytest.raises(StorageRefused):
        await reconcile.run(env, task)

    async with db_pool.connection() as conn:
        assert await bank_store.matched_months(conn) == {("BA-PEN", 2026, 11), ("BA-PEN", 2026, 12)}
    itf_row = next(row for row in await _rows(db_pool) if row.kind == "itf")
    assert itf_row.concept == book.ITF_CONCEPT


async def test_a_linked_itf_row_of_a_deleted_tab_warns_with_its_id(
    db_pool: Any, env: ExpensesEnv, task: TaskContext, caplog: pytest.LogCaptureFixture
) -> None:
    """R-G43: skipping a linked ITF row whose tab is gone logs only its row id."""
    sheet = _Sheet()
    env = replace(env, sheets=sheet)
    await _prepared(env, task)
    itf_row = next(row for row in await _rows(db_pool) if row.kind == "itf")
    day = datetime(2026, 11, 14, tzinfo=UTC).date()
    await _file_statement(db_pool, "BA-PEN", 2026, 11, (Line(day, "IMPUESTO ITF", "out", Decimal("0.10")),))
    async with db_pool.connection() as conn:
        assert await bank_store.save_matches(conn, "BA-PEN", 2026, 11, {1: itf_row.id})
        await conn.commit()
    del sheet.grid[(env.settings.book.spreadsheet_id, env.settings.book.tab)]

    with caplog.at_level(logging.WARNING):
        await reconcile.run(env, task)

    assert f"book row {itf_row.id}:" in caplog.text


async def test_a_skipped_owner_sync_does_not_rewrite_stale_rows(
    env: ExpensesEnv, task: TaskContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-G43: a skipped owner sync skips the stale rewrite, which writes at stored places."""
    called = False

    async def skipped(*_args: Any, **_kwargs: Any) -> book_owner.OwnerSync:
        return book_owner.OwnerSync(0, [], skipped=True)

    async def rewrite(*_args: Any, **_kwargs: Any) -> None:
        nonlocal called
        called = True

    monkeypatch.setattr(book_owner, "sync_owner_rows", skipped)
    monkeypatch.setattr(sync, "_rewrite_stale", rewrite)

    await sync.run(env, task, itf_on=True)

    assert not called
