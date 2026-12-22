"""R-G39, E-D801: with ``old_book_archived`` the bot writes nothing to the old book sheet."""

from collections.abc import Iterator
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
from invoicebot.modules.expenses import book, book_owner, changes, expenses
from invoicebot.modules.expenses.records import BookRow, InvoiceFile, NewExpense, NewPayment
from invoicebot.modules.expenses.settings import Account, BookSettings

pytestmark = pytest.mark.asyncio(loop_scope="session")

Pool = AsyncConnectionPool[AsyncConnection[Any]]

NOW = datetime(2026, 11, 30, 15, 0, tzinfo=UTC)
ACCOUNT = Account(code="BA-PEN", name="Banco A soles", currency="PEN", sheet_code="BCP S/")
BOOK = BookSettings(spreadsheet_id="book-sheet-id", tab="2026", first_row=7)
ARCHIVED = BookSettings(spreadsheet_id="book-sheet-id", tab="2026", first_row=7, old_book_archived=True)
PENDING_CONCEPT = "(01_Grifo Sur) -- FACTURA PENDIENTE"
WITH_INVOICE = "(01_Grifo Sur) -- F001-123"
FIRST_DATA_ROW = 7
LAST_BOT_COLUMN_COUNT = 7


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def _clean(db_pool: Pool) -> None:
    async with db_pool.connection() as conn:
        await clear_expenses(conn)
        await clear_catalog(conn)


@pytest.fixture
def sheet() -> Iterator[FakeSheet]:
    """A book with a header in rows 1 to 6; no write may leave A to G of rows 7 and up."""
    fake = FakeSheet()
    for row in range(1, FIRST_DATA_ROW):
        fake.seed("book-sheet-id", "2026", row, ["header"])
    yield fake
    for _, _, row, first_col, values in fake.writes:
        assert row >= FIRST_DATA_ROW
        assert first_col == "A"
        assert len(values) <= LAST_BOT_COLUMN_COUNT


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


async def _file_invoice(db_pool: Pool, expense_id: int) -> None:
    invoice = InvoiceFile("factura", "F001-123", Decimal("1200.00"), "PEN", "inv1", "Factura_F001-123.pdf")
    async with db_pool.connection() as conn:
        await changes.file_invoice(conn, expense_id, invoice, actor="ana", now=NOW)


async def _rows(db_pool: Pool) -> list[BookRow]:
    async with db_pool.connection() as conn, conn.cursor(row_factory=class_row(BookRow)) as cur:
        await cur.execute("SELECT * FROM expenses_book_rows ORDER BY id")
        return await cur.fetchall()


async def _append(db_pool: Pool, sheet: FakeSheet, settings: BookSettings) -> book.AppendResult:
    return await book.append_pending(db_pool.connection, sheet, settings, NOW)


async def _rewrite(
    db_pool: Pool, sheet: FakeSheet, settings: BookSettings, expense_id: int
) -> book.RewriteResult:
    return await book.rewrite_expense(db_pool.connection, sheet, settings, expense_id, NOW)


async def test_archived_append_marks_the_row_present_without_writing(db_pool: Pool, sheet: FakeSheet) -> None:
    """R-G39, E-D801: a pending bot row becomes present with no sheet_row and the sheet is untouched."""
    await _open(db_pool)
    result = await _append(db_pool, sheet, ARCHIVED)
    assert result == book.AppendResult([], stopped=False, held=[])
    assert sheet.writes == []
    (row,) = await _rows(db_pool)
    assert (row.state, row.sheet_row, row.concept, row.synced_at) == (
        "present",
        None,
        PENDING_CONCEPT,
        NOW,
    )


async def test_archived_rewrite_updates_the_concept_only_in_the_database(
    db_pool: Pool, sheet: FakeSheet
) -> None:
    """E-D801: a concept change after the row was present updates the row in the database, not the sheet."""
    expense_id = await _open(db_pool)
    assert (await _append(db_pool, sheet, BOOK)).written == [FIRST_DATA_ROW]
    sheet.writes.clear()
    await _file_invoice(db_pool, expense_id)
    result = await _rewrite(db_pool, sheet, ARCHIVED, expense_id)
    assert result == book.RewriteResult([], [], [])
    assert sheet.writes == []
    (row,) = await _rows(db_pool)
    assert (row.state, row.concept, row.synced_at) == ("present", WITH_INVOICE, NOW)


async def test_archived_rewrite_at_returns_false_and_writes_nothing(db_pool: Pool, sheet: FakeSheet) -> None:
    """E-D801: the owner's pick is refused without reading or writing the sheet."""
    await _open(db_pool)
    assert (await _append(db_pool, sheet, BOOK)).written == [FIRST_DATA_ROW]
    sheet.writes.clear()
    (row,) = await _rows(db_pool)
    assert not await book.rewrite_at(db_pool.connection, sheet, ARCHIVED, row.id, FIRST_DATA_ROW, NOW)
    assert sheet.writes == []


async def test_not_archived_append_still_writes_row_7(db_pool: Pool, sheet: FakeSheet) -> None:
    """R-G39: with the flag off, append writes the row to row 7 exactly as before."""
    await _open(db_pool)
    result = await _append(db_pool, sheet, BOOK)
    assert result == book.AppendResult([FIRST_DATA_ROW], stopped=False)
    assert sheet.writes == [
        (
            "book-sheet-id",
            "2026",
            FIRST_DATA_ROW,
            "A",
            ("BCP S/", "14/11/2026", PENDING_CONCEPT, None, Decimal("1200.00"), None, None),
        )
    ]
    (row,) = await _rows(db_pool)
    assert (row.state, row.sheet_row, row.synced_at) == ("present", FIRST_DATA_ROW, NOW)


async def test_archived_correct_income_updates_the_database_row_only(db_pool: Pool, sheet: FakeSheet) -> None:
    """R-G39, E-D801: archived correct_income on a present row changes the database and writes no cell."""
    async with db_pool.connection() as conn:
        row_id = await book.record_income(
            conn,
            book.NewIncome(ACCOUNT, date(2026, 11, 14), Decimal("100.00"), "PEN", "Cliente COT-1"),
            ref="r1",
            actor="bot",
            now=NOW,
        )
    assert (await _append(db_pool, sheet, BOOK)).written == [FIRST_DATA_ROW]
    sheet.writes.clear()
    new = book.NewIncome(ACCOUNT, date(2026, 11, 14), Decimal("250.00"), "PEN", "Cliente COT-2")
    outcome = await book.correct_income(
        db_pool.connection, sheet, ARCHIVED, row_id, new, actor="bot", now=NOW
    )
    assert outcome == "corrected"
    assert sheet.writes == []
    (row,) = await _rows(db_pool)
    assert (row.in_pen, row.concept, row.synced_at) == (Decimal("250.00"), "Cliente COT-2", NOW)


async def test_archived_correct_amount_changes_the_database_amount_only(
    db_pool: Pool, sheet: FakeSheet
) -> None:
    """R-G39, E-D801: archived correct_amount on a present bot row writes the database, not the sheet."""
    await _open(db_pool)
    assert (await _append(db_pool, sheet, BOOK)).written == [FIRST_DATA_ROW]
    (row,) = await _rows(db_pool)
    sheet.writes.clear()
    fix = book_owner.AmountCorrection(row.id, "out", "PEN", Decimal("1100.00"))
    outcome = await book_owner.correct_amount(db_pool.connection, sheet, ARCHIVED, fix, actor="ana", now=NOW)
    assert outcome == "corrected"
    assert sheet.writes == []
    (stored,) = await _rows(db_pool)
    assert (stored.out_pen, stored.in_pen, stored.synced_at) == (Decimal("1100.00"), None, NOW)


async def test_archived_sync_owner_rows_reads_nothing_and_adds_nothing(
    db_pool: Pool, sheet: FakeSheet
) -> None:
    """R-G39, E-D803: archived sync_owner_rows returns right away and adds no owner row."""
    sheet.seed(
        "book-sheet-id",
        "2026",
        FIRST_DATA_ROW,
        ["BCP S/", "01/12/2026", "ITF", Decimal("10.00"), None, None, None],
    )
    result = await book_owner.sync_owner_rows(db_pool.connection, sheet, ARCHIVED, NOW)
    assert result == book_owner.OwnerSync(0, [], skipped=False)
    assert await _rows(db_pool) == []


async def test_not_archived_sync_owner_rows_still_reads_the_sheet(db_pool: Pool, sheet: FakeSheet) -> None:
    """R-G39: with the flag off, sync_owner_rows still reads the sheet and records its owner row."""
    sheet.seed(
        "book-sheet-id",
        "2026",
        FIRST_DATA_ROW,
        ["BCP S/", "01/12/2026", "ITF", Decimal("10.00"), None, None, None],
    )
    result = await book_owner.sync_owner_rows(db_pool.connection, sheet, BOOK, NOW)
    assert (result.added, result.skipped) == (1, False)
    assert [(r.origin, r.sheet_row) for r in await _rows(db_pool)] == [("owner", FIRST_DATA_ROW)]
