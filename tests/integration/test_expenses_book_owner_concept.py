"""R-G73, E-D865: write one owner row's concept, on the sheet and in the database, keeping its row."""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg.rows import class_row
from psycopg_pool import AsyncConnectionPool

from integration.catalog_db import clear_catalog
from integration.expenses_db import clear_expenses
from integration.expenses_fakes import FakeSheet
from invoicebot.modules.bank import api as bank_api
from invoicebot.modules.expenses import book_owner
from invoicebot.modules.expenses.book_owner import ConceptCorrection
from invoicebot.modules.expenses.records import BookRow
from invoicebot.modules.expenses.settings import BookSettings

pytestmark = pytest.mark.asyncio(loop_scope="session")

Pool = AsyncConnectionPool[AsyncConnection[Any]]

NOW = datetime(2026, 12, 27, 15, 0, tzinfo=UTC)
BOOK = BookSettings(spreadsheet_id="book-sheet-id", tab="2026", first_row=7)
OLD = "(07_Acme) -- FACTURA PENDIENTE"
NEW = "(07_Acme) -- F001-99"
LINE = ("BA-PEN", 2026, 12, 1)


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def _clean(db_pool: Pool) -> None:
    async with db_pool.connection() as conn:
        await clear_expenses(conn)
        await clear_catalog(conn)


def _owner(sheet: FakeSheet, row: int, concept: str = OLD) -> None:
    sheet.seed(
        "book-sheet-id",
        "2026",
        row,
        ["BCP S/", "05/12/2026", concept, None, "118.00", None, None, None, None, None, None],
    )


async def _sync(db_pool: Pool, sheet: FakeSheet, book: BookSettings = BOOK) -> book_owner.OwnerSync:
    return await book_owner.sync_owner_rows(db_pool.connection, sheet, book, NOW, "owner")


async def _rows(db_pool: Pool) -> list[BookRow]:
    async with db_pool.connection() as conn, conn.cursor(row_factory=class_row(BookRow)) as cur:
        await cur.execute("SELECT * FROM expenses_book_rows ORDER BY id")
        return await cur.fetchall()


async def _correct(
    db_pool: Pool, sheet: FakeSheet, row_id: int, *, sheet_row: int | None = None, book: BookSettings = BOOK
) -> book_owner.ConceptResult:
    fix = ConceptCorrection(row_id, NEW, sheet_row)
    return await book_owner.correct_concept(db_pool.connection, sheet, book, fix, actor="ana", now=NOW)


async def _concept_cell(sheet: FakeSheet, row: int) -> Any:
    return (await sheet.read("book-sheet-id", "2026", row, row, "A", "K"))[0][2]


async def test_a_present_row_is_rewritten_and_rekeyed(db_pool: Pool) -> None:
    """R-G73: the cell, the concept, its parts and the key change; the next sync sees the same row."""
    sheet = FakeSheet()
    _owner(sheet, 7)
    await _sync(db_pool, sheet)
    (row,) = await _rows(db_pool)
    async with db_pool.connection() as conn:
        await conn.execute(
            "INSERT INTO bank_lines (account_code, year, month, nn, day, description, direction, amount) "
            "VALUES ('BA-PEN', 2026, 12, 1, %s, 'pago', 'out', 118.00)",
            (date(2026, 12, 5),),
        )
        assert await bank_api.link_line(conn, LINE, row.id)

    assert (await _correct(db_pool, sheet, row.id)).status == "corrected"

    assert await _concept_cell(sheet, 7) == NEW
    (after,) = await _rows(db_pool)
    assert (after.id, after.concept, after.parsed_nn, after.parsed_name, after.parsed_doc) == (
        row.id, NEW, 7, "Acme", "F001-99",
    )  # fmt: skip
    assert after.idem_key != row.idem_key
    again = await _sync(db_pool, sheet)
    assert (again.added, again.gone) == (0, [])
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT book_row_id FROM bank_lines WHERE nn = 1")
        assert await cur.fetchall() == [(row.id,)]


async def test_a_gone_row_is_not_found(db_pool: Pool) -> None:
    """R-G73: a row that left the book is not rewritten."""
    sheet = FakeSheet()
    _owner(sheet, 7)
    await _sync(db_pool, sheet)
    (row,) = await _rows(db_pool)
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE expenses_book_rows SET state = 'gone' WHERE id = %s", (row.id,))

    assert (await _correct(db_pool, sheet, row.id)).status == "not_found"
    assert await _concept_cell(sheet, 7) == OLD


async def test_identical_rows_ask_which_and_a_pick_corrects_it(db_pool: Pool) -> None:
    """R-G73: with no place remembered, two identical rows are ambiguous; the picked one is written."""
    sheet = FakeSheet()
    _owner(sheet, 7)
    _owner(sheet, 8)
    await _sync(db_pool, sheet)
    first = (await _rows(db_pool))[0]
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE expenses_book_rows SET sheet_row = NULL WHERE id = %s", (first.id,))

    asked = await _correct(db_pool, sheet, first.id)

    assert (asked.status, asked.candidates) == ("ambiguous", (7, 8))
    assert (await _correct(db_pool, sheet, first.id, sheet_row=8)).status == "corrected"
    assert (await _concept_cell(sheet, 7), await _concept_cell(sheet, 8)) == (OLD, NEW)


async def test_a_concept_already_on_the_sheet_is_not_written_again(db_pool: Pool) -> None:
    """R-G73: a retry after the cell was written only updates the database."""
    sheet = FakeSheet()
    _owner(sheet, 7)
    await _sync(db_pool, sheet)
    (row,) = await _rows(db_pool)
    _owner(sheet, 7, NEW)
    sheet.writes.clear()

    assert (await _correct(db_pool, sheet, row.id)).status == "corrected"

    assert sheet.writes == []
    assert (await _rows(db_pool))[0].concept == NEW
    assert (await _sync(db_pool, sheet)).added == 0


async def test_an_archived_old_book_changes_only_the_database(db_pool: Pool) -> None:
    """R-G39, E-D801: with the old book archived nothing is written to the sheet."""
    sheet = FakeSheet()
    _owner(sheet, 7)
    await _sync(db_pool, sheet)
    (row,) = await _rows(db_pool)
    sheet.writes.clear()

    result = await _correct(
        db_pool,
        sheet,
        row.id,
        book=BookSettings(spreadsheet_id="book-sheet-id", tab="2026", first_row=7, old_book_archived=True),
    )

    assert result.status == "corrected"
    assert sheet.writes == []
    assert (await _rows(db_pool))[0].concept == NEW
