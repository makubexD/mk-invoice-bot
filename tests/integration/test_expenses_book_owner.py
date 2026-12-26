"""R-G17: the owner's rows are recorded, told apart by occurrence, and retired when they leave the sheet."""

from dataclasses import replace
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
from invoicebot.modules.expenses import book, book_owner, expenses
from invoicebot.modules.expenses.records import BookRow, NewExpense, NewPayment
from invoicebot.modules.expenses.settings import Account, BookSettings

pytestmark = pytest.mark.asyncio(loop_scope="session")

Pool = AsyncConnectionPool[AsyncConnection[Any]]

NOW = datetime(2026, 12, 2, 9, 0, tzinfo=UTC)
ACCOUNT = Account(code="BA-PEN", name="Banco A soles", currency="PEN", sheet_code="BCP S/")
BOOK = BookSettings(spreadsheet_id="book-sheet-id", tab="2026", first_row=7)
FIRST_FREE_ROW = 10


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def _clean(db_pool: Pool) -> None:
    async with db_pool.connection() as conn:
        await clear_expenses(conn)
        await clear_catalog(conn)


def _grid(sheet: FakeSheet) -> dict[int, list[Any]]:
    return sheet.grid[("book-sheet-id", "2026")]


def _owner(sheet: FakeSheet, row: int, concept: str, day: str = "01/12/2026", amount: str = "10.00") -> None:
    sheet.seed("book-sheet-id", "2026", row, ["BCP S/", day, concept, Decimal(amount), None, None, None])


def _remove(sheet: FakeSheet, row: int) -> None:
    del _grid(sheet)[row]


def _insert(sheet: FakeSheet, row: int, concept: str) -> None:
    grid = _grid(sheet)
    for number in sorted((n for n in grid if n >= row), reverse=True):
        grid[number + 1] = grid.pop(number)
    _owner(sheet, row, concept)


async def _sync(db_pool: Pool, sheet: FakeSheet) -> book_owner.OwnerSync:
    return await book_owner.sync_owner_rows(db_pool.connection, sheet, BOOK, NOW)


async def _rows(db_pool: Pool) -> list[BookRow]:
    async with db_pool.connection() as conn, conn.cursor(row_factory=class_row(BookRow)) as cur:
        await cur.execute("SELECT * FROM expenses_book_rows ORDER BY id")
        return await cur.fetchall()


async def _open_expense(
    db_pool: Pool, sheet: FakeSheet, *, append: bool = False, name: str = "Grifo Sur", month: int = 11
) -> int:
    """Open G-2026-<month>-14 (``14_Grifo Sur``); with ``append`` its row goes to the sheet."""
    async with db_pool.connection() as conn:
        party_id = await add_party(conn, name)
        new = NewExpense(
            year=2026,
            month=month,
            folder_nns=frozenset(range(1, 14)),
            party_id=party_id,
            short_name=name,
            category_id=await category_id(conn, "Combustible"),
            invoice_expected=True,
            payment=NewPayment(Decimal("1200.00"), "PEN", date(2026, month, 14), ACCOUNT, None),
        )
        expense_id = (await expenses.open_expense(conn, new, actor="ana", now=NOW)).id
    if append:
        await book.append_pending(db_pool.connection, sheet, BOOK, NOW)
    return expense_id


async def test_sync_records_the_owner_rows_once(db_pool: Pool) -> None:
    """R-G17: three typed rows become three owner rows; a second run adds nothing."""
    sheet = FakeSheet()
    for row, concept in ((7, "ITF"), (8, "TRANSFERENCIA CLIENTE"), (9, "COMISION")):
        _owner(sheet, row, concept)
    assert (await _sync(db_pool, sheet)).added == 3
    rows = await _rows(db_pool)
    assert [(r.origin, r.occurrence, r.sheet_row) for r in rows] == [
        ("owner", 1, 7),
        ("owner", 1, 8),
        ("owner", 1, 9),
    ]
    assert (await _sync(db_pool, sheet)).added == 0


async def test_sync_numbers_identical_rows_and_retires_the_later_one(db_pool: Pool) -> None:
    """R-G17: two equal rows are occurrences 1 and 2; removing one retires occurrence 2, once."""
    sheet = FakeSheet()
    _owner(sheet, 7, "ITF")
    _owner(sheet, 8, "ITF")
    await _sync(db_pool, sheet)
    assert [r.occurrence for r in await _rows(db_pool)] == [1, 2]
    _remove(sheet, 8)
    result = await _sync(db_pool, sheet)
    assert [(r.occurrence, r.state) for r in result.gone] == [(2, "present")]
    assert [(r.occurrence, r.state) for r in await _rows(db_pool)] == [(1, "present"), (2, "gone")]
    assert (await _sync(db_pool, sheet)).gone == []


async def test_sync_gives_a_retyped_row_a_new_occurrence(db_pool: Pool) -> None:
    """R-G17: a row typed again after it was removed is occurrence 2, with no unique violation."""
    sheet = FakeSheet()
    _owner(sheet, 7, "ITF")
    await _sync(db_pool, sheet)
    _remove(sheet, 7)
    await _sync(db_pool, sheet)
    _owner(sheet, 7, "ITF")
    assert (await _sync(db_pool, sheet)).added == 1
    first, second = await _rows(db_pool)
    assert (first.state, second.state, second.occurrence) == ("gone", "present", 2)
    assert second.idem_key == f"{first.idem_key.rpartition('#')[0]}#2"


async def test_sync_follows_a_bot_row_when_the_owner_inserts_above(db_pool: Pool) -> None:
    """R-G17: the bot row moves from 10 to 11; the inserted row is the one new owner row."""
    sheet = FakeSheet()
    for row in (7, 8, 9):
        _owner(sheet, row, f"concept {row}")
    await _open_expense(db_pool, sheet, append=True)
    await _sync(db_pool, sheet)
    _insert(sheet, 8, "inserted")
    assert (await _sync(db_pool, sheet)).added == 1
    bot = next(r for r in await _rows(db_pool) if r.origin == "bot")
    assert (bot.state, bot.sheet_row) == ("present", FIRST_FREE_ROW + 1)


async def test_sync_reports_a_removed_bot_row_once(db_pool: Pool) -> None:
    """R-G17: a bot row the owner deleted becomes gone, once."""
    sheet = FakeSheet()
    await _open_expense(db_pool, sheet, append=True)
    _remove(sheet, 7)
    assert [r.origin for r in (await _sync(db_pool, sheet)).gone] == ["bot"]
    assert (await _sync(db_pool, sheet)).gone == []
    assert (await _rows(db_pool))[0].state == "gone"


async def test_sync_gives_an_equal_owner_row_to_the_owner(db_pool: Pool) -> None:
    """R-G17: the bot row keeps its position; the equal row below is owner occurrence 1."""
    sheet = FakeSheet()
    await _open_expense(db_pool, sheet, append=True)
    bot = (await _rows(db_pool))[0]
    sheet.seed("book-sheet-id", "2026", 8, book.row_values(bot))
    assert (await _sync(db_pool, sheet)).added == 1
    bot_after, owner = await _rows(db_pool)
    assert (bot_after.sheet_row, owner.origin, owner.occurrence, owner.sheet_row) == (7, "owner", 1, 8)


async def test_sync_links_a_row_that_names_a_bot_expense(db_pool: Pool) -> None:
    """R-G17: same number and name within two months; a later month or another number is not linked."""
    sheet = FakeSheet()
    expense_id = await _open_expense(db_pool, sheet)
    _owner(sheet, 7, "(14_GRIFO SUR) -- F001-123", day="02/12/2026")
    _owner(sheet, 8, "(14_GRIFO SUR) -- F001-123", day="15/02/2027")
    _owner(sheet, 9, "(15_Grifo Sur) -- F001-123", day="02/12/2026")
    await _sync(db_pool, sheet)
    owners = [r for r in await _rows(db_pool) if r.origin == "owner"]
    assert [(r.sheet_row, r.expense_id, r.payment_id) for r in owners] == [
        (7, expense_id, None),
        (8, None, None),
        (9, None, None),
    ]


async def test_sync_records_a_row_with_text_instead_of_a_date(db_pool: Pool) -> None:
    """R-G17: ``pendiente`` is not a date; the row is kept with no row_date."""
    sheet = FakeSheet()
    _owner(sheet, 7, "ITF", day="pendiente")
    await _sync(db_pool, sheet)
    (row,) = await _rows(db_pool)
    assert (row.row_date, row.date_text) == (None, "pendiente")


async def test_sync_waits_while_an_append_is_unresolved(db_pool: Pool) -> None:
    """R-G17: a pending bot row with a chosen sheet row means skip, with no read."""
    sheet = FakeSheet()
    await _open_expense(db_pool, sheet)
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE expenses_book_rows SET sheet_row = 30")
    sheet.fail("read")
    result = await _sync(db_pool, sheet)
    assert (result.skipped, result.added, result.gone) == (True, 0, [])


async def test_sync_leaves_equal_rows_alone_when_the_bot_row_cannot_be_told_apart(db_pool: Pool) -> None:
    """R-G17, R-G16: after a shift, a bot row equal to an owner row above it is not moved onto that row."""
    sheet = FakeSheet()
    await _open_expense(db_pool, sheet)
    bot = (await _rows(db_pool))[0]
    sheet.seed("book-sheet-id", "2026", 7, book.row_values(replace(bot, sheet_row=7)))
    _owner(sheet, 8, "ITF", day="01/11/2026")
    await _sync(db_pool, sheet)
    await book.append_pending(db_pool.connection, sheet, BOOK, NOW)
    _insert(sheet, 3, "COMISION")
    result = await _sync(db_pool, sheet)
    rows = await _rows(db_pool)
    bot_after = next(r for r in rows if r.origin == "bot")
    assert (bot_after.state, bot_after.sheet_row) == ("present", 9)
    equal_owner = next(r for r in rows if r.origin == "owner" and r.concept == bot.concept)
    assert equal_owner.state == "present"
    assert result.gone == []


async def test_sync_retires_the_bot_row_when_one_of_three_equal_lines_goes(db_pool: Pool) -> None:
    """R-G17: the lines left cannot be told apart from the owner's, so the bot's record is the one retired."""
    sheet = FakeSheet()
    await _open_expense(db_pool, sheet)
    bot = (await _rows(db_pool))[0]
    for row in (7, 8):
        sheet.seed("book-sheet-id", "2026", row, book.row_values(replace(bot, sheet_row=row)))
    _owner(sheet, 9, "ITF", day="01/11/2026")
    await _sync(db_pool, sheet)
    await book.append_pending(db_pool.connection, sheet, BOOK, NOW)
    _insert(sheet, 3, "COMISION")
    await _sync(db_pool, sheet)
    _remove(sheet, 11)
    result = await _sync(db_pool, sheet)
    assert [r.origin for r in result.gone] == ["bot"]
    present_equal = [r for r in await _rows(db_pool) if r.state == "present" and r.concept == bot.concept]
    assert [r.origin for r in present_equal] == ["owner", "owner"]


async def test_sync_retires_a_bot_row_when_two_owner_rows_hold_its_equal_lines(db_pool: Pool) -> None:
    """R-G17: with the bot's line emptied, two present owner rows account for every equal line."""
    sheet = FakeSheet()
    await _open_expense(db_pool, sheet)
    bot = (await _rows(db_pool))[0]
    for row in (7, 8):
        sheet.seed("book-sheet-id", "2026", row, book.row_values(replace(bot, sheet_row=row)))
    await _sync(db_pool, sheet)
    await book.append_pending(db_pool.connection, sheet, BOOK, NOW)
    _remove(sheet, 9)
    result = await _sync(db_pool, sheet)
    rows = await _rows(db_pool)
    owners = [r for r in rows if r.origin == "owner"]
    assert [r.origin for r in result.gone] == ["bot"]
    assert [r.state for r in owners] == ["present", "present"]
    assert next(r for r in rows if r.origin == "bot").state == "gone"


async def test_sync_retires_a_bot_row_when_one_owner_row_holds_its_equal_line(db_pool: Pool) -> None:
    """R-G17: with the bot's line emptied, one present owner row accounts for the equal line."""
    sheet = FakeSheet()
    await _open_expense(db_pool, sheet)
    bot = (await _rows(db_pool))[0]
    sheet.seed("book-sheet-id", "2026", 7, book.row_values(replace(bot, sheet_row=7)))
    await _sync(db_pool, sheet)
    await book.append_pending(db_pool.connection, sheet, BOOK, NOW)
    _remove(sheet, 8)
    result = await _sync(db_pool, sheet)
    rows = await _rows(db_pool)
    assert [r.origin for r in result.gone] == ["bot"]
    assert next(r for r in rows if r.origin == "owner").state == "present"
    assert next(r for r in rows if r.origin == "bot").state == "gone"


async def test_sync_records_a_hand_typed_equal_row_after_a_shift(db_pool: Pool) -> None:
    """R-G17: a row typed equal to a shifted bot row is added as a new owner occurrence."""
    sheet = FakeSheet()
    await _open_expense(db_pool, sheet)
    bot = (await _rows(db_pool))[0]
    sheet.seed("book-sheet-id", "2026", 7, book.row_values(replace(bot, sheet_row=7)))
    _owner(sheet, 8, "ITF")
    await _sync(db_pool, sheet)
    await book.append_pending(db_pool.connection, sheet, BOOK, NOW)
    _insert(sheet, 3, "COMISION")
    await _sync(db_pool, sheet)
    sheet.seed("book-sheet-id", "2026", 11, book.row_values(replace(bot, sheet_row=11)))
    result = await _sync(db_pool, sheet)
    assert (result.added, result.gone) == (1, [])


async def test_sync_keeps_a_noted_owner_row_equal_to_the_shifted_bot_row(db_pool: Pool) -> None:
    """R-G17: an equal owner row noted in K below a shifted bot row is not taken for the bot row."""
    sheet = FakeSheet()
    await _open_expense(db_pool, sheet)
    bot = (await _rows(db_pool))[0]
    sheet.seed("book-sheet-id", "2026", 7, book.row_values(replace(bot, sheet_row=7)))
    _owner(sheet, 8, "ITF")
    await _sync(db_pool, sheet)
    await book.append_pending(db_pool.connection, sheet, BOOK, NOW)
    _insert(sheet, 3, "COMISION")
    await _sync(db_pool, sheet)
    values = book.row_values(replace(bot, sheet_row=11))
    values.extend([None] * (10 - len(values)))
    values.append("nota")
    sheet.seed("book-sheet-id", "2026", 11, values)
    await _sync(db_pool, sheet)
    noted = next(r for r in await _rows(db_pool) if r.origin == "owner" and r.tag == "nota")
    result = await _sync(db_pool, sheet)
    assert (result.added, result.gone) == (0, [])
    assert next(r for r in await _rows(db_pool) if r.id == noted.id).state == "present"


async def test_sync_keeps_two_identical_bot_rows_when_the_owner_inserts_above(db_pool: Pool) -> None:
    """R-G17: two equal bot rows shifted down are both kept, with no owner row or gone row for them."""
    sheet = FakeSheet()
    expense_id = await _open_expense(db_pool, sheet)
    async with db_pool.connection() as conn:
        expense = await expenses.get(conn, expense_id)
        assert expense is not None
        await expenses.record_payment(
            conn,
            expense,
            NewPayment(Decimal("1200.00"), "PEN", date(2026, 11, 14), ACCOUNT, None),
            actor="ana",
            now=NOW,
        )
    await book.append_pending(db_pool.connection, sheet, BOOK, NOW)
    _insert(sheet, 3, "COMISION")
    result = await _sync(db_pool, sheet)
    rows = await _rows(db_pool)
    bots = [r for r in rows if r.origin == "bot"]
    assert len(bots) == 2
    assert [r.state for r in bots] == ["present", "present"]
    assert result.gone == []
    assert not [r for r in rows if r.origin == "owner" and r.concept == bots[0].concept]


async def test_sync_links_a_row_to_the_latest_matching_month(db_pool: Pool) -> None:
    """R-G17: the same number and name in two months links to the one nearest the row's month."""
    sheet = FakeSheet()
    await _open_expense(db_pool, sheet, month=10)
    newer = await _open_expense(db_pool, sheet, month=11)
    _owner(sheet, 7, "(14_GRIFO SUR) -- F001-123", day="05/11/2026")
    await _sync(db_pool, sheet)
    owners = [r for r in await _rows(db_pool) if r.origin == "owner"]
    assert len(owners) == 1
    assert owners[0].expense_id == newer


async def test_a_held_book_row_does_not_stop_the_owner_sync(db_pool: Pool) -> None:
    """R-G15, R-G17: a row written then changed is held; owner rows are still recorded."""
    sheet = FakeSheet()
    await _open_expense(db_pool, sheet)
    sheet.after_write = lambda: sheet.seed("book-sheet-id", "2026", 7, ["owner", "01/12/2026", "typed over"])
    assert (await book.append_pending(db_pool.connection, sheet, BOOK, NOW)).stopped
    sheet.after_write = None
    _owner(sheet, 9, "ITF")
    result = await _sync(db_pool, sheet)
    assert result.skipped is False
    assert result.added == 2


async def test_a_pending_row_in_another_tab_does_not_stop_the_owner_sync(db_pool: Pool) -> None:
    """R-G17: only a pending bot row of the configured book makes the owner sync wait."""
    sheet = FakeSheet()
    await _open_expense(db_pool, sheet)
    async with db_pool.connection() as conn:
        await conn.execute(
            "UPDATE expenses_book_rows SET sheet_row = 30, spreadsheet_id = %s, tab = '2025'",
            (BOOK.spreadsheet_id,),
        )
    _owner(sheet, 9, "ITF")

    result = await _sync(db_pool, sheet)

    assert (result.skipped, result.added) == (False, 1)


async def test_an_unfinished_correction_on_an_owner_line_leaves_the_owner_row_present(
    db_pool: Pool,
) -> None:
    """R-G17: an unfinished correction never claims a line a present owner row accounts for."""
    sheet = FakeSheet()
    _owner(sheet, 7, "Cliente COT-2", day="14/11/2026", amount="250.00")
    await _sync(db_pool, sheet)
    old = book.NewIncome(ACCOUNT, date(2026, 11, 14), Decimal("100.00"), "PEN", "Cliente COT-1")
    new = book.NewIncome(ACCOUNT, date(2026, 11, 14), Decimal("250.00"), "PEN", "Cliente COT-2")
    async with db_pool.connection() as conn:
        row_id = await book.record_income(conn, old, ref="r1", actor="bot", now=NOW)
    await book.append_pending(db_pool.connection, sheet, BOOK, NOW)
    sheet.after_write = lambda: sheet.fail("read")
    with pytest.raises(StorageUnavailable):
        await book.correct_income(db_pool.connection, sheet, BOOK, row_id, new, actor="bot", now=NOW)
    sheet.after_write = None
    del _grid(sheet)[8]

    await _sync(db_pool, sheet)

    owner = next(r for r in await _rows(db_pool) if r.origin == "owner")
    assert (owner.state, owner.sheet_row) == ("present", 7)


async def test_sync_of_a_bot_row_whose_concept_was_linked_by_the_filing_tool_bot_gone_owner_added(
    db_pool: Pool,
) -> None:
    """R-G17: linked column C leaves the bot row unmatched, so the first sync marks it gone and adds a
    linked owner row keeping the sheet concept; the second sync changes nothing."""
    sheet = FakeSheet()
    expense_id = await _open_expense(db_pool, sheet, append=True)
    bot = next(r for r in await _rows(db_pool) if r.origin == "bot")
    assert bot.sheet_row is not None
    _grid(sheet)[bot.sheet_row][2] = "(14_Grifo Sur) -- FE07-35196"
    writes_before = len(sheet.writes)

    first = await _sync(db_pool, sheet)
    after_first = await _rows(db_pool)
    assert (first.added, [(r.origin, r.state) for r in first.gone]) == (1, [("bot", "present")])
    assert len(sheet.writes) == writes_before
    assert _grid(sheet)[bot.sheet_row][2] == "(14_Grifo Sur) -- FE07-35196"
    assert [(r.origin, r.state, r.occurrence, r.sheet_row) for r in after_first] == [
        ("bot", "gone", 1, bot.sheet_row),
        ("owner", "present", 1, bot.sheet_row),
    ]
    owner = after_first[1]
    assert (owner.concept, owner.expense_id) == ("(14_Grifo Sur) -- FE07-35196", expense_id)
    assert (owner.parsed_nn, owner.parsed_name, owner.parsed_doc) == (14, "Grifo Sur", "FE07-35196")

    second = await _sync(db_pool, sheet)
    assert (second.added, second.gone, second.skipped) == (0, [], False)
    assert [(r.origin, r.state) for r in await _rows(db_pool)] == [
        ("bot", "gone"),
        ("owner", "present"),
    ]
    assert len(sheet.writes) == writes_before


async def test_sync_is_refused_while_the_book_is_being_filed(db_pool: Pool) -> None:
    """R-9.16: with the exclusive filing lock held, the owner sync raises BookLocked and writes nothing."""
    sheet = FakeSheet()
    _owner(sheet, 7, "ITF")
    async with hold(db_pool, BOOK_FILING_LOCK) as acquired:
        assert acquired
        with pytest.raises(BookLocked):
            await _sync(db_pool, sheet)
        assert await _rows(db_pool) == []
        assert not sheet.writes
    assert (await _sync(db_pool, sheet)).added == 1


async def test_correct_amount_is_refused_while_the_book_is_being_filed(db_pool: Pool) -> None:
    """R-9.16: with the exclusive filing lock held, correct_amount raises BookLocked and writes nothing."""
    sheet = FakeSheet()
    _owner(sheet, 7, "ITF", amount="10.00")
    await _sync(db_pool, sheet)
    (row,) = await _rows(db_pool)
    fix = book_owner.AmountCorrection(row.id, "in", "PEN", Decimal("12.00"))
    async with hold(db_pool, BOOK_FILING_LOCK) as acquired:
        assert acquired
        with pytest.raises(BookLocked):
            await book_owner.correct_amount(db_pool.connection, sheet, BOOK, fix, actor="ana", now=NOW)
        assert not sheet.writes
        assert (await _rows(db_pool))[0].in_pen == Decimal("10.00")
        assert Decimal(str(_grid(sheet)[7][3])) == Decimal("10.00")
    assert (
        await book_owner.correct_amount(db_pool.connection, sheet, BOOK, fix, actor="ana", now=NOW)
        == "corrected"
    )
    assert (await _rows(db_pool))[0].in_pen == Decimal("12.00")
    assert Decimal(str(_grid(sheet)[7][3])) == Decimal("12.00")
