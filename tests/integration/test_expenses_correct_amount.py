"""R-G44: write one amount on any present book row, on the sheet and in the database."""

from __future__ import annotations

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
from invoicebot.kernel.storage import Cell
from invoicebot.modules.expenses import book, book_owner, expenses
from invoicebot.modules.expenses.book_owner import AmountCorrection
from invoicebot.modules.expenses.records import BookRow, NewExpense, NewPayment
from invoicebot.modules.expenses.settings import Account, BookSettings

pytestmark = pytest.mark.asyncio(loop_scope="session")

Pool = AsyncConnectionPool[AsyncConnection[Any]]

NOW = datetime(2026, 11, 14, 15, 0, tzinfo=UTC)
ACCOUNT = Account(code="BA-PEN", name="Banco A soles", currency="PEN", sheet_code="BCP S/")
BOOK = BookSettings(spreadsheet_id="book-sheet-id", tab="2026", first_row=7)


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def _clean(db_pool: Pool) -> None:
    async with db_pool.connection() as conn:
        await clear_expenses(conn)
        await clear_catalog(conn)


def _grid(sheet: FakeSheet) -> dict[int, list[Any]]:
    return sheet.grid[("book-sheet-id", "2026")]


async def _open_expense(db_pool: Pool, sheet: FakeSheet, *, append: bool = True) -> str:
    """Open ``G-2026-11-14`` with an out payment of 1200.00; return its number."""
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
        expense = await expenses.open_expense(conn, new, actor="ana", now=NOW)
    if append:
        await book.append_pending(db_pool.connection, sheet, BOOK, NOW)
    return expense.number


def _owner(
    sheet: FakeSheet,
    row: int,
    *,
    out_pen: str | None = "10.00",
    in_usd: str | None = None,
    note: str | None = None,
) -> None:
    sheet.seed(
        "book-sheet-id",
        "2026",
        row,
        [
            "BCP S/",
            "01/12/2026",
            "TRANSFERENCIA",
            None,
            None if out_pen is None else Decimal(out_pen),
            None if in_usd is None else Decimal(in_usd),
            None,
            "nota H",
            None,
            None,
            note,
        ],
    )


async def _sync(db_pool: Pool, sheet: FakeSheet, origin: str = "owner") -> book_owner.OwnerSync:
    return await book_owner.sync_owner_rows(db_pool.connection, sheet, BOOK, NOW, origin)


async def _rows(db_pool: Pool) -> list[BookRow]:
    async with db_pool.connection() as conn, conn.cursor(row_factory=class_row(BookRow)) as cur:
        await cur.execute("SELECT * FROM expenses_book_rows ORDER BY id")
        return await cur.fetchall()


async def _cells(sheet: FakeSheet, row: int, last: str = "K") -> list[Cell]:
    found = await sheet.read("book-sheet-id", "2026", row, row, "A", last)
    return found[0]


async def _audits(db_pool: Pool) -> list[tuple[str, str, dict[str, Any]]]:
    async with db_pool.connection() as conn:
        cur = await conn.execute(
            "SELECT actor_profile_id, subject, detail FROM k_audit "
            "WHERE module = 'expenses' AND action = 'amount_corrected' ORDER BY id"
        )
        return [tuple(found) for found in await cur.fetchall()]


async def _correct(
    db_pool: Pool,
    sheet: FakeSheet,
    row_id: int,
    *,
    direction: str = "out",
    currency: str = "PEN",
    amount: str = "1100.00",
) -> book.Correction:
    fix = AmountCorrection(row_id, direction, currency, Decimal(amount))
    return await book_owner.correct_amount(db_pool.connection, sheet, BOOK, fix, actor="ana", now=NOW)


async def test_a_present_expense_row_changes_only_its_amount_cell(db_pool: Pool) -> None:
    """R-G44: correcting an expense row writes column E alone; the database and audit follow."""
    sheet = FakeSheet()
    number = await _open_expense(db_pool, sheet)
    (row,) = await _rows(db_pool)
    before = await _cells(sheet, 7)
    sheet.writes.clear()

    assert await _correct(db_pool, sheet, row.id, amount="1100.00") == "corrected"

    after = await _cells(sheet, 7)
    assert after[:4] == before[:4]
    assert after[5:] == before[5:]
    assert (before[4], after[4]) == (Decimal("1200.00"), Decimal("1100.00"))
    assert sheet.writes == [("book-sheet-id", "2026", 7, "E", (Decimal("1100.00"),))]
    (stored,) = await _rows(db_pool)
    assert (stored.out_pen, stored.in_pen, stored.in_usd, stored.out_usd, stored.synced_at) == (
        Decimal("1100.00"),
        None,
        None,
        None,
        NOW,
    )
    assert await _audits(db_pool) == [
        ("ana", f"expense:{number}", {"old": "1200.00", "new": "1100.00", "row": 7})
    ]


async def test_a_present_owner_row_keeps_its_id_through_sync(db_pool: Pool) -> None:
    """R-G44: correcting an owner row re-keys it so the next sync keeps the same present row."""
    sheet = FakeSheet()
    _owner(sheet, 7, note="nota")
    await _sync(db_pool, sheet)
    (row,) = await _rows(db_pool)
    before = await _cells(sheet, 7)
    sheet.writes.clear()

    assert await _correct(db_pool, sheet, row.id, amount="15.00") == "corrected"

    after = await _cells(sheet, 7)
    assert after[:4] == before[:4]
    assert after[5:] == before[5:]
    assert after[4] == Decimal("15.00")
    assert sheet.writes == [("book-sheet-id", "2026", 7, "E", (Decimal("15.00"),))]
    (stored,) = await _rows(db_pool)
    assert (stored.id, stored.state, stored.out_pen, stored.sheet_row, stored.occurrence) == (
        row.id,
        "present",
        Decimal("15.00"),
        7,
        1,
    )
    assert stored.idem_key == f"own:{book_owner._digest(after)}#1"
    assert [(actor, detail["old"], detail["new"]) for actor, _, detail in await _audits(db_pool)] == [
        ("ana", "10.00", "15.00")
    ]

    synced = await _sync(db_pool, sheet)

    assert (synced.added, synced.gone) == (0, [])
    (still,) = await _rows(db_pool)
    assert (still.id, still.state, still.out_pen, still.occurrence) == (
        row.id,
        "present",
        Decimal("15.00"),
        1,
    )


async def test_a_backfill_row_is_re_keyed_like_an_owner_row(db_pool: Pool) -> None:
    """R-G44: correcting a backfill row writes its cell and a later sync keeps it present."""
    sheet = FakeSheet()
    _owner(sheet, 7)
    await _sync(db_pool, sheet, origin="backfill")
    (row,) = await _rows(db_pool)
    assert (row.origin, row.state) == ("backfill", "present")
    sheet.writes.clear()

    assert await _correct(db_pool, sheet, row.id, amount="15.00") == "corrected"

    assert (await _cells(sheet, 7))[4] == Decimal("15.00")
    synced = await _sync(db_pool, sheet)
    assert (synced.added, synced.gone) == (0, [])
    (still,) = await _rows(db_pool)
    assert (still.id, still.origin, still.state, still.out_pen) == (
        row.id,
        "backfill",
        "present",
        Decimal("15.00"),
    )


async def test_an_owner_row_with_an_identical_twin_keeps_both_present(db_pool: Pool) -> None:
    """R-G44: correcting one of two identical owner rows changes its row only and the sync keeps both."""
    sheet = FakeSheet()
    _owner(sheet, 7)
    _owner(sheet, 8)
    await _sync(db_pool, sheet)
    first, second = await _rows(db_pool)
    assert (first.sheet_row, first.occurrence, second.sheet_row, second.occurrence) == (7, 1, 8, 2)
    sheet.writes.clear()

    assert await _correct(db_pool, sheet, first.id, amount="15.00") == "corrected"

    assert (await _cells(sheet, 7))[4] == Decimal("15.00")
    assert (await _cells(sheet, 8))[4] == Decimal("10.00")
    assert sheet.writes == [("book-sheet-id", "2026", 7, "E", (Decimal("15.00"),))]
    synced = await _sync(db_pool, sheet)
    assert (synced.added, synced.gone) == (0, [])
    rows = await _rows(db_pool)
    assert [(r.id, r.state, r.out_pen, r.sheet_row) for r in rows] == [
        (first.id, "present", Decimal("15.00"), 7),
        (second.id, "present", Decimal("10.00"), 8),
    ]


async def test_only_the_named_direction_and_currency_change(db_pool: Pool) -> None:
    """R-G44: a row with out_pen and in_usd changes only the USD-in cell when that is named."""
    sheet = FakeSheet()
    _owner(sheet, 7, out_pen="10.00", in_usd="5.00")
    await _sync(db_pool, sheet)
    (row,) = await _rows(db_pool)
    before = await _cells(sheet, 7)
    sheet.writes.clear()

    assert await _correct(db_pool, sheet, row.id, direction="in", currency="USD", amount="6.00") == (
        "corrected"
    )

    after = await _cells(sheet, 7)
    assert after[3] == before[3]
    assert after[4] == before[4] == Decimal("10.00")
    assert after[5] == Decimal("6.00")
    assert after[6] == before[6]
    assert sheet.writes == [("book-sheet-id", "2026", 7, "F", (Decimal("6.00"),))]
    (stored,) = await _rows(db_pool)
    assert (stored.in_usd, stored.out_pen, stored.in_pen, stored.out_usd) == (
        Decimal("6.00"),
        Decimal("10.00"),
        None,
        None,
    )


async def test_a_pending_row_changes_only_in_the_database(db_pool: Pool) -> None:
    """R-G44: a pending row takes the new amount in the database and the sheet is not touched."""
    sheet = FakeSheet()
    await _open_expense(db_pool, sheet, append=False)
    (row,) = await _rows(db_pool)
    assert (row.state, row.sheet_row) == ("pending", None)

    assert await _correct(db_pool, sheet, row.id, amount="1100.00") == "corrected"

    assert sheet.writes == []
    (stored,) = await _rows(db_pool)
    assert (stored.state, stored.out_pen, stored.synced_at) == ("pending", Decimal("1100.00"), NOW)
    assert [(actor, detail["old"], detail["new"]) for actor, _, detail in await _audits(db_pool)] == [
        ("ana", "1200.00", "1100.00")
    ]


async def test_a_pending_row_with_a_chosen_sheet_row_settles_it_first(db_pool: Pool) -> None:
    """R-G44: a pending row whose write landed becomes present before its amount is corrected."""
    sheet = FakeSheet()
    await _open_expense(db_pool, sheet, append=False)
    (row,) = await _rows(db_pool)
    sheet.seed("book-sheet-id", "2026", 7, book.row_values(row))
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE expenses_book_rows SET sheet_row = 7 WHERE id = %s", (row.id,))
    sheet.writes.clear()

    assert await _correct(db_pool, sheet, row.id, amount="1100.00") == "corrected"

    assert sheet.writes == [("book-sheet-id", "2026", 7, "E", (Decimal("1100.00"),))]
    (stored,) = await _rows(db_pool)
    assert (stored.state, stored.out_pen, stored.sheet_row) == ("present", Decimal("1100.00"), 7)


async def test_a_moved_row_is_found_once_and_corrected(db_pool: Pool) -> None:
    """R-G44: a present row moved on the sheet is found, its cell written and its place stored."""
    sheet = FakeSheet()
    await _open_expense(db_pool, sheet)
    (row,) = await _rows(db_pool)
    moved = await _cells(sheet, 7)
    del _grid(sheet)[7]
    sheet.seed("book-sheet-id", "2026", 9, moved)
    sheet.writes.clear()

    assert await _correct(db_pool, sheet, row.id, amount="1100.00") == "corrected"

    assert sheet.writes == [("book-sheet-id", "2026", 9, "E", (Decimal("1100.00"),))]
    assert 7 not in _grid(sheet)
    (stored,) = await _rows(db_pool)
    assert (stored.sheet_row, stored.out_pen, stored.state) == (9, Decimal("1100.00"), "present")


async def test_two_identical_rows_are_ambiguous_and_nothing_is_written(db_pool: Pool) -> None:
    """R-G44: two equal sheet rows away from its place leave the row as it is and mark it nothing."""
    sheet = FakeSheet()
    await _open_expense(db_pool, sheet)
    (row,) = await _rows(db_pool)
    cells = await _cells(sheet, 7)
    del _grid(sheet)[7]
    sheet.seed("book-sheet-id", "2026", 9, cells)
    sheet.seed("book-sheet-id", "2026", 10, cells)
    sheet.writes.clear()

    assert await _correct(db_pool, sheet, row.id, amount="1100.00") == "ambiguous"

    assert sheet.writes == []
    assert (await _cells(sheet, 9))[4] == Decimal("1200.00")
    assert (await _cells(sheet, 10))[4] == Decimal("1200.00")
    (stored,) = await _rows(db_pool)
    assert (stored.state, stored.out_pen, stored.sheet_row) == ("present", Decimal("1200.00"), 7)
    assert await _audits(db_pool) == []


async def test_a_missing_row_is_not_found_and_never_marked_gone(db_pool: Pool) -> None:
    """R-G44: a row no longer on the sheet is not_found and stays present."""
    sheet = FakeSheet()
    await _open_expense(db_pool, sheet)
    (row,) = await _rows(db_pool)
    del _grid(sheet)[7]
    sheet.writes.clear()

    assert await _correct(db_pool, sheet, row.id, amount="1100.00") == "not_found"
    assert await _correct(db_pool, sheet, 999_999, amount="1100.00") == "not_found"

    assert sheet.writes == []
    (stored,) = await _rows(db_pool)
    assert (stored.state, stored.out_pen) == ("present", Decimal("1200.00"))
    assert await _audits(db_pool) == []


async def test_a_gone_row_is_not_found(db_pool: Pool) -> None:
    """R-G44: a row already marked gone is not_found and nothing is written."""
    sheet = FakeSheet()
    await _open_expense(db_pool, sheet)
    (row,) = await _rows(db_pool)
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE expenses_book_rows SET state = 'gone' WHERE id = %s", (row.id,))
    sheet.writes.clear()

    assert await _correct(db_pool, sheet, row.id, amount="1100.00") == "not_found"

    assert sheet.writes == []
    assert await _audits(db_pool) == []


async def test_a_second_call_writes_nothing(db_pool: Pool) -> None:
    """R-G44: calling the correction again finds the new amount on the sheet and writes nothing."""
    sheet = FakeSheet()
    await _open_expense(db_pool, sheet)
    (row,) = await _rows(db_pool)
    assert await _correct(db_pool, sheet, row.id, amount="1100.00") == "corrected"
    sheet.writes.clear()

    assert await _correct(db_pool, sheet, row.id, amount="1100.00") == "corrected"

    assert sheet.writes == []
    (stored,) = await _rows(db_pool)
    assert (stored.out_pen, stored.sheet_row) == (Decimal("1100.00"), 7)


async def test_a_second_call_on_an_owner_row_keeps_its_key(db_pool: Pool) -> None:
    """R-G44: calling the correction again on an owner row writes nothing and keeps its key."""
    sheet = FakeSheet()
    _owner(sheet, 7)
    await _sync(db_pool, sheet)
    (row,) = await _rows(db_pool)
    assert await _correct(db_pool, sheet, row.id, amount="15.00") == "corrected"
    first = (await _rows(db_pool))[0]
    sheet.writes.clear()

    assert await _correct(db_pool, sheet, row.id, amount="15.00") == "corrected"

    assert sheet.writes == []
    second = (await _rows(db_pool))[0]
    assert (second.idem_key, second.occurrence, second.out_pen) == (
        first.idem_key,
        first.occurrence,
        Decimal("15.00"),
    )


async def test_an_owner_row_stores_the_amount_when_the_read_back_fails(db_pool: Pool) -> None:
    """R-G44: a write whose read-back fails stores the amount with its new key; the sync keeps the row."""
    sheet = FakeSheet()
    _owner(sheet, 7, note="nota")
    await _sync(db_pool, sheet)
    (row,) = await _rows(db_pool)
    sheet.writes.clear()
    sheet.after_write = lambda: sheet.fail("read", 1)

    assert await _correct(db_pool, sheet, row.id, amount="15.00") == "corrected"

    sheet.after_write = None
    after = await _cells(sheet, 7)
    assert after[4] == Decimal("15.00")
    (stored,) = await _rows(db_pool)
    assert (stored.id, stored.state, stored.out_pen) == (row.id, "present", Decimal("15.00"))
    assert stored.idem_key == f"own:{book_owner._digest(after)}#1"
    synced = await _sync(db_pool, sheet)
    assert (synced.added, synced.gone) == (0, [])
    (still,) = await _rows(db_pool)
    assert (still.id, still.state, still.out_pen) == (row.id, "present", Decimal("15.00"))


async def test_an_expense_row_stores_the_amount_when_the_read_back_fails(db_pool: Pool) -> None:
    """R-G44: a write whose read-back fails still stores the new amount for an expense row."""
    sheet = FakeSheet()
    await _open_expense(db_pool, sheet)
    (row,) = await _rows(db_pool)
    sheet.writes.clear()
    sheet.after_write = lambda: sheet.fail("read", 1)

    assert await _correct(db_pool, sheet, row.id, amount="1100.00") == "corrected"

    sheet.after_write = None
    assert (await _cells(sheet, 7))[4] == Decimal("1100.00")
    (stored,) = await _rows(db_pool)
    assert (stored.out_pen, stored.synced_at) == (Decimal("1100.00"), NOW)
    assert [(actor, detail["old"], detail["new"]) for actor, _, detail in await _audits(db_pool)] == [
        ("ana", "1200.00", "1100.00")
    ]


async def test_an_owner_row_already_holding_the_amount_is_found_without_a_round_trip(
    db_pool: Pool,
) -> None:
    """R-G44: an owner row already holding the new amount is found though another amount lost precision."""
    sheet = FakeSheet()
    _owner(sheet, 7, out_pen="10.00", in_usd="5.005")
    await _sync(db_pool, sheet)
    (row,) = await _rows(db_pool)
    assert row.in_usd == Decimal("5.01")
    cells = list(_grid(sheet)[7])
    cells[4] = Decimal("15.00")
    _grid(sheet)[7] = cells
    sheet.writes.clear()

    assert await _correct(db_pool, sheet, row.id, amount="15.00") == "corrected"

    assert sheet.writes == []
    (stored,) = await _rows(db_pool)
    assert (stored.out_pen, stored.in_usd, stored.occurrence) == (
        Decimal("15.00"),
        Decimal("5.01"),
        1,
    )
    assert stored.idem_key == f"own:{book_owner._digest(cells)}#1"


async def test_a_held_pending_row_is_ambiguous(db_pool: Pool) -> None:
    """R-G44: a pending row held after a changed write is ambiguous and nothing changes."""
    sheet = FakeSheet()
    sheet.after_write = lambda: sheet.seed(
        "book-sheet-id", "2026", 7, ["BCP S/", "01/12/2026", "CAMBIADO", None, Decimal("50.00")]
    )
    await _open_expense(db_pool, sheet)
    sheet.after_write = None
    (row,) = await _rows(db_pool)
    assert (row.state, row.sheet_row) == ("pending", 7)
    sheet.writes.clear()

    assert await _correct(db_pool, sheet, row.id, amount="1100.00") == "ambiguous"

    assert sheet.writes == []
    (stored,) = await _rows(db_pool)
    assert (stored.state, stored.sheet_row, stored.out_pen) == ("pending", 7, Decimal("1200.00"))
    assert await _audits(db_pool) == []


async def test_correcting_an_empty_amount_cell_raises(db_pool: Pool) -> None:
    """R-G44: a row with no amount in the named column is refused and nothing changes."""
    sheet = FakeSheet()
    _owner(sheet, 7)
    await _sync(db_pool, sheet)
    (row,) = await _rows(db_pool)
    sheet.writes.clear()

    with pytest.raises(ValueError, match="no in amount in PEN"):
        await _correct(db_pool, sheet, row.id, direction="in", currency="PEN", amount="5.00")

    assert sheet.writes == []
    (stored,) = await _rows(db_pool)
    assert (stored.in_pen, stored.out_pen) == (None, Decimal("10.00"))
