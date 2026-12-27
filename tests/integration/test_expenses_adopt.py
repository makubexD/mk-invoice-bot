"""R-G71, E-D868: adopting hand-typed book rows makes one expense and adds no book row."""

from collections.abc import AsyncIterator
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any
from uuid import uuid4

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg.rows import class_row
from psycopg_pool import AsyncConnectionPool

from integration.catalog_db import clear_catalog
from integration.expenses_db import add_party, category_id, clear_expenses
from invoicebot.modules.bank import api as bank_api
from invoicebot.modules.expenses import expenses
from invoicebot.modules.expenses.records import AdoptedExpense, BookRow
from invoicebot.modules.expenses.settings import Account

pytestmark = pytest.mark.asyncio(loop_scope="session")

Pool = AsyncConnectionPool[AsyncConnection[Any]]
Conn = AsyncConnection[Any]

NOW = datetime(2026, 12, 27, 15, 0, tzinfo=UTC)
ACCOUNT = Account(code="BA-PEN", name="Banco A soles", currency="PEN", sheet_code="BCP S/")


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def _clean(db_pool: Pool) -> None:
    async with db_pool.connection() as conn:
        await clear_expenses(conn)
        await clear_catalog(conn)


@pytest_asyncio.fixture(loop_scope="session")
async def conn(db_pool: Pool) -> AsyncIterator[Conn]:
    """Yield a connection whose writes are all rolled back."""
    async with db_pool.connection() as connection, connection.transaction(force_rollback=True):
        yield connection


async def _row(conn: Conn, amount: str = "118.00", day: int = 5) -> BookRow:
    cur = await conn.execute(
        "INSERT INTO expenses_book_rows (origin, idem_key, sheet_code, row_date, date_text, "
        "concept, out_pen, state, kind, sheet_row) "
        "VALUES ('owner', %s, 'BCP S/', %s, 'x', '(07_Acme) -- FACTURA PENDIENTE', %s, "
        "'present', 'expense', 9) "
        "RETURNING id",
        (uuid4().hex, date(2026, 12, day), Decimal(amount)),
    )
    [(row_id,)] = await cur.fetchall()
    return await _read(conn, row_id)


async def _read(conn: Conn, row_id: int) -> BookRow:
    async with conn.cursor(row_factory=class_row(BookRow)) as cur:
        await cur.execute("SELECT * FROM expenses_book_rows WHERE id = %s", (row_id,))
        row = await cur.fetchone()
    assert row is not None
    return row


async def _new(conn: Conn, *, nn: int | None = None) -> AdoptedExpense:
    cur = await conn.execute("SELECT id FROM catalog_parties WHERE short_name = 'Acme'")
    found = await cur.fetchone()
    party = int(found[0]) if found else await add_party(conn, "Acme")
    return AdoptedExpense(
        year=2026,
        month=12,
        nn=nn,
        folder_nns=frozenset(),
        party_id=party,
        category_id=await category_id(conn, "Combustible"),
        short_name="Acme",
        folder_name="07_Acme" if nn == 7 else None,
        folder_id="folder-1" if nn == 7 else None,
        account=ACCOUNT,
        invoice_expected=True,
    )


async def _count(conn: Conn, table: str) -> int:
    cur = await conn.execute(f"SELECT count(*) FROM {table}")  # noqa: S608  fixed names in this file
    return int((await cur.fetchone() or (0,))[0])


async def test_one_row_makes_one_expense_one_payment_and_no_book_row(conn: Conn) -> None:
    """R-G71: the row is tied to the expense; nothing new is written to the book."""
    row = await _row(conn)

    expense = await expenses.adopt_hand_rows(conn, [row], await _new(conn, nn=7), actor="ana", now=NOW)

    assert (expense.nn, expense.adopted, expense.folder_name, expense.folder_id) == (
        7,
        True,
        "07_Acme",
        "folder-1",
    )
    assert await _count(conn, "expenses_book_rows") == 1
    assert [(p.amount, p.currency, p.paid_on) for p in await expenses.payments(conn, expense.id)] == [
        (Decimal("118.00"), "PEN", date(2026, 12, 5))
    ]
    assert (await _read(conn, row.id)).expense_id == expense.id
    assert await expenses.is_adopted(conn, expense.id)


async def test_two_rows_make_one_expense_with_two_payments(conn: Conn) -> None:
    """R-G70: one invoice paid by two rows is one expense with a payment per row."""
    first, second = await _row(conn, "100.00"), await _row(conn, "18.00", 6)

    expense = await expenses.adopt_hand_rows(conn, [first, second], await _new(conn), actor="ana", now=NOW)

    assert len(await expenses.payments(conn, expense.id)) == 2
    assert [r.id for r in await expenses.book_rows(conn, expense.id)] == [first.id, second.id]
    assert await _count(conn, "expenses_expenses") == 1


async def test_a_row_adopted_twice_raises_and_leaves_nothing(conn: Conn) -> None:
    """R-G71: the second adoption of a row refuses and the transaction stays usable."""
    row = await _row(conn)
    await expenses.adopt_hand_rows(conn, [row], await _new(conn), actor="ana", now=NOW)

    with pytest.raises(expenses.RowChanged):
        await expenses.adopt_hand_rows(conn, [row], await _new(conn), actor="ana", now=NOW)

    assert await _count(conn, "expenses_expenses") == 1


async def test_a_taken_folder_number_raises(conn: Conn) -> None:
    """R-G71, GA-677: a number already an expense of the month is refused."""
    await expenses.adopt_hand_rows(conn, [await _row(conn)], await _new(conn, nn=7), actor="ana", now=NOW)

    with pytest.raises(expenses.NumberTaken):
        await expenses.adopt_hand_rows(conn, [await _row(conn)], await _new(conn, nn=7), actor="ana", now=NOW)

    assert await _count(conn, "expenses_expenses") == 1


async def test_no_folder_takes_the_next_number(conn: Conn) -> None:
    """R-G71: without a hand folder the month's next number names the expense."""
    expense = await expenses.adopt_hand_rows(conn, [await _row(conn)], await _new(conn), actor="ana", now=NOW)

    assert (expense.nn, expense.folder_name, expense.folder_id) == (1, "01_Acme", None)


async def test_undoing_an_adoption_frees_the_rows(conn: Conn) -> None:
    """R-G71: "Cancelar" removes the expense and its payment; the row is free again."""
    row = await _row(conn)
    expense = await expenses.adopt_hand_rows(conn, [row], await _new(conn), actor="ana", now=NOW)

    await expenses.unadopt_hand_rows(conn, expense.id, actor="ana", now=NOW)

    assert (await _read(conn, row.id)).expense_id is None
    assert [
        await _count(conn, t) for t in ("expenses_expenses", "expenses_payments", "expenses_documents")
    ] == [0] * 3


async def test_undoing_after_a_filed_document_raises(conn: Conn) -> None:
    """R-G71: with a filed document the adoption stays."""
    expense = await expenses.adopt_hand_rows(conn, [await _row(conn)], await _new(conn), actor="ana", now=NOW)
    await conn.execute(
        "UPDATE expenses_documents SET file_id = 'f', file_name = 'x.pdf' WHERE expense_id = %s",
        (expense.id,),
    )

    with pytest.raises(expenses.AlreadyFiled):
        await expenses.unadopt_hand_rows(conn, expense.id, actor="ana", now=NOW)

    assert await expenses.is_adopted(conn, expense.id)


async def test_a_bank_line_linked_to_the_row_stays_linked(conn: Conn) -> None:
    """R-G71, E-D865: the row id never changes, so its bank line keeps its row."""
    row = await _row(conn)
    await conn.execute(
        "INSERT INTO bank_lines (account_code, year, month, nn, day, description, direction, amount) "
        "VALUES ('BA-PEN', 2026, 12, 1, %s, 'pago', 'out', 118.00)",
        (date(2026, 12, 5),),
    )
    assert await bank_api.link_line(conn, ("BA-PEN", 2026, 12, 1), row.id)

    await expenses.adopt_hand_rows(conn, [row], await _new(conn), actor="ana", now=NOW)

    cur = await conn.execute("SELECT book_row_id FROM bank_lines WHERE nn = 1")
    assert await cur.fetchall() == [(row.id,)]
