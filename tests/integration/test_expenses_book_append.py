"""R-G15: the bot's rows are appended to the owner's book once, to columns A to G of rows past row 6."""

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
from invoicebot.kernel.advisory import BOOK_FILING_LOCK, BookLocked, hold
from invoicebot.kernel.storage import StorageUnavailable
from invoicebot.modules.expenses import book, changes, expenses
from invoicebot.modules.expenses.records import (
    BookRow,
    InvoiceFile,
    NewExpense,
    NewPayment,
)
from invoicebot.modules.expenses.settings import Account, BookSettings

pytestmark = pytest.mark.asyncio(loop_scope="session")

Pool = AsyncConnectionPool[AsyncConnection[Any]]

NOW = datetime(2026, 11, 30, 15, 0, tzinfo=UTC)
ACCOUNT = Account(code="BA-PEN", name="Banco A soles", currency="PEN", sheet_code="BCP S/")
BOOK = BookSettings(spreadsheet_id="book-sheet-id", tab="2026", first_row=7)
PENDING_CONCEPT = "(01_Grifo Sur) -- FACTURA PENDIENTE"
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


async def _set_sheet_row(db_pool: Pool, row_id: int, sheet_row: int) -> None:
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE expenses_book_rows SET sheet_row = %s WHERE id = %s", (sheet_row, row_id))


async def _audits(db_pool: Pool) -> int:
    async with db_pool.connection() as conn:
        cur = await conn.execute(
            "SELECT COUNT(*) FROM k_audit WHERE module = 'expenses' AND action = 'book_row_written'"
        )
        found = await cur.fetchone()
        return int(found[0]) if found else 0


async def _append(db_pool: Pool, sheet: FakeSheet) -> book.AppendResult:
    return await book.append_pending(db_pool.connection, sheet, BOOK, NOW)


def _fill(sheet: FakeSheet, first: int, last: int) -> None:
    for row in range(first, last + 1):
        sheet.seed(
            "book-sheet-id", "2026", row, ["owner", f"{row}/11/2026", f"concept {row}", None, Decimal(row)]
        )


def _cells(sheet: FakeSheet, row: int) -> list[Any]:
    return sheet.grid[("book-sheet-id", "2026")][row]


async def test_append_to_an_empty_tab_writes_row_7(db_pool: Pool, sheet: FakeSheet) -> None:
    """R-G15: the first bot row goes to row 7 as seven cells and is marked present."""
    await _open(db_pool)
    audits_before = await _audits(db_pool)
    result = await _append(db_pool, sheet)
    assert result == book.AppendResult([7], stopped=False)
    assert sheet.writes == [
        (
            "book-sheet-id",
            "2026",
            7,
            "A",
            ("BCP S/", "14/11/2026", PENDING_CONCEPT, None, Decimal("1200.00"), None, None),
        )
    ]
    (row,) = await _rows(db_pool)
    assert (row.state, row.sheet_row, row.synced_at) == ("present", 7, NOW)
    assert await _audits(db_pool) - audits_before == 1


async def test_append_goes_past_the_last_row_with_anything_in_a_to_k(db_pool: Pool, sheet: FakeSheet) -> None:
    """R-G15: row 23 holding only column K counts; row 25 holding only column L does not."""
    _fill(sheet, 7, 20)
    sheet.seed("book-sheet-id", "2026", 23, [None] * 10 + ["note"])
    sheet.seed("book-sheet-id", "2026", 25, [None] * 11 + ["note"])
    await _open(db_pool)
    assert (await _append(db_pool, sheet)).written == [24]


async def test_append_ignores_an_equal_owner_row(db_pool: Pool, sheet: FakeSheet) -> None:
    """R-G15: an owner row equal to the pending row never counts as the bot's."""
    _fill(sheet, 7, 23)
    expense_id = await _open(db_pool)
    (pending,) = await _rows(db_pool)
    assert pending.expense_id == expense_id
    sheet.seed("book-sheet-id", "2026", 22, book.row_values(pending))
    assert (await _append(db_pool, sheet)).written == [24]


async def test_append_two_rows_in_id_order(db_pool: Pool, sheet: FakeSheet) -> None:
    """R-G15: two pending rows take 24 and 25 in id order."""
    _fill(sheet, 7, 23)
    await _open(db_pool, "Grifo Sur")
    await _open(db_pool, "Peaje Norte")
    assert (await _append(db_pool, sheet)).written == [24, 25]
    assert [_cells(sheet, row)[2] for row in (24, 25)] == [
        PENDING_CONCEPT,
        "(02_Peaje Norte) -- FACTURA PENDIENTE",
    ]


async def test_append_retry_after_a_failed_write_writes_once(db_pool: Pool, sheet: FakeSheet) -> None:
    """R-G15: the chosen row survives a failed write; the retry writes it a single time."""
    _fill(sheet, 7, 23)
    await _open(db_pool)
    sheet.fail("write")
    with pytest.raises(StorageUnavailable):
        await _append(db_pool, sheet)
    (row,) = await _rows(db_pool)
    assert (row.state, row.sheet_row) == ("pending", 24)
    assert (await _append(db_pool, sheet)).written == [24]
    assert len(sheet.writes) == 1


async def test_append_after_a_crash_following_the_write_finds_the_row(
    db_pool: Pool, sheet: FakeSheet
) -> None:
    """R-G15: the write landed but the read-back failed; the next run marks it present without writing."""
    _fill(sheet, 7, 23)
    await _open(db_pool)
    sheet.after_write = lambda: sheet.fail("read")
    with pytest.raises(StorageUnavailable):
        await _append(db_pool, sheet)
    sheet.after_write = None
    (row,) = await _rows(db_pool)
    assert (row.state, row.sheet_row) == ("pending", 24)
    assert (await _append(db_pool, sheet)).written == []
    (row,) = await _rows(db_pool)
    assert (row.state, row.sheet_row) == ("present", 24)
    assert len(sheet.writes) == 1


async def test_append_keeps_the_stored_concept_when_the_invoice_arrives_after_the_write(
    db_pool: Pool, sheet: FakeSheet
) -> None:
    """R-G15: an invoice filed after the write leaves the concept to Step 16; the retry writes nothing."""
    _fill(sheet, 7, 23)
    expense_id = await _open(db_pool)
    sheet.after_write = lambda: sheet.fail("read")
    with pytest.raises(StorageUnavailable):
        await _append(db_pool, sheet)
    sheet.after_write = None
    await _file_invoice(db_pool, expense_id)
    (row,) = await _rows(db_pool)
    assert row.concept == PENDING_CONCEPT
    await _append(db_pool, sheet)
    (row,) = await _rows(db_pool)
    assert (row.state, row.concept) == ("present", PENDING_CONCEPT)
    assert len(sheet.writes) == 1


async def test_append_accepts_the_target_concept_already_in_the_sheet(
    db_pool: Pool, sheet: FakeSheet
) -> None:
    """R-G15: row 24 already holds the invoice concept; the row becomes present with that concept."""
    _fill(sheet, 7, 23)
    expense_id = await _open(db_pool)
    (pending,) = await _rows(db_pool)
    await _set_sheet_row(db_pool, pending.id, 24)
    await _file_invoice(db_pool, expense_id)
    target = "(01_Grifo Sur) -- F001-123"
    cells = book.row_values(pending)
    cells[2] = target
    sheet.seed("book-sheet-id", "2026", 24, cells)
    await _append(db_pool, sheet)
    (row,) = await _rows(db_pool)
    assert (row.state, row.concept) == ("present", target)
    assert not sheet.writes


async def test_append_uses_the_invoice_concept_when_the_invoice_came_first(
    db_pool: Pool, sheet: FakeSheet
) -> None:
    """R-G15: a row not yet appended carries the concept Step 12 gave it."""
    expense_id = await _open(db_pool)
    await _file_invoice(db_pool, expense_id)
    await _append(db_pool, sheet)
    assert _cells(sheet, 7)[2] == "(01_Grifo Sur) -- F001-123"


async def test_append_moves_on_when_the_owner_typed_into_the_chosen_row(
    db_pool: Pool, sheet: FakeSheet
) -> None:
    """R-G15: after a failed attempt the owner typed row 24; the bot clears its choice and uses 25."""
    _fill(sheet, 7, 23)
    await _open(db_pool)
    sheet.fail("write")
    with pytest.raises(StorageUnavailable):
        await _append(db_pool, sheet)
    sheet.seed("book-sheet-id", "2026", 24, ["owner", "01/12/2026", "something else"])
    assert (await _append(db_pool, sheet)).written == [25]
    (row,) = await _rows(db_pool)
    assert (row.state, row.sheet_row) == ("present", 25)


async def test_append_stops_when_the_written_row_changes(db_pool: Pool, sheet: FakeSheet) -> None:
    """R-G15: the owner changed the row between write and read-back; the run stops, the second row waits."""
    _fill(sheet, 7, 23)
    await _open(db_pool, "Grifo Sur")
    await _open(db_pool, "Peaje Norte")
    sheet.after_write = lambda: sheet.seed("book-sheet-id", "2026", 24, ["owner", "01/12/2026", "typed over"])
    result = await _append(db_pool, sheet)
    assert result == book.AppendResult([], stopped=True)
    first, second = await _rows(db_pool)
    assert (first.state, first.sheet_row) == ("pending", 24)
    assert (second.state, second.sheet_row) == ("pending", None)
    assert len(sheet.writes) == 1


async def test_append_without_pending_rows_does_not_call_the_sheet(db_pool: Pool, sheet: FakeSheet) -> None:
    """R-G15: nothing pending means no sheet call at all."""
    sheet.fail("read")
    assert await _append(db_pool, sheet) == book.AppendResult([], stopped=False)
    assert not sheet.writes


async def test_append_holds_a_row_changed_after_its_write_and_never_appends_it_again(
    db_pool: Pool, sheet: FakeSheet
) -> None:
    """R-G15: the sheet changed the written row; later runs append nothing and report the row as held."""
    _fill(sheet, 7, 23)
    await _open(db_pool)
    sheet.after_write = lambda: sheet.seed("book-sheet-id", "2026", 24, ["owner", "01/12/2026", "typed over"])
    assert (await _append(db_pool, sheet)).stopped
    sheet.after_write = None
    for _ in range(2):
        result = await _append(db_pool, sheet)
        assert (result.written, result.stopped, len(result.held)) == ([], False, 1)
    assert len(sheet.writes) == 1
    (row,) = await _rows(db_pool)
    assert (row.state, row.sheet_row) == ("pending", 24)


async def test_append_marks_each_attempt_in_the_audit(db_pool: Pool, sheet: FakeSheet) -> None:
    """R-G15, R-G25: a confirmed append leaves the started, landed and written markers, in that order."""
    await _open(db_pool)
    await _append(db_pool, sheet)
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT action FROM k_audit WHERE action LIKE 'book_row_%%' ORDER BY id")
        actions = [row[0] for row in await cur.fetchall()]
    assert actions == ["book_row_append_started", "book_row_append_landed", "book_row_written"]


async def test_append_is_refused_while_the_book_is_being_filed(db_pool: Pool, sheet: FakeSheet) -> None:
    """R-9.16: with the exclusive filing lock held, append writes nothing and leaves the row pending."""
    await _open(db_pool)
    async with hold(db_pool, BOOK_FILING_LOCK) as acquired:
        assert acquired
        with pytest.raises(BookLocked):
            await _append(db_pool, sheet)
        assert not sheet.writes
        (row,) = await _rows(db_pool)
        assert (row.state, row.sheet_row) == ("pending", None)
    assert (await _append(db_pool, sheet)).written == [7]
