"""R-G74: joining two expenses moves payments, documents and rows in one transaction."""

from collections.abc import AsyncIterator
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from integration.catalog_db import clear_catalog
from integration.expenses_db import add_party, category_id, clear_expenses
from invoicebot.modules.expenses import changes, expenses
from invoicebot.modules.expenses.changes import ExpenseMoved
from invoicebot.modules.expenses.records import Expense, NewExpense, NewPayment
from invoicebot.modules.expenses.settings import Account

pytestmark = pytest.mark.asyncio(loop_scope="session")

Pool = AsyncConnectionPool[AsyncConnection[Any]]
Conn = AsyncConnection[Any]

NOW = datetime(2026, 12, 27, 15, 0, tzinfo=UTC)
PEN = Account(code="BA-PEN", name="Banco A soles", currency="PEN", sheet_code="BCP S/")
USD = Account(code="BA-USD", name="Banco A dolares", currency="USD", sheet_code="BCP $")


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


async def _open(conn: Conn, vendor: str = "Acme", *, account: Account = PEN) -> Expense:
    cur = await conn.execute("SELECT id FROM catalog_parties WHERE short_name = %s", (vendor,))
    found = await cur.fetchone()
    party = int(found[0]) if found else await add_party(conn, vendor)
    payment = NewPayment(Decimal("100.00"), account.currency, date(2026, 12, 5), account, None)
    new = NewExpense(
        2026,
        12,
        frozenset(),
        party,
        vendor,
        await category_id(conn, "Combustible"),
        invoice_expected=True,
        payment=payment,
    )
    return await expenses.open_expense(conn, new, actor="ana", now=NOW)


async def _set(conn: Conn, expense: Expense, sql: str) -> None:
    await conn.execute(f"UPDATE expenses_expenses SET {sql} WHERE id = %s", (expense.id,))  # noqa: S608


async def _cancel(conn: Conn, expense: Expense) -> None:
    await _set(conn, expense, "state = 'cancelled', cancelled_at = now()")


async def _invoice(conn: Conn, expense: Expense, currency: str = "PEN") -> None:
    await _set(
        conn,
        expense,
        f"invoice_state = 'filed', invoice_doc = 'F001-1', invoice_file_id = 'f1', invoice_total = 118, "
        f"invoice_currency = '{currency}'",
    )


async def _count(conn: Conn, table: str, expense: Expense) -> int:
    cur = await conn.execute(f"SELECT count(*) FROM {table} WHERE expense_id = %s", (expense.id,))  # noqa: S608
    return int((await cur.fetchone() or (0,))[0])


async def test_payments_documents_and_rows_pass_to_the_survivor(conn: Conn) -> None:
    """R-G74: everything but the invoice placeholder moves; the other expense is closed and recorded."""
    first, second = await _open(conn), await _open(conn)

    kept = await changes.join(conn, first.id, second.id, actor="ana", now=NOW)

    assert kept.id == first.id
    assert await _count(conn, "expenses_payments", first) == 2
    assert await _count(conn, "expenses_payments", second) == 0
    assert await _count(conn, "expenses_book_rows", first) == 2
    cur = await conn.execute("SELECT kind FROM expenses_documents WHERE expense_id = %s", (second.id,))
    assert await cur.fetchall() == [("invoice",)]
    closed = await expenses.get(conn, second.id)
    assert closed is not None
    assert (closed.state, closed.cancelled_at) == ("cancelled", NOW)
    assert await expenses.joined_into(conn, second.id) == first.id
    cur = await conn.execute("SELECT count(*) FROM k_audit WHERE action = 'expenses_joined'")
    assert await cur.fetchall() == [(2,)]


async def test_pending_rows_take_the_survivors_concept(conn: Conn) -> None:
    """R-G74, R-G16: a row not yet on the sheet is renamed now; a row on the sheet waits for the sync."""
    first, second = await _open(conn), await _open(conn)
    await conn.execute(
        "UPDATE expenses_book_rows SET state = 'present', sheet_row = 9 WHERE expense_id = %s", (second.id,)
    )

    await changes.join(conn, first.id, second.id, actor="ana", now=NOW)

    cur = await conn.execute(
        "SELECT concept FROM expenses_book_rows WHERE expense_id = %s ORDER BY id", (first.id,)
    )
    concepts = [row[0] for row in await cur.fetchall()]
    assert len(concepts) == 2
    assert first.folder_name in concepts[0]
    assert second.folder_name in concepts[1]  # the row on the sheet keeps its text until the sync


async def test_a_second_call_raises_moved_and_changes_nothing(conn: Conn) -> None:
    """R-G74: a second press of "Unir" writes nothing."""
    first, second = await _open(conn), await _open(conn)
    await changes.join(conn, first.id, second.id, actor="ana", now=NOW)

    with pytest.raises(ExpenseMoved):
        await changes.join(conn, first.id, second.id, actor="ana", now=NOW)

    assert await _count(conn, "expenses_payments", first) == 2


async def test_a_failure_after_the_payments_move_rolls_everything_back(
    conn: Conn, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-G74: one transaction."""
    first, second = await _open(conn), await _open(conn)

    async def boom(*_: object, **__: object) -> None:
        raise RuntimeError("audit down")

    monkeypatch.setattr(changes, "audit_change", boom)

    with pytest.raises(RuntimeError):
        await changes.join(conn, first.id, second.id, actor="ana", now=NOW)

    assert await _count(conn, "expenses_payments", first) == 1
    assert await _count(conn, "expenses_payments", second) == 1
    assert await expenses.joined_into(conn, second.id) is None
    still = await expenses.get(conn, second.id)
    assert still is not None
    assert still.state == "open"


async def test_two_months_keep_each_rows_date(conn: Conn) -> None:
    """R-G74: an advance in one month and the rest in the next keep their dates."""
    first, second = await _open(conn), await _open(conn)
    await conn.execute(
        "UPDATE expenses_book_rows SET row_date = '2027-01-03' WHERE expense_id = %s", (second.id,)
    )

    await changes.join(conn, first.id, second.id, actor="ana", now=NOW)

    cur = await conn.execute(
        "SELECT row_date FROM expenses_book_rows WHERE expense_id = %s ORDER BY id", (first.id,)
    )
    assert [row[0] for row in await cur.fetchall()] == [date(2026, 12, 5), date(2027, 1, 3)]


async def test_a_bank_line_linked_to_a_moved_row_stays_linked(conn: Conn) -> None:
    """R-G74, E-D865: the row id never changes."""
    first, second = await _open(conn), await _open(conn)
    cur = await conn.execute("SELECT id FROM expenses_book_rows WHERE expense_id = %s", (second.id,))
    [(row_id,)] = await cur.fetchall()
    await conn.execute(
        "INSERT INTO bank_lines (account_code, year, month, nn, day, description, direction, amount, "
        "book_row_id) VALUES ('BA-PEN', 2026, 12, 1, %s, 'pago', 'out', 100.00, %s)",
        (date(2026, 12, 5), row_id),
    )

    await changes.join(conn, first.id, second.id, actor="ana", now=NOW)

    cur = await conn.execute("SELECT book_row_id FROM bank_lines WHERE nn = 1")
    assert await cur.fetchall() == [(row_id,)]


async def test_a_pending_row_of_the_closed_expense_is_renamed_now(conn: Conn) -> None:
    """R-G74, R-G16: a row no append has chosen a sheet row for takes the survivor's folder name."""
    first, second = await _open(conn), await _open(conn)

    await changes.join(conn, first.id, second.id, actor="ana", now=NOW)

    cur = await conn.execute("SELECT concept FROM expenses_book_rows WHERE expense_id = %s", (first.id,))
    assert all(first.folder_name in row[0] for row in await cur.fetchall())
