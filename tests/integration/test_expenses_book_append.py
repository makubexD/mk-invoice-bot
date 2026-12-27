"""R-G15: the bot's rows are written to the owner's book once, to columns A to G of rows past row 6.

A row goes where its date belongs, by an insert, or after the last row when it is the latest (E-D862).
"""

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
from invoicebot.kernel.storage import Cell, StorageRefused, StorageUnavailable
from invoicebot.modules.expenses import book, book_owner, changes, expenses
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
SHEET = ("book-sheet-id", "2026")
PENDING_CONCEPT = "(01_Grifo Sur) -- FACTURA PENDIENTE"
PAID = date(2026, 11, 14)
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
    for _, _, row, inserted in fake.inserts:
        assert row >= FIRST_DATA_ROW
        assert len(inserted) <= LAST_BOT_COLUMN_COUNT


async def _open(db_pool: Pool, short_name: str = "Grifo Sur", paid: date = PAID) -> int:
    """Open an expense paid 1200.00 on ``paid``, 14/11/2026 unless given, and return its id."""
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
            payment=NewPayment(Decimal("1200.00"), "PEN", paid, ACCOUNT, None),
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
    """Seed owner rows of October, before the pending row's date, so that row is the book's latest."""
    for row in range(first, last + 1):
        sheet.seed(
            "book-sheet-id", "2026", row, ["owner", f"{row}/10/2026", f"concept {row}", None, Decimal(row)]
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
    sheet.seed("book-sheet-id", "2026", 24, ["owner", "01/11/2026", "something else"])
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


def _book(sheet: FakeSheet, *days: Cell) -> None:
    """Seed one owner row per entry from row 7, with the entry in column B; None leaves that row empty."""
    for number, day in enumerate(days, start=FIRST_DATA_ROW):
        if day is not None:
            sheet.seed(*SHEET, number, ["owner", day, f"concept {number}", None, Decimal(number)])


async def _sync(db_pool: Pool, sheet: FakeSheet) -> book_owner.OwnerSync:
    return await book_owner.sync_owner_rows(db_pool.connection, sheet, BOOK, NOW)


async def _fee(db_pool: Pool, line_key: str, day: date) -> int:
    async with db_pool.connection() as conn:
        return await book.record_fee(conn, ACCOUNT, line_key, day, Decimal("3.50"), NOW)


async def _places(db_pool: Pool) -> dict[str, int | None]:
    """Return the stored sheet row of every book row, by its concept."""
    return {row.concept: row.sheet_row for row in await _rows(db_pool)}


async def _marks(db_pool: Pool, action: str) -> list[dict[str, Any]]:
    async with db_pool.connection() as conn:
        cur = await conn.execute(
            "SELECT detail FROM k_audit WHERE module = 'expenses' AND action = %s ORDER BY id", (action,)
        )
        return [found[0] for found in await cur.fetchall()]


async def _assert_every_number_is_its_place(db_pool: Pool, sheet: FakeSheet) -> None:
    """Check that each stored row is alone at its number and the sheet shows it there."""
    rows = [row for row in await _rows(db_pool) if row.state != "gone" and row.sheet_row is not None]
    assert len({row.sheet_row for row in rows}) == len(rows)
    for row in rows:
        assert row.sheet_row is not None
        assert tuple(_cells(sheet, row.sheet_row)[1:3]) == (row.date_text, row.concept)


def _lost_answer() -> None:
    raise StorageUnavailable("the answer was lost")


async def _refuse(*_: object) -> None:
    raise StorageRefused("insert_row")


async def test_a_row_dated_between_two_is_inserted_under_the_last_one_on_or_before_it(
    db_pool: Pool, sheet: FakeSheet
) -> None:
    """R-G15, E-D862: a row of 14/11 goes under 12/11 by one insert, and the rows under it move down."""
    _book(sheet, "10/11/2026", "12/11/2026", "20/11/2026", "25/11/2026")
    await _open(db_pool)
    (pending,) = await _rows(db_pool)

    result = await _append(db_pool, sheet)

    assert result == book.AppendResult([9], stopped=False)
    assert sheet.inserts == [(*SHEET, 9, tuple(book.row_values(pending)))]
    assert sheet.writes == []
    assert [_cells(sheet, row)[2] for row in (8, 9, 10, 11)] == [
        "concept 8",
        PENDING_CONCEPT,
        "concept 9",
        "concept 10",
    ]
    (row,) = await _rows(db_pool)
    assert (row.state, row.sheet_row) == ("present", 9)
    marked = {"book_row": row.id, "sheet_row": 9, "inserted": True}
    assert await _marks(db_pool, "book_row_append_started") == [marked]
    assert await _marks(db_pool, "book_row_append_landed") == [marked]


async def test_a_row_of_a_date_the_book_has_goes_under_the_rows_of_that_date(
    db_pool: Pool, sheet: FakeSheet
) -> None:
    """R-G15, E-D862: a day keeps the order things arrived in."""
    _book(sheet, "10/11/2026", "14/11/2026", "14/11/2026", "20/11/2026")
    await _open(db_pool)

    assert (await _append(db_pool, sheet)).written == [10]
    assert [_cells(sheet, row)[2] for row in (9, 10, 11)] == ["concept 9", PENDING_CONCEPT, "concept 10"]


async def test_rows_with_no_date_stay_with_the_row_above_them(db_pool: Pool, sheet: FakeSheet) -> None:
    """R-G15, E-D862: an empty row, a note, a number and a word in column B are no dates."""
    _book(sheet, "10/11/2026", None, None, Decimal(46340), "pendiente", "20/11/2026")
    sheet.seed(*SHEET, 9, [None] * 10 + ["note"])
    await _open(db_pool)

    assert (await _append(db_pool, sheet)).written == [12]
    assert [_cells(sheet, row)[1] for row in (10, 11, 12, 13)] == [
        Decimal(46340),
        "pendiente",
        "14/11/2026",
        "20/11/2026",
    ]
    assert _cells(sheet, 9)[10] == "note"


@pytest.mark.parametrize(
    ("days", "free_row"),
    [
        (("10/11/2026", "12/11/2026"), 9),
        (("20/11/2026", "25/11/2026"), 9),
        (("10/11/2026", "20/11/2026", "01/10/2026"), 10),
        (("10/11/2026", "pendiente"), 9),
    ],
    ids=["after every row", "before every row", "an old date at the end", "no date at the end"],
)
async def test_a_row_with_no_later_dated_row_under_its_place_is_written_at_the_free_row(
    db_pool: Pool, sheet: FakeSheet, days: tuple[str, ...], free_row: int
) -> None:
    """R-G15, E-D862: the latest row, and one dated before the whole book, are appended with no insert."""
    _book(sheet, *days)
    await _open(db_pool)

    assert (await _append(db_pool, sheet)).written == [free_row]
    assert sheet.inserts == []
    assert await _marks(db_pool, "book_row_append_landed") == [
        {"book_row": (await _rows(db_pool))[0].id, "sheet_row": free_row}
    ]


async def test_the_latest_row_goes_under_a_note_at_the_end_of_the_book(
    db_pool: Pool, sheet: FakeSheet
) -> None:
    """R-G15, E-D862: a row holding only a note in column K is never pushed down."""
    _book(sheet, "10/11/2026", "12/11/2026")
    sheet.seed(*SHEET, 9, [None] * 10 + ["note"])
    await _open(db_pool)

    assert (await _append(db_pool, sheet)).written == [10]
    assert sheet.inserts == []
    assert _cells(sheet, 9)[10] == "note"


async def test_a_row_with_no_date_is_written_at_the_free_row(db_pool: Pool, sheet: FakeSheet) -> None:
    """R-G15, E-D862: with no date of its own a row has no place to look for."""
    _book(sheet, "10/11/2026", "20/11/2026")
    await _open(db_pool)
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE expenses_book_rows SET row_date = NULL")

    assert (await _append(db_pool, sheet)).written == [9]
    assert sheet.inserts == []


async def test_an_insert_renumbers_the_stored_rows_at_or_under_it(db_pool: Pool, sheet: FakeSheet) -> None:
    """R-G15, E-D862: an owner row and a bot row under the insert go up by one; the others keep theirs."""
    _book(sheet, "10/11/2026", "20/11/2026", "21/11/2026", "22/11/2026")
    await _sync(db_pool, sheet)
    await _open(db_pool, "Peaje Norte", date(2026, 11, 26))
    assert (await _append(db_pool, sheet)).written == [11]
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE expenses_book_rows SET state = 'gone' WHERE sheet_row = 9")
        await conn.execute("UPDATE expenses_book_rows SET tab = '2025' WHERE sheet_row = 10")
    await _open(db_pool, "Grifo Sur")

    assert (await _append(db_pool, sheet)).written == [8]

    assert await _places(db_pool) == {
        "concept 7": 7,
        "(02_Grifo Sur) -- FACTURA PENDIENTE": 8,
        "concept 8": 9,
        "concept 9": 9,
        "concept 10": 10,
        "(01_Peaje Norte) -- FACTURA PENDIENTE": 12,
    }


async def test_an_insert_leaves_a_row_of_another_spreadsheet_where_it_is(
    db_pool: Pool, sheet: FakeSheet
) -> None:
    """R-G15, E-D862: a row stored for the tab of the same name in another spreadsheet keeps its number."""
    _book(sheet, "10/11/2026", "20/11/2026", "21/11/2026")
    await _sync(db_pool, sheet)
    async with db_pool.connection() as conn:
        await conn.execute(
            "UPDATE expenses_book_rows SET spreadsheet_id = 'older-book-id' WHERE sheet_row = 9"
        )
    await _open(db_pool)

    assert (await _append(db_pool, sheet)).written == [8]

    assert await _places(db_pool) == {"concept 7": 7, PENDING_CONCEPT: 8, "concept 8": 9, "concept 9": 9}


async def test_an_insert_that_fails_is_made_once_by_the_next_run(db_pool: Pool, sheet: FakeSheet) -> None:
    """R-G15: the request never reached the sheet; the place is cleared, chosen again and inserted once."""
    _book(sheet, "10/11/2026", "20/11/2026")
    await _open(db_pool)
    sheet.fail("insert_row")
    with pytest.raises(StorageUnavailable):
        await _append(db_pool, sheet)
    (row,) = await _rows(db_pool)
    assert (row.state, row.sheet_row) == ("pending", 8)
    assert _cells(sheet, 8)[2] == "concept 8"

    assert (await _append(db_pool, sheet)).written == [8]

    assert len(sheet.inserts) == 1
    assert [_cells(sheet, number)[2] for number in (7, 8, 9)] == ["concept 7", PENDING_CONCEPT, "concept 8"]


async def test_an_insert_whose_answer_was_lost_is_renumbered_when_it_is_found(
    db_pool: Pool, sheet: FakeSheet
) -> None:
    """R-G15, E-D862: found at its place with no landed mark, it gets the mark and the rows under it move.

    Two equal fees are under it: the owner sync would store the place of only one of them.
    """
    _book(sheet, "10/11/2026", "20/11/2026")
    await _sync(db_pool, sheet)
    fees = [await _fee(db_pool, key, date(2026, 11, 25)) for key in ("line-1", "line-2")]
    assert (await _append(db_pool, sheet)).written == [9, 10]
    await _open(db_pool)
    sheet.after_write = _lost_answer
    with pytest.raises(StorageUnavailable):
        await _append(db_pool, sheet)
    sheet.after_write = None
    assert await _marks(db_pool, "book_row_append_landed") == [
        {"book_row": fees[0], "sheet_row": 9},
        {"book_row": fees[1], "sheet_row": 10},
    ]

    assert (await _append(db_pool, sheet)).written == []

    stored = {row.id: (row.state, row.sheet_row) for row in await _rows(db_pool)}
    assert [stored[fee] for fee in fees] == [("present", 10), ("present", 11)]
    assert (await _places(db_pool))[PENDING_CONCEPT] == 8
    assert (await _marks(db_pool, "book_row_append_landed"))[-1]["inserted"] is True
    assert len(sheet.inserts) == 1
    await _assert_every_number_is_its_place(db_pool, sheet)


@pytest.mark.parametrize(
    ("itf_day", "order"),
    [
        (date(2026, 11, 22), ["concept 7", PENDING_CONCEPT, "concept 8", book.ITF_CONCEPT, "concept 9"]),
        (date(2026, 11, 12), ["concept 7", book.ITF_CONCEPT, PENDING_CONCEPT, "concept 8", "concept 9"]),
    ],
    ids=["under it", "above it"],
)
async def test_a_lost_insert_is_settled_before_a_row_of_a_lower_id_is_placed(
    db_pool: Pool, sheet: FakeSheet, itf_day: date, order: list[str]
) -> None:
    """R-G15, E-D862: an ITF row that gets its amount later has the lower id and is still placed second."""
    _book(sheet, "10/11/2026", "20/11/2026", "25/11/2026")
    await _sync(db_pool, sheet)
    async with db_pool.connection() as conn:
        await book.record_itf(conn, ACCOUNT, itf_day, Decimal(0), NOW, concept=book.ITF_CONCEPT)
    await _open(db_pool)
    sheet.after_write = _lost_answer
    with pytest.raises(StorageUnavailable):
        await _append(db_pool, sheet)
    sheet.after_write = None
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE expenses_book_rows SET out_pen = 0.05 WHERE kind = 'itf'")

    result = await _append(db_pool, sheet)

    assert not result.stopped
    assert [_cells(sheet, number)[2] for number in range(7, 12)] == order
    assert {row.state for row in await _rows(db_pool)} == {"present"}
    assert len(sheet.inserts) == 2
    await _assert_every_number_is_its_place(db_pool, sheet)


async def test_a_landed_insert_is_not_renumbered_again_after_a_failed_read_back(
    db_pool: Pool, sheet: FakeSheet
) -> None:
    """R-G15, E-D862: the landed mark is there, so the next run only marks the row present."""
    _book(sheet, "10/11/2026", "20/11/2026")
    await _sync(db_pool, sheet)
    await _open(db_pool)
    sheet.after_write = lambda: sheet.fail("read")
    with pytest.raises(StorageUnavailable):
        await _append(db_pool, sheet)
    sheet.after_write = None
    assert await _places(db_pool) == {"concept 7": 7, PENDING_CONCEPT: 8, "concept 8": 9}

    assert (await _append(db_pool, sheet)).written == []

    assert await _places(db_pool) == {"concept 7": 7, PENDING_CONCEPT: 8, "concept 8": 9}
    assert {row.state for row in await _rows(db_pool)} == {"present"}
    assert len(await _marks(db_pool, "book_row_append_landed")) == 1


async def test_an_append_whose_answer_was_lost_renumbers_nothing(db_pool: Pool, sheet: FakeSheet) -> None:
    """R-G15: a row written after the last one moved no row, so finding it only marks it present."""
    _book(sheet, "10/11/2026", "12/11/2026")
    await _sync(db_pool, sheet)
    await _open(db_pool)
    sheet.after_write = _lost_answer
    with pytest.raises(StorageUnavailable):
        await _append(db_pool, sheet)
    sheet.after_write = None

    assert (await _append(db_pool, sheet)).written == []

    assert await _places(db_pool) == {"concept 7": 7, "concept 8": 8, PENDING_CONCEPT: 9}
    assert await _marks(db_pool, "book_row_append_landed") == []
    assert (len(sheet.writes), sheet.inserts) == (1, [])


async def test_a_refused_insert_leaves_the_row_pending_and_renumbers_nothing(
    db_pool: Pool, sheet: FakeSheet, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-G15: a refusal ends the run as a refused write does, with no row moved on the sheet or stored."""
    _book(sheet, "10/11/2026", "20/11/2026")
    await _sync(db_pool, sheet)
    await _open(db_pool)
    monkeypatch.setattr(sheet, "insert_row", _refuse)

    with pytest.raises(StorageRefused):
        await _append(db_pool, sheet)

    assert await _places(db_pool) == {"concept 7": 7, "concept 8": 8, PENDING_CONCEPT: 8}
    assert (await _rows(db_pool))[-1].state == "pending"
    assert _cells(sheet, 8)[2] == "concept 8"
    assert await _marks(db_pool, "book_row_append_landed") == []


async def test_a_refused_insert_is_made_once_when_the_sheet_takes_it_again(
    db_pool: Pool, sheet: FakeSheet, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-G15: the place a refused insert left is cleared and chosen again; the row is inserted once."""
    _book(sheet, "10/11/2026", "20/11/2026")
    await _sync(db_pool, sheet)
    await _open(db_pool)
    with monkeypatch.context() as refusing:
        refusing.setattr(sheet, "insert_row", _refuse)
        with pytest.raises(StorageRefused):
            await _append(db_pool, sheet)

    assert (await _append(db_pool, sheet)).written == [8]

    assert len(sheet.inserts) == 1
    assert await _places(db_pool) == {"concept 7": 7, PENDING_CONCEPT: 8, "concept 8": 9}


async def test_two_rows_of_one_run_each_land_by_their_own_date(db_pool: Pool, sheet: FakeSheet) -> None:
    """R-G15, E-D862: the second is placed on the sheet as the first left it, and moves the first down."""
    _book(sheet, "10/11/2026", "25/11/2026")
    await _open(db_pool, "Peaje Norte", date(2026, 11, 20))
    await _open(db_pool, "Grifo Sur")

    assert (await _append(db_pool, sheet)).written == [8, 8]

    assert [_cells(sheet, number)[1] for number in (7, 8, 9, 10)] == [
        "10/11/2026",
        "14/11/2026",
        "20/11/2026",
        "25/11/2026",
    ]
    first, second = await _rows(db_pool)
    assert (first.sheet_row, second.sheet_row) == (9, 8)


async def test_an_inserted_row_changed_before_the_read_back_is_held(db_pool: Pool, sheet: FakeSheet) -> None:
    """R-G15: the run stops, and the next run holds the row and inserts nothing more."""
    _book(sheet, "10/11/2026", "20/11/2026")
    await _open(db_pool)
    sheet.after_write = lambda: sheet.seed(*SHEET, 8, ["owner", "01/12/2026", "typed over"])
    assert (await _append(db_pool, sheet)).stopped
    sheet.after_write = None

    result = await _append(db_pool, sheet)

    assert (result.written, result.stopped, len(result.held)) == ([], False, 1)
    assert len(sheet.inserts) == 1
    (row,) = await _rows(db_pool)
    assert (row.state, row.sheet_row) == ("pending", 8)


async def test_the_owner_sync_after_an_insert_finds_every_row_where_it_is_stored(
    db_pool: Pool, sheet: FakeSheet
) -> None:
    """R-G15, R-G17: the sync adds no row and retires none, since the insert already renumbered them."""
    _book(sheet, "10/11/2026", "20/11/2026", "25/11/2026")
    await _sync(db_pool, sheet)
    await _open(db_pool)
    assert (await _append(db_pool, sheet)).written == [8]
    before = await _places(db_pool)

    synced = await _sync(db_pool, sheet)

    assert (synced.added, synced.gone, synced.skipped) == (0, [], False)
    assert await _places(db_pool) == before
    await _assert_every_number_is_its_place(db_pool, sheet)
