"""R-G74, R-G23: the api door of a join checks the right to cancel both expenses."""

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
from invoicebot.modules.expenses import api, expenses
from invoicebot.modules.expenses.api import ExpensesDenied, JoinRefused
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


async def _open(conn: Conn, actor: str = "ana", *, vendor: str = "Acme", account: Account = PEN) -> Expense:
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
    return await expenses.open_expense(conn, new, actor=actor, now=NOW)


async def test_a_person_who_may_cancel_both_joins(conn: Conn) -> None:
    """R-G74: the result names the expense that stays and the one closed."""
    first, second = await _open(conn), await _open(conn)

    result = await api.join_expenses(
        conn, {"gastos"}, person="ana", expense_id=first.id, other_id=second.id, now=NOW
    )

    assert (result.kept.id, result.closed.id, result.closed.state) == (first.id, second.id, "cancelled")


async def test_a_person_who_may_cancel_only_one_is_denied_and_nothing_moves(conn: Conn) -> None:
    """R-G23: the other expense is someone else's."""
    mine, theirs = await _open(conn, "ana"), await _open(conn, "bea")

    with pytest.raises(ExpensesDenied):
        await api.join_expenses(
            conn, {"gastos"}, person="ana", expense_id=mine.id, other_id=theirs.id, now=NOW
        )

    assert len(await expenses.payments(conn, mine.id)) == 1
    assert await expenses.joined_into(conn, theirs.id) is None


async def test_a_person_with_only_the_view_right_is_denied(conn: Conn) -> None:
    """R-G23: no right to cancel, no join."""
    first, second = await _open(conn), await _open(conn)

    with pytest.raises(ExpensesDenied):
        await api.join_expenses(conn, set(), person="ana", expense_id=first.id, other_id=second.id, now=NOW)


async def test_a_refused_join_leaves_nothing_changed(conn: Conn) -> None:
    """R-G74: the refusal reaches the caller and no row moved."""
    first, second = await _open(conn), await _open(conn, vendor="Other")

    with pytest.raises(JoinRefused) as refused:
        await api.join_expenses(
            conn, {"gastos"}, person="ana", expense_id=first.id, other_id=second.id, now=NOW
        )

    assert refused.value.reason == "different_vendor"
    assert len(await expenses.payments(conn, first.id)) == 1


async def test_an_expense_cannot_be_joined_with_itself(db_pool) -> None:  # type: ignore[no-untyped-def]  # fixture type
    """R-G74: the same id twice is refused before anything is read."""
    with pytest.raises(ValueError, match="itself"):
        async with db_pool.connection() as conn:
            await api.join_expenses(conn, {"gastos"}, person="ana", expense_id=1, other_id=1, now=NOW)
