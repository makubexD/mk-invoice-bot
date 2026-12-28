"""R-G74: which two expenses may be joined, and which one stays."""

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
from invoicebot.modules.expenses.changes import ExpenseMoved, JoinRefused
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


async def _join_ids(conn: Conn, pressed: Expense, other: Expense) -> tuple[int, int]:
    kept, closed = await changes.join_plan(conn, pressed.id, other.id)
    return kept.id, closed.id


async def test_neither_invoiced_keeps_the_pressed_one(conn: Conn) -> None:
    """R-G74: with no invoice on either, the card's expense stays."""
    first, second = await _open(conn), await _open(conn)

    assert await _join_ids(conn, first, second) == (first.id, second.id)
    assert await _join_ids(conn, second, first) == (second.id, first.id)


async def test_the_one_with_the_invoice_stays_whichever_is_pressed(conn: Conn) -> None:
    """R-G74: the invoice never moves."""
    first, second = await _open(conn), await _open(conn)
    await _invoice(conn, first)

    assert await _join_ids(conn, first, second) == (first.id, second.id)
    assert await _join_ids(conn, second, first) == (first.id, second.id)


async def test_the_one_waiting_for_an_invoice_stays_over_one_that_needs_none(conn: Conn) -> None:
    """E-D870: ``missing`` outranks ``not_applicable``."""
    first, second = await _open(conn), await _open(conn)
    await _set(conn, first, "invoice_state = 'not_applicable'")

    assert await _join_ids(conn, first, second) == (second.id, first.id)


async def test_a_dollar_invoice_paid_in_soles_on_both_is_allowed(conn: Conn) -> None:
    """R-G74: only differing currencies refuse."""
    first, second = await _open(conn), await _open(conn)
    await _invoice(conn, first, "USD")

    assert await _join_ids(conn, first, second) == (first.id, second.id)


@pytest.mark.parametrize(
    ("reason", "arrange"),
    [
        ("both_invoiced", "both"),
        ("different_vendor", "vendor"),
        ("different_currency", "currency"),
        ("cancelled", "cancelled"),
        ("adopted", "adopted"),
        ("tip", "tip"),
        ("linked", "container"),
        ("linked", "purchases"),
        ("linked", "captured"),
    ],
)
async def test_each_refusal(conn: Conn, reason: str, arrange: str) -> None:
    """R-G74: every refusal names its reason."""
    first = await _open(conn)
    second = await _open(
        conn, "Other" if arrange == "vendor" else "Acme", account=USD if arrange == "currency" else PEN
    )
    if arrange == "both":
        await _invoice(conn, first)
        await _invoice(conn, second)
    if arrange == "cancelled":
        await _cancel(conn, second)
    if arrange == "adopted":
        await _set(conn, second, "adopted = true")
    if arrange == "tip":
        await conn.execute("INSERT INTO expenses_tips (expense_id, tip) VALUES (%s, 5)", (second.id,))
    if arrange == "container":
        await conn.execute(
            "INSERT INTO expenses_containers (expense_id, container_id, container_number, linked_by) "
            "VALUES (%s, 1, 'C-1', 'ana')",
            (second.id,),
        )
    if arrange == "purchases":
        await conn.execute(
            "INSERT INTO purchases_requests (number, supplier_id, currency, created_by, expense_id) "
            "VALUES ('P-1', 1, 'PEN', 'ana', %s)",
            (second.id,),
        )
    if arrange == "captured":
        await conn.execute(
            "INSERT INTO expenses_captured (capture_id, state, sender, ruc, issuer_name, kind, doc, total, "
            "issued_on, expense_id) VALUES (1, 'opened', 's', '20000000001', 'Acme', 'factura', 'F001-1', "
            "118, "
            "'2026-12-01', %s)",
            (second.id,),
        )

    with pytest.raises(JoinRefused) as refused:
        await changes.join_plan(conn, first.id, second.id)

    assert refused.value.reason == reason


async def test_an_expense_already_joined_raises_moved(conn: Conn) -> None:
    """R-G74: a second press of "Unir" finds the expense gone and changes nothing."""
    first, second = await _open(conn), await _open(conn)
    await _cancel(conn, second)
    await expenses.record_join(conn, second.id, first.id)

    with pytest.raises(ExpenseMoved):
        await changes.join_plan(conn, first.id, second.id)
