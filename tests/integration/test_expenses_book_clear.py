"""R-G16: a present bot row is rewritten to its expense's concept only where it is uniquely found."""

from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg.rows import class_row
from psycopg_pool import AsyncConnectionPool

from integration.catalog_db import clear_catalog
from integration.expenses_db import add_party, category_id, clear_expenses
from integration.expenses_fakes import FakeSheet
from invoicebot.kernel.storage import StorageUnavailable
from invoicebot.modules.expenses import book, changes, expenses
from invoicebot.modules.expenses.records import BookRow, InvoiceFile, NewExpense, NewPayment
from invoicebot.modules.expenses.settings import Account, BookSettings

pytestmark = pytest.mark.asyncio(loop_scope="session")

Pool = AsyncConnectionPool[AsyncConnection[Any]]

NOW = datetime(2026, 11, 30, 15, 0, tzinfo=UTC)
ACCOUNT = Account(code="BA-PEN", name="Banco A soles", currency="PEN", sheet_code="BCP S/")
BOOK = BookSettings(spreadsheet_id="book-sheet-id", tab="2026", first_row=7)
PENDING = "(14_Grifo Sur) -- FACTURA PENDIENTE"
WITH_INVOICE = "(14_Grifo Sur) -- F001-123"
BOT_ROW = 24
FIRST_NN_BEFORE_THE_EXPENSE = 13


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def _clean(db_pool: Pool) -> None:
    async with db_pool.connection() as conn:
        await clear_expenses(conn)
        await clear_catalog(conn)


def _grid(sheet: FakeSheet) -> dict[int, list[Any]]:
    return sheet.grid[("book-sheet-id", "2026")]


async def _present_expense(db_pool: Pool, sheet: FakeSheet) -> int:
    """Open G-2026-11-14, append its row at row 24, and forget that write; return the expense id."""
    for row in range(1, BOT_ROW):
        sheet.seed(
            "book-sheet-id", "2026", row, ["owner", f"{row}/11/2026", f"concept {row}", None, Decimal(row)]
        )
    async with db_pool.connection() as conn:
        party_id = await add_party(conn, "Grifo Sur")
        new = NewExpense(
            year=2026,
            month=11,
            folder_nns=frozenset(range(1, FIRST_NN_BEFORE_THE_EXPENSE + 1)),
            party_id=party_id,
            short_name="Grifo Sur",
            category_id=await category_id(conn, "Combustible"),
            invoice_expected=True,
            payment=NewPayment(Decimal("1200.00"), "PEN", date(2026, 11, 14), ACCOUNT, None),
        )
        expense_id = (await expenses.open_expense(conn, new, actor="ana", now=NOW)).id
    assert (await book.append_pending(db_pool.connection, sheet, BOOK, NOW)).written == [BOT_ROW]
    sheet.writes.clear()
    return expense_id


async def _file_invoice(db_pool: Pool, expense_id: int) -> None:
    invoice = InvoiceFile("factura", "F001-123", Decimal("1200.00"), "PEN", "inv1", "Factura_F001-123.pdf")
    async with db_pool.connection() as conn:
        await changes.file_invoice(conn, expense_id, invoice, actor="ana", now=NOW)


async def _row(db_pool: Pool) -> BookRow:
    async with db_pool.connection() as conn, conn.cursor(row_factory=class_row(BookRow)) as cur:
        await cur.execute("SELECT * FROM expenses_book_rows")
        return (await cur.fetchall())[0]


async def _rewrites(db_pool: Pool) -> list[dict[str, Any]]:
    async with db_pool.connection() as conn:
        cur = await conn.execute(
            "SELECT detail FROM k_audit "
            "WHERE module = 'expenses' AND action = 'book_row_rewritten' ORDER BY id"
        )
        return [found[0] for found in await cur.fetchall()]


async def _rewrite(db_pool: Pool, sheet: FakeSheet, expense_id: int) -> book.RewriteResult:
    return await book.rewrite_expense(db_pool.connection, sheet, BOOK, expense_id, NOW)


def _insert_above(sheet: FakeSheet, row: int) -> None:
    """The owner inserts an empty-looking owner row at ``row``: everything from it down moves one down."""
    grid = _grid(sheet)
    for number in sorted((n for n in grid if n >= row), reverse=True):
        grid[number + 1] = grid.pop(number)
    sheet.seed("book-sheet-id", "2026", row, ["owner", "01/12/2026", "inserted"])


async def test_rewrite_changes_only_column_c_of_the_row(db_pool: Pool) -> None:
    """R-G16: the invoice arrives; C24 is written and the concept and audit record the change."""
    sheet = FakeSheet()
    expense_id = await _present_expense(db_pool, sheet)
    await _file_invoice(db_pool, expense_id)
    before = len(await _rewrites(db_pool))
    result = await _rewrite(db_pool, sheet, expense_id)
    assert result.rewritten == [BOT_ROW]
    assert sheet.writes == [("book-sheet-id", "2026", BOT_ROW, "C", (WITH_INVOICE,))]
    row = await _row(db_pool)
    assert (row.concept, row.state, row.synced_at) == (WITH_INVOICE, "present", NOW)
    assert (await _rewrites(db_pool))[before:] == [{"old": PENDING, "new": WITH_INVOICE, "row": BOT_ROW}]


async def test_rewrite_follows_a_row_the_owner_inserted_above(db_pool: Pool) -> None:
    """R-G16: the bot's row moved to 25; it is found and C25 written."""
    sheet = FakeSheet()
    expense_id = await _present_expense(db_pool, sheet)
    await _file_invoice(db_pool, expense_id)
    _insert_above(sheet, BOT_ROW)
    await _rewrite(db_pool, sheet, expense_id)
    assert [(w[2], w[3]) for w in sheet.writes] == [(25, "C")]
    assert (await _row(db_pool)).sheet_row == 25


async def test_rewrite_reports_a_deleted_row_once(db_pool: Pool) -> None:
    """R-G16: a row gone from the sheet becomes gone once, with nothing written."""
    sheet = FakeSheet()
    expense_id = await _present_expense(db_pool, sheet)
    await _file_invoice(db_pool, expense_id)
    del _grid(sheet)[BOT_ROW]
    first = await _rewrite(db_pool, sheet, expense_id)
    assert [row.id for row in first.gone] == [(await _row(db_pool)).id]
    assert (await _row(db_pool)).state == "gone"
    assert not sheet.writes
    second = await _rewrite(db_pool, sheet, expense_id)
    assert second == book.RewriteResult([], [], [])


async def test_rewrite_leaves_duplicates_to_the_owner(db_pool: Pool) -> None:
    """R-G16: two matches are reported; the owner's pick is rewritten, a pick that differs is refused."""
    sheet = FakeSheet()
    expense_id = await _present_expense(db_pool, sheet)
    await _file_invoice(db_pool, expense_id)
    cells = list(_grid(sheet)[BOT_ROW])
    _grid(sheet)[BOT_ROW] = ["owner", "01/12/2026", "changed"]
    sheet.seed("book-sheet-id", "2026", 25, cells)
    sheet.seed("book-sheet-id", "2026", 30, cells)
    sheet.seed("book-sheet-id", "2026", 31, ["owner", "01/12/2026", "other"])
    result = await _rewrite(db_pool, sheet, expense_id)
    row = await _row(db_pool)
    assert [(found.id, rows) for found, rows in result.ambiguous] == [(row.id, [25, 30])]
    assert not sheet.writes
    assert await book.rewrite_at(db_pool.connection, sheet, BOOK, row.id, 30, NOW)
    assert [(w[2], w[3]) for w in sheet.writes] == [(30, "C")]
    assert not await book.rewrite_at(db_pool.connection, sheet, BOOK, row.id, 31, NOW)
    assert len(sheet.writes) == 1


async def test_rewrite_after_a_crash_following_the_write_finds_the_target(db_pool: Pool) -> None:
    """R-G16: C24 already holds the target; the concept is updated without a second write."""
    sheet = FakeSheet()
    expense_id = await _present_expense(db_pool, sheet)
    await _file_invoice(db_pool, expense_id)
    sheet.after_write = lambda: sheet.fail("read")
    with pytest.raises(StorageUnavailable):
        await _rewrite(db_pool, sheet, expense_id)
    sheet.after_write = None
    assert (await _row(db_pool)).concept == PENDING
    result = await _rewrite(db_pool, sheet, expense_id)
    assert (result.rewritten, result.gone) == ([BOT_ROW], [])
    assert (await _row(db_pool)).concept == WITH_INVOICE
    assert len(sheet.writes) == 1


async def test_rewrite_after_a_crash_and_an_inserted_row_finds_the_moved_row(db_pool: Pool) -> None:
    """R-G16: the target is found at row 25 by the full search: no write, not gone."""
    sheet = FakeSheet()
    expense_id = await _present_expense(db_pool, sheet)
    await _file_invoice(db_pool, expense_id)
    sheet.after_write = lambda: sheet.fail("read")
    with pytest.raises(StorageUnavailable):
        await _rewrite(db_pool, sheet, expense_id)
    sheet.after_write = None
    _insert_above(sheet, BOT_ROW)
    result = await _rewrite(db_pool, sheet, expense_id)
    assert (result.rewritten, result.gone) == ([25], [])
    assert (await _row(db_pool)).sheet_row == 25
    assert len(sheet.writes) == 1


async def test_rewrite_retries_after_a_failed_write(db_pool: Pool) -> None:
    """R-G16: a failing write is re-raised, the row keeps its old concept, the next run writes it."""
    sheet = FakeSheet()
    expense_id = await _present_expense(db_pool, sheet)
    await _file_invoice(db_pool, expense_id)
    sheet.fail("write")
    with pytest.raises(StorageUnavailable):
        await _rewrite(db_pool, sheet, expense_id)
    row = await _row(db_pool)
    assert (row.state, row.concept) == ("present", PENDING)
    assert (await _rewrite(db_pool, sheet, expense_id)).rewritten == [BOT_ROW]


async def test_rewrite_writes_the_no_invoice_concept(db_pool: Pool) -> None:
    """R-G16: marking the expense without an invoice rewrites C to SIN FACTURA."""
    sheet = FakeSheet()
    expense_id = await _present_expense(db_pool, sheet)
    async with db_pool.connection() as conn:
        await changes.mark_no_invoice(conn, expense_id, actor="ana", now=NOW)
    await _rewrite(db_pool, sheet, expense_id)
    assert sheet.writes == [("book-sheet-id", "2026", BOT_ROW, "C", ("(14_Grifo Sur) -- SIN FACTURA",))]


async def test_rewrite_of_a_row_that_already_matches_does_not_call_the_sheet(db_pool: Pool) -> None:
    """R-G16: nothing differs, so nothing is read."""
    sheet = FakeSheet()
    expense_id = await _present_expense(db_pool, sheet)
    sheet.fail("read")
    assert await _rewrite(db_pool, sheet, expense_id) == book.RewriteResult([], [], [])


async def test_rewrite_does_not_touch_a_pending_row(db_pool: Pool) -> None:
    """R-G16: a row not yet appended is Step 15's; the rewrite makes no sheet call for it."""
    sheet = FakeSheet()
    await _present_expense(db_pool, sheet)
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE expenses_book_rows SET state = 'pending', sheet_row = NULL")
        cur = await conn.execute("SELECT id FROM expenses_expenses")
        found = await cur.fetchone()
    assert found is not None
    sheet.fail("read")
    assert await _rewrite(db_pool, sheet, int(found[0])) == book.RewriteResult([], [], [])
    assert (await _row(db_pool)).state == "pending"


async def test_rewrite_leaves_the_concept_when_the_read_back_differs(db_pool: Pool) -> None:
    """R-G16: a write that does not read back as the target updates nothing and is not gone."""
    sheet = FakeSheet()
    expense_id = await _present_expense(db_pool, sheet)
    await _file_invoice(db_pool, expense_id)
    before = len(await _rewrites(db_pool))
    sheet.after_write = lambda: _grid(sheet)[BOT_ROW].__setitem__(2, "owner typed")
    result = await _rewrite(db_pool, sheet, expense_id)
    assert result == book.RewriteResult([], [], [])
    row = await _row(db_pool)
    assert (row.state, row.concept) == ("present", PENDING)
    assert len(await _rewrites(db_pool)) == before
