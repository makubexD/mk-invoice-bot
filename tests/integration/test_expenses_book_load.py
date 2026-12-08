"""R-G36: the first load records the book's rows once, whatever the owner sync did before or after."""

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
from invoicebot.modules.expenses import book, book_owner, expenses
from invoicebot.modules.expenses.records import BookRow, NewExpense, NewPayment
from invoicebot.modules.expenses.settings import Account, BookSettings

pytestmark = pytest.mark.asyncio(loop_scope="session")

Pool = AsyncConnectionPool[AsyncConnection[Any]]

NOW = datetime(2026, 12, 2, 9, 0, tzinfo=UTC)
ACCOUNT = Account(code="BA-PEN", name="Banco A soles", currency="PEN", sheet_code="BCP S/")
BOOK = BookSettings(spreadsheet_id="book-sheet-id", tab="2026", first_row=7)


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def _clean(db_pool: Pool) -> None:
    async with db_pool.connection() as conn:
        await clear_expenses(conn)
        await clear_catalog(conn)


def _typed(sheet: FakeSheet, row: int, concept: str, day: str = "01/12/2026", amount: Any = "10.00") -> None:
    value = Decimal(amount) if amount[0].isdigit() else amount
    sheet.seed("book-sheet-id", "2026", row, ["BCP S/", day, concept, value])


async def _sync(db_pool: Pool, sheet: FakeSheet, origin: book_owner.Origin) -> book_owner.OwnerSync:
    return await book_owner.sync_owner_rows(db_pool.connection, sheet, BOOK, NOW, origin)


async def _rows(db_pool: Pool) -> list[BookRow]:
    async with db_pool.connection() as conn, conn.cursor(row_factory=class_row(BookRow)) as cur:
        await cur.execute("SELECT * FROM expenses_book_rows ORDER BY id")
        return await cur.fetchall()


@pytest.mark.parametrize("order", [("backfill", "owner"), ("owner", "backfill"), ("backfill", "backfill")])
async def test_second_read_of_either_kind_adds_and_retires_nothing(
    db_pool: Pool, order: tuple[book_owner.Origin, book_owner.Origin]
) -> None:
    """R-G36: load then sync, sync then load and load twice record each row once."""
    sheet = FakeSheet()
    _typed(sheet, 7, "Alquiler")
    _typed(sheet, 8, "Alquiler")
    _typed(sheet, 9, "Luz")

    first = await _sync(db_pool, sheet, order[0])
    second = await _sync(db_pool, sheet, order[1])

    assert (first.added, second.added, second.gone) == (3, 0, [])
    rows = await _rows(db_pool)
    assert [(r.origin, r.concept, r.occurrence) for r in rows] == [
        (order[0], "Alquiler", 1),
        (order[0], "Alquiler", 2),
        (order[0], "Luz", 1),
    ]


async def test_load_keeps_the_sheet_order_of_the_rows(db_pool: Pool) -> None:
    """R-G37: equal rows split by another one are still recorded in the sheet's order."""
    sheet = FakeSheet()
    for row, concept in enumerate(("Taxi", "Luz", "Taxi"), start=7):
        _typed(sheet, row, concept)

    await _sync(db_pool, sheet, "backfill")

    assert [r.sheet_row for r in await _rows(db_pool)] == [7, 8, 9]


async def test_load_does_not_duplicate_a_row_the_bot_wrote(db_pool: Pool) -> None:
    """R-G36: a payment the bot appended stays its one row."""
    sheet = FakeSheet()
    async with db_pool.connection() as conn:
        new = NewExpense(
            year=2026,
            month=11,
            folder_nns=frozenset(),
            party_id=await add_party(conn, "Grifo Sur"),
            short_name="Grifo Sur",
            category_id=await category_id(conn, "Combustible"),
            invoice_expected=True,
            payment=NewPayment(Decimal("1200.00"), "PEN", date(2026, 11, 14), ACCOUNT, None),
        )
        await expenses.open_expense(conn, new, actor="ana", now=NOW)
    await book.append_pending(db_pool.connection, sheet, BOOK, NOW)

    result = await _sync(db_pool, sheet, "backfill")

    assert (result.read, result.added, result.gone) == (1, 0, [])
    assert [r.origin for r in await _rows(db_pool)] == ["bot"]


async def test_load_stores_and_names_the_rows_it_cannot_fully_read(db_pool: Pool) -> None:
    """R-G36: a bad date, a text amount and a huge one are kept and named by row number."""
    sheet = FakeSheet()
    _typed(sheet, 7, "bien")
    _typed(sheet, 8, "sin fecha", day="ayer")
    _typed(sheet, 9, "texto", amount="diez")
    _typed(sheet, 10, "enorme", amount="100000000000")
    sheet.seed("book-sheet-id", "2026", 11, [None] * 7 + [Decimal("5.00")])

    result = await _sync(db_pool, sheet, "backfill")

    assert (result.read, result.added, result.unreadable) == (4, 4, (8, 9, 10))
    assert [(r.date_text, r.in_pen) for r in await _rows(db_pool)] == [
        ("01/12/2026", Decimal("10.00")),
        ("ayer", Decimal("10.00")),
        ("01/12/2026", None),
        ("01/12/2026", None),
    ]
