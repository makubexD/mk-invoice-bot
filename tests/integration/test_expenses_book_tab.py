"""E-D092: moving the book to a new year's tab keeps the rows the bot already holds."""

from decimal import Decimal
from typing import Any

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from integration.catalog_db import clear_catalog
from integration.expenses_db import clear_expenses
from integration.expenses_fakes import FakeSheet
from integration.test_expenses_book_owner import BOOK, NOW, _open_expense, _owner, _rows
from invoicebot.kernel.storage import StorageUnavailable
from invoicebot.modules.expenses import book, book_owner, changes
from invoicebot.modules.expenses.records import InvoiceFile

pytestmark = pytest.mark.asyncio(loop_scope="session")

Pool = AsyncConnectionPool[AsyncConnection[Any]]

NEXT = BOOK.model_copy(update={"tab": "2027"})


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def _clean(db_pool: Pool) -> None:
    async with db_pool.connection() as conn:
        await clear_expenses(conn)
        await clear_catalog(conn)


async def _held(db_pool: Pool, sheet: FakeSheet) -> int:
    """Hold one bot row and one owner row of 2026."""
    _owner(sheet, 7, "ITF")
    expense_id = await _open_expense(db_pool, sheet, append=True)
    await book_owner.sync_owner_rows(db_pool.connection, sheet, BOOK, NOW)
    return expense_id


async def test_an_empty_new_tab_retires_nothing(db_pool: Pool) -> None:
    """E-D092: no row of the old tab is gone."""
    sheet = FakeSheet()
    await _held(db_pool, sheet)

    result = await book_owner.sync_owner_rows(db_pool.connection, sheet, NEXT, NOW)

    assert result.gone == []
    assert [(r.state, r.tab) for r in await _rows(db_pool)] == [("present", "2026"), ("present", "2026")]


async def test_a_row_equal_to_an_old_one_is_recorded(db_pool: Pool) -> None:
    """E-D092, R-G17: the new tab's row gets its own occurrence."""
    sheet = FakeSheet()
    await _held(db_pool, sheet)
    sheet.seed(
        "book-sheet-id", "2027", 7, ["BCP S/", "01/12/2026", "ITF", Decimal("10.00"), None, None, None]
    )

    result = await book_owner.sync_owner_rows(db_pool.connection, sheet, NEXT, NOW)

    assert (result.added, result.gone) == (1, [])
    owners = [r for r in await _rows(db_pool) if r.origin == "owner"]
    assert [(r.tab, r.occurrence) for r in owners] == [("2026", 1), ("2027", 2)]


async def test_a_late_invoice_rewrites_the_old_tab(db_pool: Pool) -> None:
    """E-D092, R-G16: the concept changes where the row is."""
    sheet = FakeSheet()
    expense_id = await _held(db_pool, sheet)
    async with db_pool.connection() as conn:
        invoice = InvoiceFile("factura", "F001-9", Decimal("1200.00"), "PEN", "f1", "Factura_F001-9.pdf")
        await changes.file_invoice(conn, expense_id, invoice, actor="ana", now=NOW)
    written = len(sheet.writes)

    result = await book.rewrite_expense(db_pool.connection, sheet, NEXT, expense_id, NOW)

    assert (len(result.rewritten), result.gone) == (1, [])
    assert [write[:2] for write in sheet.writes[written:]] == [("book-sheet-id", "2026")]


async def test_a_row_deleted_from_the_configured_tab_is_still_retired(db_pool: Pool) -> None:
    """R-G17: keeping the tab does not hide a real deletion."""
    sheet = FakeSheet()
    await _held(db_pool, sheet)
    del sheet.grid[("book-sheet-id", "2026")][7]

    first = await book_owner.sync_owner_rows(db_pool.connection, sheet, BOOK, NOW)
    second = await book_owner.sync_owner_rows(db_pool.connection, sheet, BOOK, NOW)

    assert [r.concept for r in first.gone] == ["ITF"]
    assert second.gone == []


async def test_an_append_cut_short_is_confirmed_in_its_own_tab(db_pool: Pool) -> None:
    """E-D092, R-G15: the row written before the switch is not appended again."""
    sheet = FakeSheet()
    await _open_expense(db_pool, sheet)
    sheet.after_write = lambda: sheet.fail("read")
    with pytest.raises(StorageUnavailable):
        await book.append_pending(db_pool.connection, sheet, BOOK, NOW)
    sheet.after_write = None

    result = await book.append_pending(db_pool.connection, sheet, NEXT, NOW)

    assert (result.written, result.held) == ([], [])
    assert [(r.state, r.tab) for r in await _rows(db_pool)] == [("present", "2026")]
    assert len(sheet.writes) == 1


async def test_an_append_that_never_landed_is_retried_in_its_own_tab(db_pool: Pool) -> None:
    """E-D092, R-G15: the unfinished append goes to the tab it was started in."""
    sheet = FakeSheet()
    await _open_expense(db_pool, sheet)
    sheet.fail("write")
    with pytest.raises(StorageUnavailable):
        await book.append_pending(db_pool.connection, sheet, BOOK, NOW)

    result = await book.append_pending(db_pool.connection, sheet, NEXT, NOW)

    assert result.held == []
    assert [write[:2] for write in sheet.writes] == [("book-sheet-id", "2026")]
    assert [(r.state, r.tab) for r in await _rows(db_pool)] == [("present", "2026")]


async def test_a_new_payment_goes_to_the_new_tab(db_pool: Pool) -> None:
    """E-D092: appends follow the configured book."""
    sheet = FakeSheet()
    await _open_expense(db_pool, sheet)

    await book.append_pending(db_pool.connection, sheet, NEXT, NOW)

    assert [write[:2] for write in sheet.writes] == [("book-sheet-id", "2027")]
    assert [r.tab for r in await _rows(db_pool)] == ["2027"]


async def test_a_row_recorded_without_a_tab_takes_the_configured_one(db_pool: Pool) -> None:
    """E-D092: rows from before the tab was kept belong to the configured book."""
    sheet = FakeSheet()
    await _held(db_pool, sheet)
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE expenses_book_rows SET spreadsheet_id = NULL, tab = NULL")

    result = await book_owner.sync_owner_rows(db_pool.connection, sheet, BOOK, NOW)

    assert (result.added, result.gone) == (0, [])
    assert [(r.state, r.tab) for r in await _rows(db_pool)] == [("present", "2026"), ("present", "2026")]


async def test_a_tab_written_in_another_case_is_the_same_tab(db_pool: Pool) -> None:
    """E-D092, R-G17: Sheets tab names ignore case, so a deletion is still seen."""
    sheet = FakeSheet()
    await _held(db_pool, sheet)
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE expenses_book_rows SET tab = 'gastos'")

    renamed = BOOK.model_copy(update={"tab": "Gastos"})
    result = await book_owner.sync_owner_rows(db_pool.connection, sheet, renamed, NOW)

    assert "ITF" in [r.concept for r in result.gone]
