"""The calculated ITF pass: rows written, corrected and left alone (R-G41)."""

from __future__ import annotations

import asyncio
import logging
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
from invoicebot.kernel.storage import Cell, StorageUnavailable
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules.bank import store as bank_store
from invoicebot.modules.expenses import book, book_owner, itf, module, sync
from invoicebot.modules.expenses.book_owner import AmountCorrection
from invoicebot.modules.expenses.records import BookRow, ExpensesEnv
from invoicebot.modules.expenses.settings import ExpenseSettings

pytestmark = pytest.mark.asyncio(loop_scope="session")

NOW = datetime(2026, 11, 14, 15, 0, tzinfo=UTC)
TODAY = "14/11/2026"
START = "01/11/2026"
BANK_PEN = {"code": "BA-PEN", "name": "Banco A", "currency": "PEN", "sheet_code": "BA"}
BANK_USD = {"code": "BA-USD", "name": "Banco A USD", "currency": "USD", "sheet_code": "BA"}


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def _no_expenses(db_pool: Any) -> AsyncIterator[None]:
    async with db_pool.connection() as conn:
        await clear_expenses(conn)
    yield
    async with db_pool.connection() as conn:
        await clear_expenses(conn)


def _settings(**changes: Any) -> ExpenseSettings:
    return ExpenseSettings.model_validate({**SETTINGS, "accounts": [BANK_PEN], "itf_start": START, **changes})


def _env(tmp_path: Path, **changes: Any) -> ExpensesEnv:
    return ExpensesEnv(
        FakeFolders("root"),
        FakeSheet(),
        _settings(**changes),
        tmp_path,
        ZoneInfo("America/Lima"),
        asyncio.Lock(),
        asyncio.Lock(),
    )


@pytest.fixture
def env(tmp_path: Path) -> ExpensesEnv:
    return _env(tmp_path)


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


def _seed(env: ExpensesEnv, row: int, *values: Cell) -> None:
    env.sheets.seed(env.settings.book.spreadsheet_id, env.settings.book.tab, row, values)


async def _cells(env: ExpensesEnv, row: int) -> list[Cell]:
    found = await env.sheets.read(env.settings.book.spreadsheet_id, env.settings.book.tab, row, row, "A", "G")
    return found[0] if found else []


def _insert_above(env: ExpensesEnv, row: int, values: list[Cell]) -> None:
    """Insert a line at ``row``, shifting the sheet rows from there down by one."""
    grid = env.sheets.grid[(env.settings.book.spreadsheet_id, env.settings.book.tab)]
    for number in sorted((n for n in grid if n >= row), reverse=True):
        grid[number + 1] = grid.pop(number)
    grid[row] = list(values)


async def _rows(db_pool: Any) -> list[BookRow]:
    async with db_pool.connection() as conn, conn.cursor(row_factory=class_row(BookRow)) as cur:
        await cur.execute("SELECT * FROM expenses_book_rows ORDER BY id")
        return await cur.fetchall()


async def _run(env: ExpensesEnv, task: TaskContext, *, itf_on: bool = True) -> None:
    await sync.run(env, task, itf_on=itf_on)


async def _close(db_pool: Any, code: str, year: int, month: int) -> None:
    async with db_pool.connection() as conn:
        await bank_store.close_months(conn, code, [(year, month)], "yo")
        await conn.commit()


async def _file_statement(db_pool: Any, code: str, year: int, month: int) -> None:
    async with db_pool.connection() as conn:
        await bank_store.record_statement(
            conn,
            account_code=code,
            year=year,
            month=month,
            file_id="f1",
            file_name="2026-11.pdf",
            total_in=Decimal("2500.00"),
            total_out=Decimal("0.10"),
            closing_balance=None,
            filed_by="yo",
        )
        await conn.commit()


async def test_an_unset_start_date_adds_no_row(db_pool: Any, tmp_path: Path, task: TaskContext) -> None:
    """R-G41: with no start date ITF is off."""
    env = _env(tmp_path, itf_start=None)
    _seed(env, 7, "BA", TODAY, "Pago", None, Decimal("2500.00"))

    await _run(env, task)

    assert [row for row in await _rows(db_pool) if row.kind == "itf"] == []


async def test_sync_without_itf_on_adds_no_row(env: ExpensesEnv, db_pool: Any, task: TaskContext) -> None:
    """R-G41: the pass runs only when bank is on."""
    _seed(env, 7, "BA", TODAY, "Pago", None, Decimal("2500.00"))

    await sync.run(env, task)

    assert [row for row in await _rows(db_pool) if row.kind == "itf"] == []


async def test_an_owner_movement_gets_its_itf_row_on_the_sheet(
    db_pool: Any, env: ExpensesEnv, task: TaskContext
) -> None:
    """R-G41: a 2,500 owner movement pays 0.10 and the row is appended to the sheet."""
    _seed(env, 7, "BA", TODAY, "Pago", None, Decimal("2500.00"))

    await _run(env, task)

    itf_rows = [row for row in await _rows(db_pool) if row.kind == "itf"]
    assert len(itf_rows) == 1
    row = itf_rows[0]
    assert (row.origin, row.concept, row.out_pen, row.out_usd, row.state) == (
        "bot",
        "ITF -- calculado",
        Decimal("0.10"),
        None,
        "present",
    )
    assert await _cells(env, 8) == [
        "BA",
        TODAY,
        "ITF -- calculado",
        None,
        Decimal("0.10"),
        None,
        None,
    ]
    async with db_pool.connection() as conn:
        cur = await conn.execute(
            "SELECT detail->>'amount' FROM k_audit WHERE module = 'expenses' AND action = 'itf_added'"
        )
        assert await cur.fetchall() == [("0.10",)]


async def test_a_second_run_adds_nothing(env: ExpensesEnv, db_pool: Any, task: TaskContext) -> None:
    """R-G41: an unchanged day keeps its one ITF row."""
    _seed(env, 7, "BA", TODAY, "Pago", None, Decimal("2500.00"))
    await _run(env, task)

    await _run(env, task)

    itf_rows = [row for row in await _rows(db_pool) if row.kind == "itf"]
    assert [(row.concept, row.out_pen) for row in itf_rows] == [("ITF -- calculado", Decimal("0.10"))]
    assert (await _cells(env, 8))[4] == Decimal("0.10")


async def test_another_movement_rewrites_the_itf_row(
    db_pool: Any, env: ExpensesEnv, task: TaskContext
) -> None:
    """R-G41: adding 1,000 to the same day raises the row to 0.15 on the sheet and in the table."""
    _seed(env, 7, "BA", TODAY, "Pago", None, Decimal("2500.00"))
    await _run(env, task)
    _seed(env, 9, "BA", TODAY, "Pago 2", None, Decimal("1000.00"))

    await _run(env, task)

    itf_rows = [row for row in await _rows(db_pool) if row.kind == "itf"]
    assert [(row.out_pen, row.state) for row in itf_rows] == [(Decimal("0.15"), "present")]
    assert await _cells(env, 8) == [
        "BA",
        TODAY,
        "ITF -- calculado",
        None,
        Decimal("0.15"),
        None,
        None,
    ]
    async with db_pool.connection() as conn:
        cur = await conn.execute(
            "SELECT detail FROM k_audit WHERE module = 'expenses' AND action = 'itf_corrected'"
        )
        assert await cur.fetchall() == [
            (
                {
                    "old": "0.10",
                    "new": "0.15",
                    "old_concept": book.ITF_CONCEPT,
                    "new_concept": book.ITF_CONCEPT,
                },
            )
        ]


async def test_a_removed_movement_rewrites_the_itf_row_to_zero(
    db_pool: Any, env: ExpensesEnv, task: TaskContext
) -> None:
    """R-G41: a day whose movement is gone keeps its ITF row at 0.00."""
    _seed(env, 7, "BA", TODAY, "Pago", None, Decimal("2500.00"))
    await _run(env, task)
    del env.sheets.grid[(env.settings.book.spreadsheet_id, env.settings.book.tab)][7]

    await _run(env, task)

    itf_rows = [row for row in await _rows(db_pool) if row.kind == "itf"]
    assert [(row.out_pen, row.state) for row in itf_rows] == [(Decimal("0.00"), "present")]
    assert (await _cells(env, 8))[4] == Decimal("0.00")


async def test_a_day_before_the_start_gets_no_row(env: ExpensesEnv, db_pool: Any, task: TaskContext) -> None:
    """R-G41: only days from the start date count."""
    _seed(env, 7, "BA", "31/10/2026", "Pago", None, Decimal("2500.00"))

    await _run(env, task)

    assert [row for row in await _rows(db_pool) if row.kind == "itf"] == []


async def test_a_usd_account_sharing_the_sheet_code_has_its_own_row(
    db_pool: Any, tmp_path: Path, task: TaskContext
) -> None:
    """R-G41: two accounts with one sheet code keep their ITF rows apart, in their own column."""
    env = _env(tmp_path, accounts=[BANK_PEN, BANK_USD])
    _seed(env, 7, "BA", TODAY, "Pago USD", None, None, None, Decimal("2500.00"))

    await _run(env, task)

    itf_rows = [row for row in await _rows(db_pool) if row.kind == "itf"]
    assert [(row.idem_key, row.out_pen, row.out_usd) for row in itf_rows] == [
        ("itf:ba:USD:2026-11-14", None, Decimal("0.10"))
    ]
    assert await _cells(env, 8) == [
        "BA",
        TODAY,
        "ITF -- calculado",
        None,
        None,
        None,
        Decimal("0.10"),
    ]


async def test_a_gone_itf_row_is_not_added_again(env: ExpensesEnv, db_pool: Any, task: TaskContext) -> None:
    """R-G41: the owner removed the ITF row; the pass leaves it gone."""
    _seed(env, 7, "BA", TODAY, "Pago", None, Decimal("2500.00"))
    await _run(env, task)
    del env.sheets.grid[(env.settings.book.spreadsheet_id, env.settings.book.tab)][8]

    await _run(env, task)

    itf_rows = [row for row in await _rows(db_pool) if row.kind == "itf"]
    assert [(row.out_pen, row.state) for row in itf_rows] == [(Decimal("0.10"), "gone")]
    assert not any(
        len(cells) > 2 and cells[2] == "ITF -- calculado"
        for cells in env.sheets.grid[(env.settings.book.spreadsheet_id, env.settings.book.tab)].values()
    )


async def test_rows_of_another_account_or_cash_are_not_counted(
    env: ExpensesEnv, db_pool: Any, task: TaskContext
) -> None:
    """R-G41: only the rows of the account's own sheet code are its movements."""
    _seed(env, 7, "BB", TODAY, "Otro banco", None, Decimal("2500.00"))
    _seed(env, 8, "Efectivo", TODAY, "Caja", None, Decimal("2500.00"))

    await _run(env, task)

    assert [row for row in await _rows(db_pool) if row.kind == "itf"] == []


async def test_accounts_sharing_a_sheet_code_and_currency_have_one_itf_row(
    db_pool: Any, tmp_path: Path, task: TaskContext
) -> None:
    """R-G41: an inactive and an active account of the same sheet code and currency share one ITF row."""
    inactive = {**BANK_PEN, "code": "BA-OLD", "active": False}
    env = _env(tmp_path, accounts=[inactive, BANK_PEN])
    _seed(env, 7, "BA", TODAY, "Pago", None, Decimal("2500.00"))

    await _run(env, task)

    itf_rows = [row for row in await _rows(db_pool) if row.kind == "itf"]
    assert [(row.idem_key, row.out_pen) for row in itf_rows] == [("itf:ba:PEN:2026-11-14", Decimal("0.10"))]
    assert (await _cells(env, 8))[4] == Decimal("0.10")
    assert not any(await _cells(env, 9))


async def test_a_usd_itf_row_is_corrected_on_the_sheet_and_table(
    db_pool: Any, tmp_path: Path, task: TaskContext
) -> None:
    """R-G41: a second USD movement raises the USD ITF row to 0.15 in its own column."""
    env = _env(tmp_path, accounts=[BANK_USD])
    _seed(env, 7, "BA", TODAY, "Pago USD", None, None, None, Decimal("2500.00"))
    await _run(env, task)
    _seed(env, 9, "BA", TODAY, "Pago USD 2", None, None, None, Decimal("1000.00"))

    await _run(env, task)

    itf_rows = [row for row in await _rows(db_pool) if row.kind == "itf"]
    assert [(row.out_pen, row.out_usd, row.state) for row in itf_rows] == [(None, Decimal("0.15"), "present")]
    cells = await _cells(env, 8)
    assert (cells[4], cells[6]) == (None, Decimal("0.15"))


async def test_an_ambiguous_itf_correction_keeps_the_amount_and_warns(
    db_pool: Any, tmp_path: Path, task: TaskContext, caplog: pytest.LogCaptureFixture
) -> None:
    """R-G41: a correction whose sheet row is duplicated is left unchanged and logs a warning."""
    env = _env(tmp_path)
    _seed(env, 7, "BA", TODAY, "Pago", None, Decimal("2500.00"))
    await _run(env, task)
    row = next(row for row in await _rows(db_pool) if row.kind == "itf")
    _seed(env, 9, "BA", TODAY, "Pago 2", None, Decimal("1000.00"))
    await book_owner.sync_owner_rows(db_pool.connection, env.sheets, env.settings.book, NOW)
    del env.sheets.grid[(env.settings.book.spreadsheet_id, env.settings.book.tab)][8]
    _seed(env, 10, "BA", TODAY, "ITF -- calculado", None, Decimal("0.10"), None, None)
    _seed(env, 11, "BA", TODAY, "ITF -- calculado", None, Decimal("0.10"), None, None)
    caplog.set_level(logging.WARNING, logger="invoicebot.modules.expenses.itf")

    await itf.refresh(env, task)

    itf_rows = [row for row in await _rows(db_pool) if row.kind == "itf"]
    assert [(row.out_pen, row.state) for row in itf_rows] == [(Decimal("0.10"), "present")]
    warnings = [record for record in caplog.records if record.name == "invoicebot.modules.expenses.itf"]
    assert len(warnings) == 1
    message = warnings[0].getMessage()
    assert str(row.id) in message
    assert "ambiguous" in message
    assert "0.10" not in message
    assert "0.15" not in message


async def test_the_owner_sync_keeps_an_itf_row_with_the_other_bot_concept(
    db_pool: Any, env: ExpensesEnv, task: TaskContext
) -> None:
    """R-G46, R-G47: an ITF row whose sheet concept is the other bot concept stays present and takes it."""
    _seed(env, 7, "BA", TODAY, "Pago", None, Decimal("2500.00"))
    await _run(env, task)
    _seed(env, 8, "BA", TODAY, book.ITF_UNVERIFIED, None, Decimal("0.10"))

    synced = await book_owner.sync_owner_rows(db_pool.connection, env.sheets, env.settings.book, NOW)

    assert (synced.added, synced.gone) == (0, [])
    itf_rows = [row for row in await _rows(db_pool) if row.kind == "itf"]
    assert [(row.concept, row.state, row.sheet_row) for row in itf_rows] == [
        (book.ITF_UNVERIFIED, "present", 8)
    ]


async def test_a_moved_bot_itf_row_prefers_the_line_with_its_own_concept(
    db_pool: Any, env: ExpensesEnv, task: TaskContext
) -> None:
    """R-G46: an owner ITF line inserted at the bot row's place leaves the bot row on its own-concept line."""
    _seed(env, 7, "BA", TODAY, "Pago", None, Decimal("2500.00"))
    await _run(env, task)
    _insert_above(env, 8, ["BA", TODAY, book.ITF_CONFIRMED, None, Decimal("0.10"), None, None])

    synced = await book_owner.sync_owner_rows(db_pool.connection, env.sheets, env.settings.book, NOW)

    assert (synced.added, synced.gone) == (1, [])
    rows = await _rows(db_pool)
    bot = next(row for row in rows if row.kind == "itf")
    assert (bot.concept, bot.state, bot.sheet_row) == (book.ITF_CONCEPT, "present", 9)
    owners = [row for row in rows if row.origin == "owner" and row.sheet_row == 8]
    assert [(row.concept, row.out_pen, row.state) for row in owners] == [
        (book.ITF_CONFIRMED, Decimal("0.10"), "present")
    ]


async def test_a_relabelled_bot_itf_row_keeps_its_place_next_to_an_owner_line(
    db_pool: Any, env: ExpensesEnv, task: TaskContext
) -> None:
    """R-G46: a relabelled bot ITF row keeps its place beside a present owner ITF line."""
    _seed(env, 7, "BA", TODAY, "Pago", None, Decimal("2500.00"))
    await _run(env, task)
    _seed(env, 8, "BA", TODAY, book.ITF_CONFIRMED, None, Decimal("0.10"))
    _seed(env, 9, "BA", TODAY, book.ITF_CONFIRMED, None, Decimal("0.10"))
    await book_owner.sync_owner_rows(db_pool.connection, env.sheets, env.settings.book, NOW)
    _seed(env, 8, "BA", TODAY, book.ITF_UNVERIFIED, None, Decimal("0.10"))

    synced = await book_owner.sync_owner_rows(db_pool.connection, env.sheets, env.settings.book, NOW)

    assert (synced.added, synced.gone) == (0, [])
    rows = await _rows(db_pool)
    bot = next(row for row in rows if row.kind == "itf")
    assert (bot.concept, bot.state, bot.sheet_row) == (book.ITF_UNVERIFIED, "present", 8)
    owners = [row for row in rows if row.origin == "owner" and row.sheet_row == 9]
    assert [(row.concept, row.state) for row in owners] == [(book.ITF_CONFIRMED, "present")]


async def test_a_moved_relabelled_bot_itf_row_does_not_take_the_owner_line(
    db_pool: Any, env: ExpensesEnv, task: TaskContext
) -> None:
    """R-G46: a moved relabelled bot ITF row does not take the line a present owner row accounts for."""
    _seed(env, 7, "BA", TODAY, "Pago", None, Decimal("2500.00"))
    await _run(env, task)
    _seed(env, 8, "BA", TODAY, book.ITF_CONFIRMED, None, Decimal("0.10"))
    _seed(env, 9, "BA", TODAY, book.ITF_CONFIRMED, None, Decimal("0.10"))
    await book_owner.sync_owner_rows(db_pool.connection, env.sheets, env.settings.book, NOW)
    del env.sheets.grid[(env.settings.book.spreadsheet_id, env.settings.book.tab)][8]
    _seed(env, 10, "BA", TODAY, book.ITF_UNVERIFIED, None, Decimal("0.10"))

    synced = await book_owner.sync_owner_rows(db_pool.connection, env.sheets, env.settings.book, NOW)

    assert (synced.added, synced.gone) == (0, [])
    rows = await _rows(db_pool)
    owners = [row for row in rows if row.origin == "owner" and row.sheet_row == 9]
    assert [(row.concept, row.state) for row in owners] == [(book.ITF_CONFIRMED, "present")]


async def test_an_owner_tag_on_their_copy_does_not_move_the_bot_itf_row(
    db_pool: Any, env: ExpensesEnv, task: TaskContext
) -> None:
    """R-G46: a K tag typed on the owner's copy of a line leaves the bot ITF row on its own line."""
    _seed(env, 7, "BA", TODAY, "Pago", None, Decimal("2500.00"))
    await _run(env, task)
    line = ["BA", TODAY, book.ITF_CONFIRMED, None, Decimal("0.10")]
    _seed(env, 8, *line)
    _seed(env, 9, *line)
    await book_owner.sync_owner_rows(db_pool.connection, env.sheets, env.settings.book, NOW)
    _seed(env, 9, *line, None, None, None, None, None, "viaje")

    await book_owner.sync_owner_rows(db_pool.connection, env.sheets, env.settings.book, NOW)

    bot = next(row for row in await _rows(db_pool) if row.kind == "itf")
    assert (bot.state, bot.sheet_row) == ("present", 8)


async def test_an_itf_row_relabelled_in_place_is_still_claimed(
    db_pool: Any, env: ExpensesEnv, task: TaskContext
) -> None:
    """R-G46: a bot ITF row relabelled 'ITF' in place stays the bot's row."""
    _seed(env, 7, "BA", TODAY, "Pago", None, Decimal("2500.00"))
    await _run(env, task)
    _seed(env, 8, "BA", TODAY, book.ITF_CONFIRMED, None, Decimal("0.10"))

    synced = await book_owner.sync_owner_rows(db_pool.connection, env.sheets, env.settings.book, NOW)

    assert (synced.added, synced.gone) == (0, [])
    itf_rows = [row for row in await _rows(db_pool) if row.kind == "itf"]
    assert [(row.concept, row.state, row.sheet_row) for row in itf_rows] == [
        (book.ITF_CONFIRMED, "present", 8)
    ]


async def test_an_itf_row_relabelled_and_moved_with_no_old_concept_is_still_claimed(
    db_pool: Any, env: ExpensesEnv, task: TaskContext
) -> None:
    """R-G46: a bot ITF row relabelled 'ITF' and moved, with no old-concept line left, stays the bot's row."""
    _seed(env, 7, "BA", TODAY, "Pago", None, Decimal("2500.00"))
    await _run(env, task)
    del env.sheets.grid[(env.settings.book.spreadsheet_id, env.settings.book.tab)][8]
    _seed(env, 9, "BA", TODAY, book.ITF_CONFIRMED, None, Decimal("0.10"))

    synced = await book_owner.sync_owner_rows(db_pool.connection, env.sheets, env.settings.book, NOW)

    assert (synced.added, synced.gone) == (0, [])
    itf_rows = [row for row in await _rows(db_pool) if row.kind == "itf"]
    assert [(row.concept, row.state, row.sheet_row) for row in itf_rows] == [
        (book.ITF_CONFIRMED, "present", 9)
    ]


async def test_an_owner_typed_concept_is_not_the_bot_itf_row(
    db_pool: Any, env: ExpensesEnv, task: TaskContext
) -> None:
    """R-G46: an ITF row whose concept the owner typed is not the bot's and is marked gone."""
    _seed(env, 7, "BA", TODAY, "Pago", None, Decimal("2500.00"))
    await _run(env, task)
    _seed(env, 8, "BA", TODAY, "ITF -- comision", None, Decimal("0.10"))

    synced = await book_owner.sync_owner_rows(db_pool.connection, env.sheets, env.settings.book, NOW)

    assert [row.kind for row in synced.gone] == ["itf"]
    rows = await _rows(db_pool)
    assert [(row.origin, row.state) for row in rows if row.kind == "itf"] == [("bot", "gone")]
    assert any(row.origin == "owner" and row.concept == "ITF -- comision" for row in rows)


async def test_rows_of_a_closed_month_get_the_unverified_concept_on_the_next_pass(
    db_pool: Any, env: ExpensesEnv, task: TaskContext
) -> None:
    """R-G47: closing a month turns its ITF row into 'ITF -- sin verificar' on the next pass."""
    _seed(env, 7, "BA", TODAY, "Pago", None, Decimal("2500.00"))
    await _run(env, task)
    await _close(db_pool, "BA-PEN", 2026, 11)

    await _run(env, task)

    itf_rows = [row for row in await _rows(db_pool) if row.kind == "itf"]
    assert [(row.concept, row.out_pen, row.state) for row in itf_rows] == [
        (book.ITF_UNVERIFIED, Decimal("0.10"), "present")
    ]
    assert (await _cells(env, 8))[2] == book.ITF_UNVERIFIED


async def test_closed_month_keeps_other_months_and_other_pairs_calculated(
    db_pool: Any, tmp_path: Path, task: TaskContext
) -> None:
    """R-G47: only the closed account's pair and month change; other months and pairs keep 'calculado'."""
    inactive = {**BANK_PEN, "code": "BA-OLD", "active": False}
    env = _env(tmp_path, accounts=[inactive, BANK_PEN, BANK_USD], itf_start="01/10/2026")
    _seed(env, 7, "BA", "15/10/2026", "Pago octubre", None, Decimal("2500.00"))
    _seed(env, 9, "BA", TODAY, "Pago noviembre", None, Decimal("2500.00"))
    _seed(env, 11, "BA", TODAY, "Pago USD", None, None, None, Decimal("2500.00"))
    await _close(db_pool, "BA-PEN", 2026, 11)

    await _run(env, task)

    itf_rows = [row for row in await _rows(db_pool) if row.kind == "itf"]
    assert [(row.idem_key, row.concept) for row in itf_rows] == [
        ("itf:ba:PEN:2026-10-15", book.ITF_CONCEPT),
        ("itf:ba:PEN:2026-11-14", book.ITF_UNVERIFIED),
        ("itf:ba:USD:2026-11-14", book.ITF_CONCEPT),
    ]


async def test_a_new_itf_row_in_a_closed_month_is_born_unverified(
    db_pool: Any, env: ExpensesEnv, task: TaskContext
) -> None:
    """R-G47: a movement on a closed month with no ITF row yet gets an 'ITF -- sin verificar' one."""
    _seed(env, 7, "BA", TODAY, "Pago", None, Decimal("2500.00"))
    await _close(db_pool, "BA-PEN", 2026, 11)

    await _run(env, task)

    itf_rows = [row for row in await _rows(db_pool) if row.kind == "itf"]
    assert [(row.concept, row.state) for row in itf_rows] == [(book.ITF_UNVERIFIED, "present")]
    assert (await _cells(env, 8))[2] == book.ITF_UNVERIFIED


async def test_an_owner_typed_concept_is_not_replaced_by_the_pass(
    db_pool: Any, env: ExpensesEnv, task: TaskContext
) -> None:
    """R-G47: an ITF row whose concept the owner retyped is gone after the owner sync and is skipped."""
    _seed(env, 7, "BA", TODAY, "Pago", None, Decimal("2500.00"))
    await _run(env, task)
    _seed(env, 8, "BA", TODAY, "ITF -- comision", None, Decimal("0.10"))
    await book_owner.sync_owner_rows(db_pool.connection, env.sheets, env.settings.book, NOW)
    await _close(db_pool, "BA-PEN", 2026, 11)

    await _run(env, task)

    itf_rows = [row for row in await _rows(db_pool) if row.kind == "itf"]
    assert [(row.origin, row.concept, row.state) for row in itf_rows] == [("bot", book.ITF_CONCEPT, "gone")]
    assert (await _cells(env, 8))[2] == "ITF -- comision"


async def test_a_statement_row_returns_a_closed_months_itf_rows_to_calculated(
    db_pool: Any, env: ExpensesEnv, task: TaskContext
) -> None:
    """R-G47: once a statement is filed, closed_months leaves it out and the row is 'calculado' again."""
    _seed(env, 7, "BA", TODAY, "Pago", None, Decimal("2500.00"))
    await _close(db_pool, "BA-PEN", 2026, 11)
    await _run(env, task)
    await _file_statement(db_pool, "BA-PEN", 2026, 11)

    await _run(env, task)

    itf_rows = [row for row in await _rows(db_pool) if row.kind == "itf"]
    assert [(row.concept, row.state) for row in itf_rows] == [(book.ITF_CONCEPT, "present")]
    assert (await _cells(env, 8))[2] == book.ITF_CONCEPT


async def test_the_owner_sync_adopts_the_sheets_itf_concept_so_the_pass_rewrites_it(
    db_pool: Any, env: ExpensesEnv, task: TaskContext
) -> None:
    """R-G47: a sheet ITF concept the database lacks is taken so the next pass restores 'calculado'."""
    _seed(env, 7, "BA", TODAY, "Pago", None, Decimal("2500.00"))
    await _run(env, task)
    _seed(env, 8, "BA", TODAY, book.ITF_UNVERIFIED, None, Decimal("0.10"))

    synced = await book_owner.sync_owner_rows(db_pool.connection, env.sheets, env.settings.book, NOW)

    assert (synced.added, synced.gone) == (0, [])
    itf_rows = [row for row in await _rows(db_pool) if row.kind == "itf"]
    assert [(row.concept, row.state, row.sheet_row) for row in itf_rows] == [
        (book.ITF_UNVERIFIED, "present", 8)
    ]
    await _run(env, task)
    itf_rows = [row for row in await _rows(db_pool) if row.kind == "itf"]
    assert [(row.concept, row.out_pen, row.state) for row in itf_rows] == [
        (book.ITF_CONCEPT, Decimal("0.10"), "present")
    ]
    assert [*(await _cells(env, 8))[:5]] == [
        "BA",
        TODAY,
        book.ITF_CONCEPT,
        None,
        Decimal("0.10"),
    ]


async def test_a_moved_itf_row_with_the_other_bot_concept_is_rewritten_in_place(
    db_pool: Any, env: ExpensesEnv, task: TaskContext
) -> None:
    """R-G47: a moved ITF row under the other bot concept is found on an amount change and rewritten."""
    _seed(env, 7, "BA", TODAY, "Pago", None, Decimal("2500.00"))
    await _run(env, task)
    del env.sheets.grid[(env.settings.book.spreadsheet_id, env.settings.book.tab)][8]
    _seed(env, 9, "BA", TODAY, book.ITF_UNVERIFIED, None, Decimal("0.10"))
    async with db_pool.connection() as conn:
        await conn.execute(
            "UPDATE expenses_book_rows SET out_pen = %s WHERE kind <> 'itf' AND state <> 'gone'",
            (Decimal("3500.00"),),
        )
        await conn.commit()

    await itf.refresh(env, task)

    itf_rows = [row for row in await _rows(db_pool) if row.kind == "itf"]
    assert [(row.concept, row.out_pen, row.state, row.sheet_row) for row in itf_rows] == [
        (book.ITF_CONCEPT, Decimal("0.15"), "present", 9)
    ]
    assert [*(await _cells(env, 9))[:5]] == [
        "BA",
        TODAY,
        book.ITF_CONCEPT,
        None,
        Decimal("0.15"),
    ]
    assert not any(await _cells(env, 8))


async def _set_movement(db_pool: Any, amount: Decimal) -> None:
    async with db_pool.connection() as conn:
        await conn.execute(
            "UPDATE expenses_book_rows SET out_pen = %s WHERE kind <> 'itf' AND state <> 'gone'",
            (amount,),
        )
        await conn.commit()


async def test_a_correction_landing_unseen_is_stored_before_a_later_total_change(
    db_pool: Any, env: ExpensesEnv, task: TaskContext
) -> None:
    """R-G41: a write that landed unseen is stored; a later total change rewrites the row, never gone."""
    _seed(env, 7, "BA", TODAY, "Pago", None, Decimal("2500.00"))
    await _run(env, task)
    await _set_movement(db_pool, Decimal("3500.00"))
    env.sheets.after_write = lambda: env.sheets.fail("read")
    with pytest.raises(StorageUnavailable):
        await itf.refresh(env, task)
    env.sheets.after_write = None
    await _set_movement(db_pool, Decimal("4500.00"))

    await itf.refresh(env, task)

    itf_rows = [row for row in await _rows(db_pool) if row.kind == "itf"]
    assert [(row.out_pen, row.state) for row in itf_rows] == [(Decimal("0.20"), "present")]
    assert (await _cells(env, 8))[4] == Decimal("0.20")
    assert [row for row in await _rows(db_pool) if row.state == "gone"] == []


async def test_a_correction_whose_write_failed_is_rewritten_by_the_next_pass(
    db_pool: Any, env: ExpensesEnv, task: TaskContext
) -> None:
    """R-G41: a write that never landed is retried by the next pass and corrected."""
    _seed(env, 7, "BA", TODAY, "Pago", None, Decimal("2500.00"))
    await _run(env, task)
    row = next(row for row in await _rows(db_pool) if row.kind == "itf")
    await _set_movement(db_pool, Decimal("3500.00"))
    env.sheets.fail("write")
    with pytest.raises(StorageUnavailable):
        await itf.refresh(env, task)
    async with db_pool.connection() as conn:
        unfinished = await book.unfinished_corrections(conn, [row])
    assert unfinished[row.id].out_pen == Decimal("0.15")

    await itf.refresh(env, task)

    itf_rows = [row for row in await _rows(db_pool) if row.kind == "itf"]
    assert [(row.out_pen, row.state) for row in itf_rows] == [(Decimal("0.15"), "present")]
    assert (await _cells(env, 8))[4] == Decimal("0.15")
    async with db_pool.connection() as conn:
        cur = await conn.execute(
            "SELECT detail->>'new' FROM k_audit WHERE module = 'expenses' "
            "AND action = 'itf_corrected' ORDER BY id"
        )
        assert await cur.fetchall() == [("0.15",)]
        assert await book.unfinished_corrections(conn, [row]) == {}


async def test_a_correction_landing_unseen_with_the_same_total_is_stored_without_a_write(
    db_pool: Any, env: ExpensesEnv, task: TaskContext
) -> None:
    """R-G41: the unfinished values stand in the sheet; the next pass stores them without writing."""
    _seed(env, 7, "BA", TODAY, "Pago", None, Decimal("2500.00"))
    await _run(env, task)
    row = next(row for row in await _rows(db_pool) if row.kind == "itf")
    await _set_movement(db_pool, Decimal("3500.00"))
    env.sheets.after_write = lambda: env.sheets.fail("read")
    with pytest.raises(StorageUnavailable):
        await itf.refresh(env, task)
    env.sheets.after_write = None
    async with db_pool.connection() as conn:
        unfinished = await book.unfinished_corrections(conn, [row])
    assert (unfinished[row.id].out_pen, unfinished[row.id].sheet_row) == (Decimal("0.15"), 8)
    writes = len(env.sheets.writes)

    await itf.refresh(env, task)

    itf_rows = [row for row in await _rows(db_pool) if row.kind == "itf"]
    assert [(row.out_pen, row.state) for row in itf_rows] == [(Decimal("0.15"), "present")]
    assert (await _cells(env, 8))[4] == Decimal("0.15")
    assert len(env.sheets.writes) == writes
    async with db_pool.connection() as conn:
        assert await book.unfinished_corrections(conn, [row]) == {}


async def test_the_owner_sync_takes_an_unseen_itf_correction(
    db_pool: Any, env: ExpensesEnv, task: TaskContext
) -> None:
    """R-G41: the owner sync takes the written values before the retry; nothing is gone or re-added."""
    _seed(env, 7, "BA", TODAY, "Pago", None, Decimal("2500.00"))
    await _run(env, task)
    row = next(row for row in await _rows(db_pool) if row.kind == "itf")
    await _set_movement(db_pool, Decimal("3500.00"))
    env.sheets.after_write = lambda: env.sheets.fail("read")
    with pytest.raises(StorageUnavailable):
        await itf.refresh(env, task)
    env.sheets.after_write = None

    synced = await book_owner.sync_owner_rows(db_pool.connection, env.sheets, env.settings.book, NOW)

    assert (synced.added, synced.gone) == (0, [])
    rows = await _rows(db_pool)
    assert [(r.origin, r.kind, r.state, r.out_pen, r.sheet_row) for r in rows] == [
        ("owner", "expense", "present", Decimal("3500.00"), 7),
        ("bot", "itf", "present", Decimal("0.15"), 8),
    ]
    assert (await _cells(env, 8))[4] == Decimal("0.15")
    async with db_pool.connection() as conn:
        cur = await conn.execute(
            "SELECT detail FROM k_audit WHERE module = 'expenses' AND action = 'itf_corrected' ORDER BY id"
        )
        assert await cur.fetchall() == [
            (
                {
                    "old": "0.10",
                    "new": "0.15",
                    "old_concept": book.ITF_CONCEPT,
                    "new_concept": book.ITF_CONCEPT,
                },
            )
        ]
        assert await book.unfinished_corrections(conn, [row]) == {}

    await _run(env, task)

    itf_rows = [r for r in await _rows(db_pool) if r.kind == "itf"]
    assert [(r.out_pen, r.state) for r in itf_rows] == [(Decimal("0.15"), "present")]
    assert (await _cells(env, 8))[4] == Decimal("0.15")


async def test_the_owner_sync_takes_an_unseen_income_correction(db_pool: Any, env: ExpensesEnv) -> None:
    """R-Q16: the owner sync keeps an income row whose correction landed, with its new values."""
    account = env.settings.accounts[0]
    async with db_pool.connection() as conn:
        row_id = await book.record_income(
            conn,
            book.NewIncome(account, date(2026, 11, 13), Decimal("100.00"), "PEN", "Cliente COT-1"),
            ref="r1",
            actor="luis",
            now=NOW,
        )
        await conn.commit()
    await book.append_pending(db_pool.connection, env.sheets, env.settings.book, NOW)
    corrected = book.NewIncome(account, date(2026, 11, 14), Decimal("250.00"), "PEN", "Cliente COT-2")
    env.sheets.after_write = lambda: env.sheets.fail("read")
    with pytest.raises(StorageUnavailable):
        await book.correct_income(
            db_pool.connection, env.sheets, env.settings.book, row_id, corrected, actor="luis", now=NOW
        )
    env.sheets.after_write = None

    synced = await book_owner.sync_owner_rows(db_pool.connection, env.sheets, env.settings.book, NOW)

    assert (synced.added, synced.gone) == (0, [])
    rows = await _rows(db_pool)
    assert [
        (r.origin, r.kind, r.state, r.sheet_code, r.row_date, r.date_text, r.concept, r.in_pen, r.sheet_row)
        for r in rows
    ] == [
        (
            "bot",
            "income",
            "present",
            "BA",
            date(2026, 11, 14),
            TODAY,
            "Cliente COT-2",
            Decimal("250.00"),
            7,
        )
    ]
    assert await _cells(env, 7) == [
        "BA",
        TODAY,
        "Cliente COT-2",
        Decimal("250.00"),
        None,
        None,
        None,
    ]
    async with db_pool.connection() as conn:
        cur = await conn.execute(
            "SELECT detail FROM k_audit WHERE module = 'expenses' AND action = 'income_corrected'"
        )
        assert await cur.fetchall() == [
            (
                {
                    "old": {
                        "account": "BA",
                        "date": "13/11/2026",
                        "concept": "Cliente COT-1",
                        "pen": "100.00",
                        "usd": None,
                    },
                    "new": {
                        "account": "BA",
                        "date": TODAY,
                        "concept": "Cliente COT-2",
                        "pen": "250.00",
                        "usd": None,
                    },
                },
            )
        ]
        assert await book.unfinished_corrections(conn, rows) == {}


async def test_a_pending_itf_row_at_zero_is_not_appended_until_its_total_is_positive(
    db_pool: Any, env: ExpensesEnv
) -> None:
    """R-G41: a never-written ITF row at 0.00 stays pending; once its total is positive it is appended."""
    account = env.settings.accounts[0]
    async with db_pool.connection() as conn:
        await book.record_itf(
            conn, account, date(2026, 11, 14), Decimal("0.10"), NOW, concept=book.ITF_CONCEPT
        )
        await conn.commit()
    row = next(row for row in await _rows(db_pool) if row.kind == "itf")
    await book.correct_itf(
        db_pool.connection,
        env.sheets,
        env.settings.book,
        row.id,
        Decimal("0.00"),
        concept=book.ITF_CONCEPT,
        now=NOW,
    )
    await book.append_pending(db_pool.connection, env.sheets, env.settings.book, NOW)

    itf_rows = [row for row in await _rows(db_pool) if row.kind == "itf"]
    assert [(row.out_pen, row.state, row.sheet_row) for row in itf_rows] == [
        (Decimal("0.00"), "pending", None)
    ]
    assert not any(await _cells(env, 7))

    await book.correct_itf(
        db_pool.connection,
        env.sheets,
        env.settings.book,
        row.id,
        Decimal("0.10"),
        concept=book.ITF_CONCEPT,
        now=NOW,
    )
    await book.append_pending(db_pool.connection, env.sheets, env.settings.book, NOW)

    itf_rows = [row for row in await _rows(db_pool) if row.kind == "itf"]
    assert [(row.out_pen, row.state, row.sheet_row) for row in itf_rows] == [(Decimal("0.10"), "present", 7)]
    assert (await _cells(env, 7))[4] == Decimal("0.10")


async def test_the_owner_sync_keeps_an_itf_row_whose_write_never_landed(
    db_pool: Any, env: ExpensesEnv, task: TaskContext
) -> None:
    """R-G41: the write never landed; the owner sync keeps the row's old values and it stays present."""
    _seed(env, 7, "BA", TODAY, "Pago", None, Decimal("2500.00"))
    await _run(env, task)
    row = next(row for row in await _rows(db_pool) if row.kind == "itf")
    await _set_movement(db_pool, Decimal("3500.00"))
    env.sheets.fail("write")
    with pytest.raises(StorageUnavailable):
        await itf.refresh(env, task)

    synced = await book_owner.sync_owner_rows(db_pool.connection, env.sheets, env.settings.book, NOW)

    assert (synced.added, synced.gone) == (0, [])
    itf_rows = [r for r in await _rows(db_pool) if r.kind == "itf"]
    assert [(r.out_pen, r.state, r.sheet_row) for r in itf_rows] == [(Decimal("0.10"), "present", 8)]
    assert (await _cells(env, 8))[4] == Decimal("0.10")
    async with db_pool.connection() as conn:
        assert await book.unfinished_corrections(conn, [row]) == {}


async def test_a_retry_with_own_values_beside_an_owner_line_of_unfinished_values_writes_nothing(
    db_pool: Any, env: ExpensesEnv, task: TaskContext
) -> None:
    """R-G41: own values on a moved row beside an owner line of unfinished values are ambiguous."""
    _seed(env, 7, "BA", TODAY, "Pago", None, Decimal("2500.00"))
    await _run(env, task)
    await _set_movement(db_pool, Decimal("3500.00"))
    env.sheets.fail("write")
    with pytest.raises(StorageUnavailable):
        await itf.refresh(env, task)
    await _set_movement(db_pool, Decimal("4500.00"))
    _insert_above(env, 8, ["BA", "13/11/2026", "Otro", None, Decimal("100.00"), None, None])
    owner_values = ["BA", TODAY, book.ITF_CONCEPT, None, Decimal("0.15"), None, None]
    _seed(env, 10, *owner_values)
    writes = len(env.sheets.writes)

    await itf.refresh(env, task)

    assert len(env.sheets.writes) == writes
    itf_rows = [r for r in await _rows(db_pool) if r.kind == "itf"]
    assert [(r.out_pen, r.state, r.sheet_row) for r in itf_rows] == [(Decimal("0.10"), "present", 8)]
    assert await _cells(env, 8) == ["BA", "13/11/2026", "Otro", None, Decimal("100.00"), None, None]
    assert (await _cells(env, 9))[4] == Decimal("0.10")
    assert await _cells(env, 10) == owner_values


async def test_a_landed_unread_correction_beside_an_owner_line_of_old_values_writes_nothing(
    db_pool: Any, env: ExpensesEnv, task: TaskContext
) -> None:
    """R-G41: a landed unread correction beside an owner line of old values stays put everywhere."""
    _seed(env, 7, "BA", TODAY, "Pago", None, Decimal("2500.00"))
    await _run(env, task)
    row = next(r for r in await _rows(db_pool) if r.kind == "itf")
    await _set_movement(db_pool, Decimal("3500.00"))
    env.sheets.after_write = lambda: env.sheets.fail("read")
    with pytest.raises(StorageUnavailable):
        await itf.refresh(env, task)
    env.sheets.after_write = None
    _insert_above(env, 8, ["BA", "13/11/2026", "Otro", None, Decimal("100.00"), None, None])
    old_values = ["BA", TODAY, book.ITF_CONCEPT, None, Decimal("0.10"), None, None]
    _seed(env, 10, *old_values)
    writes = len(env.sheets.writes)

    await itf.refresh(env, task)

    assert len(env.sheets.writes) == writes
    assert (await _cells(env, 9))[4] == Decimal("0.15")
    assert await _cells(env, 10) == old_values

    synced = await book_owner.sync_owner_rows(db_pool.connection, env.sheets, env.settings.book, NOW)

    assert synced.gone == []
    bot = next(r for r in await _rows(db_pool) if r.id == row.id)
    assert (bot.out_pen, bot.state, bot.sheet_row) == (Decimal("0.10"), "present", 8)
    assert await _cells(env, 10) == old_values

    await itf.refresh(env, task)

    assert await _cells(env, 10) == old_values


async def test_two_equal_income_rows_after_an_unread_correction_and_a_shift_stay_apart(
    db_pool: Any, env: ExpensesEnv
) -> None:
    """R-G41: two equal bot income rows, the first's correction landed unread, stay on their own lines."""
    account = env.settings.accounts[0]
    income = book.NewIncome(account, date(2026, 11, 14), Decimal("100.00"), "PEN", "Cliente COT-1")
    async with db_pool.connection() as conn:
        first = await book.record_income(conn, income, ref="r1", actor="luis", now=NOW)
        second = await book.record_income(conn, income, ref="r2", actor="luis", now=NOW)
        await conn.commit()
    await book.append_pending(db_pool.connection, env.sheets, env.settings.book, NOW)
    corrected = book.NewIncome(account, date(2026, 11, 14), Decimal("250.00"), "PEN", "Cliente COT-2")
    env.sheets.after_write = lambda: env.sheets.fail("read")
    with pytest.raises(StorageUnavailable):
        await book.correct_income(
            db_pool.connection, env.sheets, env.settings.book, first, corrected, actor="luis", now=NOW
        )
    env.sheets.after_write = None
    _insert_above(env, 7, [])

    synced = await book_owner.sync_owner_rows(db_pool.connection, env.sheets, env.settings.book, NOW)

    assert (synced.added, synced.gone) == (0, [])
    by_id = {r.id: r for r in await _rows(db_pool)}
    assert (by_id[first].in_pen, by_id[first].sheet_row, by_id[first].state) == (
        Decimal("250.00"),
        8,
        "present",
    )
    assert (by_id[second].in_pen, by_id[second].sheet_row, by_id[second].state) == (
        Decimal("100.00"),
        9,
        "present",
    )
    assert (await _cells(env, 8))[3] == Decimal("250.00")
    assert (await _cells(env, 9))[3] == Decimal("100.00")


@pytest.mark.parametrize("payment", [Decimal("2500.00"), Decimal("3500.00")])
async def test_a_landed_unread_itf_confirmation_is_not_overwritten_by_the_pass(
    db_pool: Any, env: ExpensesEnv, task: TaskContext, payment: Decimal
) -> None:
    """R-G41: the pass leaves a landed unread confirmation alone, even when the day's total changes."""
    _seed(env, 7, "BA", TODAY, "Pago", None, Decimal("2500.00"))
    await _run(env, task)
    row = next(r for r in await _rows(db_pool) if r.kind == "itf")
    env.sheets.after_write = lambda: env.sheets.fail("read")
    with pytest.raises(StorageUnavailable):
        await book.correct_itf(
            db_pool.connection,
            env.sheets,
            env.settings.book,
            row.id,
            Decimal("0.10"),
            concept=book.ITF_CONFIRMED,
            now=NOW,
        )
    env.sheets.after_write = None
    assert (await _cells(env, 8))[2] == book.ITF_CONFIRMED
    writes = len(env.sheets.writes)
    await _set_movement(db_pool, payment)

    await itf.refresh(env, task)

    assert len(env.sheets.writes) == writes
    assert (await _cells(env, 8))[2] == book.ITF_CONFIRMED
    assert (await _cells(env, 8))[4] == Decimal("0.10")


async def test_a_correction_whose_unfinished_values_stand_twice_is_ambiguous(
    db_pool: Any, env: ExpensesEnv, task: TaskContext
) -> None:
    """R-G41: unfinished values on two rows with no own values anywhere are ambiguous, never gone."""
    _seed(env, 7, "BA", TODAY, "Pago", None, Decimal("2500.00"))
    await _run(env, task)
    row = next(r for r in await _rows(db_pool) if r.kind == "itf")
    env.sheets.fail("write")
    with pytest.raises(StorageUnavailable):
        await book.correct_itf(
            db_pool.connection,
            env.sheets,
            env.settings.book,
            row.id,
            Decimal("0.15"),
            concept=book.ITF_CONCEPT,
            now=NOW,
        )
    del env.sheets.grid[(env.settings.book.spreadsheet_id, env.settings.book.tab)][8]
    values = ["BA", TODAY, book.ITF_CONCEPT, None, Decimal("0.15"), None, None]
    _seed(env, 9, *values)
    _seed(env, 10, *values)

    outcome = await book.correct_itf(
        db_pool.connection,
        env.sheets,
        env.settings.book,
        row.id,
        Decimal("0.20"),
        concept=book.ITF_CONCEPT,
        now=NOW,
    )

    assert outcome == "ambiguous"
    itf_rows = [r for r in await _rows(db_pool) if r.kind == "itf"]
    assert [(r.out_pen, r.state) for r in itf_rows] == [(Decimal("0.10"), "present")]
    assert await _cells(env, 9) == values
    assert await _cells(env, 10) == values


async def test_the_owner_sync_counts_one_row_of_two_unfinished_lines_as_the_bots(
    db_pool: Any, env: ExpensesEnv, task: TaskContext
) -> None:
    """R-G41: two rows holding the unfinished values count one as the bot's; the row stays unchanged."""
    _seed(env, 7, "BA", TODAY, "Pago", None, Decimal("2500.00"))
    await _run(env, task)
    row = next(r for r in await _rows(db_pool) if r.kind == "itf")
    env.sheets.fail("write")
    with pytest.raises(StorageUnavailable):
        await book.correct_itf(
            db_pool.connection,
            env.sheets,
            env.settings.book,
            row.id,
            Decimal("0.15"),
            concept=book.ITF_CONCEPT,
            now=NOW,
        )
    del env.sheets.grid[(env.settings.book.spreadsheet_id, env.settings.book.tab)][8]
    values = ["BA", TODAY, book.ITF_CONCEPT, None, Decimal("0.15"), None, None]
    _seed(env, 9, *values)
    _seed(env, 10, *values)

    synced = await book_owner.sync_owner_rows(db_pool.connection, env.sheets, env.settings.book, NOW)

    assert (synced.added, synced.gone) == (1, [])
    itf_rows = [r for r in await _rows(db_pool) if r.kind == "itf"]
    assert [(r.out_pen, r.state, r.sheet_row) for r in itf_rows] == [(Decimal("0.10"), "present", 8)]
    assert await _cells(env, 9) == values
    assert await _cells(env, 10) == values

    again = await book_owner.sync_owner_rows(db_pool.connection, env.sheets, env.settings.book, NOW)

    assert (again.added, again.gone) == (0, [])


async def test_a_dropped_correction_makes_a_typed_line_the_owners(
    db_pool: Any, env: ExpensesEnv, task: TaskContext
) -> None:
    """R-G41: own values at the row's place drop its unfinished correction; a typed line is the owner's."""
    _seed(env, 7, "BA", TODAY, "Pago", None, Decimal("2500.00"))
    await _run(env, task)
    row = next(r for r in await _rows(db_pool) if r.kind == "itf")
    await _set_movement(db_pool, Decimal("3500.00"))
    env.sheets.fail("write")
    with pytest.raises(StorageUnavailable):
        await itf.refresh(env, task)

    await book_owner.sync_owner_rows(db_pool.connection, env.sheets, env.settings.book, NOW)

    async with db_pool.connection() as conn:
        assert await book.unfinished_corrections(conn, [row]) == {}
        cur = await conn.execute(
            "SELECT subject FROM k_audit WHERE module = 'expenses' AND action = 'book_row_correction_dropped'"
        )
        assert await cur.fetchall() == [(f"book:{row.id}",)]
    del env.sheets.grid[(env.settings.book.spreadsheet_id, env.settings.book.tab)][8]
    _seed(env, 8, "BA", TODAY, book.ITF_CONCEPT, None, Decimal("0.15"), None, None)

    synced = await book_owner.sync_owner_rows(db_pool.connection, env.sheets, env.settings.book, NOW)

    assert [r.id for r in synced.gone] == [row.id]
    assert synced.added == 1
    rows = await _rows(db_pool)
    bot = next(r for r in rows if r.id == row.id)
    assert (bot.state, bot.out_pen) == ("gone", Decimal("0.10"))
    owners = [r for r in rows if r.origin == "owner" and r.sheet_row == 8]
    assert [(r.concept, r.out_pen, r.state) for r in owners] == [
        (book.ITF_CONCEPT, Decimal("0.15"), "present")
    ]


async def test_correct_amount_closes_the_unfinished_correction(
    db_pool: Any, env: ExpensesEnv, task: TaskContext
) -> None:
    """R-G44, R-G41: an amount correction resolves the row's unfinished correction."""
    _seed(env, 7, "BA", TODAY, "Pago", None, Decimal("2500.00"))
    await _run(env, task)
    row = next(r for r in await _rows(db_pool) if r.kind == "itf")
    env.sheets.fail("write")
    with pytest.raises(StorageUnavailable):
        await book.correct_itf(
            db_pool.connection,
            env.sheets,
            env.settings.book,
            row.id,
            Decimal("0.15"),
            concept=book.ITF_CONCEPT,
            now=NOW,
        )

    outcome = await book_owner.correct_amount(
        db_pool.connection,
        env.sheets,
        env.settings.book,
        AmountCorrection(row.id, "out", "PEN", Decimal("0.15")),
        actor="ana",
        now=NOW,
    )

    assert outcome == "corrected"
    async with db_pool.connection() as conn:
        assert await book.unfinished_corrections(conn, [row]) == {}
        cur = await conn.execute(
            "SELECT subject FROM k_audit WHERE module = 'expenses' AND action = 'amount_corrected'"
        )
        assert await cur.fetchall() == [(f"book:{row.id}",)]


async def test_a_total_returning_to_the_database_amount_rewrites_the_sheet(
    db_pool: Any, env: ExpensesEnv, task: TaskContext
) -> None:
    """R-G41: an unfinished correction is resolved even when the total returns to the stored amount."""
    _seed(env, 7, "BA", TODAY, "Pago", None, Decimal("1000.00"))
    await _run(env, task)
    await _set_movement(db_pool, Decimal("2000.00"))
    env.sheets.after_write = lambda: env.sheets.fail("read")
    with pytest.raises(StorageUnavailable):
        await itf.refresh(env, task)
    env.sheets.after_write = None
    await _set_movement(db_pool, Decimal("1000.00"))

    await itf.refresh(env, task)

    itf_rows = [r for r in await _rows(db_pool) if r.kind == "itf"]
    assert [(r.out_pen, r.state) for r in itf_rows] == [(Decimal("0.05"), "present")]
    assert (await _cells(env, 8))[4] == Decimal("0.05")
    async with db_pool.connection() as conn:
        assert await book.unfinished_corrections(conn, itf_rows) == {}


async def test_a_landed_unread_correction_is_retried_on_the_moved_bot_row(
    db_pool: Any, env: ExpensesEnv, task: TaskContext
) -> None:
    """R-G41: after a line is inserted above, the retry rewrites the moved bot row."""
    _seed(env, 7, "BA", TODAY, "Pago", None, Decimal("2500.00"))
    await _run(env, task)
    await _set_movement(db_pool, Decimal("3500.00"))
    env.sheets.after_write = lambda: env.sheets.fail("read")
    with pytest.raises(StorageUnavailable):
        await itf.refresh(env, task)
    env.sheets.after_write = None
    _insert_above(env, 8, ["BA", "13/11/2026", "Otro", None, Decimal("100.00"), None, None])
    await _set_movement(db_pool, Decimal("4500.00"))

    await itf.refresh(env, task)

    itf_rows = [r for r in await _rows(db_pool) if r.kind == "itf"]
    assert [(r.out_pen, r.state, r.sheet_row) for r in itf_rows] == [(Decimal("0.20"), "present", 9)]
    assert await _cells(env, 8) == ["BA", "13/11/2026", "Otro", None, Decimal("100.00"), None, None]
    assert (await _cells(env, 9))[4] == Decimal("0.20")


async def test_the_owner_sync_takes_a_landed_unread_correction_on_the_moved_bot_row(
    db_pool: Any, env: ExpensesEnv, task: TaskContext
) -> None:
    """R-G41: after a line is inserted above, the owner sync finds the moved row by its unfinished values."""
    _seed(env, 7, "BA", TODAY, "Pago", None, Decimal("2500.00"))
    await _run(env, task)
    row = next(r for r in await _rows(db_pool) if r.kind == "itf")
    await _set_movement(db_pool, Decimal("3500.00"))
    env.sheets.after_write = lambda: env.sheets.fail("read")
    with pytest.raises(StorageUnavailable):
        await itf.refresh(env, task)
    env.sheets.after_write = None
    _insert_above(env, 8, ["BA", "13/11/2026", "Otro", None, Decimal("100.00"), None, None])

    synced = await book_owner.sync_owner_rows(db_pool.connection, env.sheets, env.settings.book, NOW)

    assert (synced.added, synced.gone) == (1, [])
    rows = await _rows(db_pool)
    bot = next(r for r in rows if r.id == row.id)
    assert (bot.out_pen, bot.state, bot.sheet_row) == (Decimal("0.15"), "present", 9)
    owners = [r for r in rows if r.origin == "owner" and r.sheet_row == 8]
    assert [(r.concept, r.out_pen) for r in owners] == [("Otro", Decimal("100.00"))]
    assert (await _cells(env, 9))[4] == Decimal("0.15")
