"""Edge review 7b: the owner's pick of a sheet row cannot name a heading row (R-G16, D12)."""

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
from invoicebot.modules.expenses import book, changes, expenses
from invoicebot.modules.expenses.records import BookRow, InvoiceFile, NewExpense, NewPayment
from invoicebot.modules.expenses.settings import Account, BookSettings

pytestmark = pytest.mark.asyncio(loop_scope="session")

Pool = AsyncConnectionPool[AsyncConnection[Any]]

NOW = datetime(2026, 11, 30, 15, 0, tzinfo=UTC)
ACCOUNT = Account(code="BA-PEN", name="Banco A soles", currency="PEN", sheet_code="BCP S/")
BOOK = BookSettings(spreadsheet_id="book-sheet-id", tab="2026", first_row=7)
BOT_ROW = 24
HEADING_ROW = 3


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def _clean(db_pool: Pool) -> None:
    async with db_pool.connection() as conn:
        await clear_expenses(conn)
        await clear_catalog(conn)


async def test_a_pick_above_the_first_book_row_is_refused(db_pool: Pool) -> None:
    """R-G16: a row above ``first_row`` that looks like the bot's row is never rewritten."""
    sheet = FakeSheet()
    for row in range(7, BOT_ROW):
        sheet.seed("book-sheet-id", "2026", row, ["owner", f"{row}/11/2026", f"c {row}", None, Decimal(row)])
    async with db_pool.connection() as conn:
        party_id = await add_party(conn, "Grifo Sur")
        new = NewExpense(
            year=2026,
            month=11,
            folder_nns=frozenset(range(1, 14)),
            party_id=party_id,
            short_name="Grifo Sur",
            category_id=await category_id(conn, "Combustible"),
            invoice_expected=True,
            payment=NewPayment(Decimal("1200.00"), "PEN", date(2026, 11, 14), ACCOUNT, None),
        )
        expense_id = (await expenses.open_expense(conn, new, actor="ana", now=NOW)).id
    assert (await book.append_pending(db_pool.connection, sheet, BOOK, NOW)).written == [BOT_ROW]
    cells = list(sheet.grid[("book-sheet-id", "2026")][BOT_ROW])
    sheet.seed("book-sheet-id", "2026", HEADING_ROW, cells)
    invoice = InvoiceFile("factura", "F001-123", Decimal("1200.00"), "PEN", "inv1", "Factura_F001-123.pdf")
    async with db_pool.connection() as conn:
        await changes.file_invoice(conn, expense_id, invoice, actor="ana", now=NOW)
        async with conn.cursor(row_factory=class_row(BookRow)) as cur:
            await cur.execute("SELECT * FROM expenses_book_rows")
            row = (await cur.fetchall())[0]
    sheet.writes.clear()
    assert not await book.rewrite_at(db_pool.connection, sheet, BOOK, row.id, HEADING_ROW, NOW)
    assert not sheet.writes
