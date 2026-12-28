"""R-G75: the payee's open expenses that could take another payment."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import timedelta

import pytest
import pytest_asyncio

from integration.test_expenses_join_rules import (
    NOW,
    Conn,
    Expense,
    Pool,
    _cancel,
    _clean,  # noqa: F401  autouse once imported
    _invoice,
    _open,
    _set,
)
from invoicebot.modules.expenses import queries

pytestmark = pytest.mark.asyncio(loop_scope="session")


@pytest_asyncio.fixture(loop_scope="session")
async def conn(db_pool: Pool) -> AsyncIterator[Conn]:
    """Yield a connection whose writes are all rolled back."""
    async with db_pool.connection() as connection, connection.transaction(force_rollback=True):
        yield connection


EVERYBODY = queries.Scope(True, frozenset())


async def _ids(conn: Conn, party: Expense, scope: queries.Scope = EVERYBODY, **kwargs: int) -> list[int]:
    return [e.id for e in await queries.awaiting_payment(conn, scope, party.party_id, **kwargs)]


async def _total(conn: Conn, expense: Expense, total: int) -> None:
    await _invoice(conn, expense)
    await _set(conn, expense, f"invoice_total = {total}")


async def test_an_expense_with_no_invoice_qualifies(conn: Conn) -> None:
    """R-G75: an invoice still missing."""
    expense = await _open(conn)

    assert await _ids(conn, expense) == [expense.id]


async def test_a_filed_invoice_paid_short_qualifies(conn: Conn) -> None:
    """R-G75: paid 100.00 of 118."""
    expense = await _open(conn)
    await _total(conn, expense, 118)

    assert await _ids(conn, expense) == [expense.id]


@pytest.mark.parametrize("total", [100, 50])
async def test_a_filed_invoice_paid_in_full_or_over_does_not(conn: Conn, total: int) -> None:
    """R-G75: paid 100.00 of 100 or of 50."""
    expense = await _open(conn)
    await _total(conn, expense, total)

    assert await _ids(conn, expense) == []


async def test_marked_without_invoice_and_cancelled_do_not(conn: Conn) -> None:
    """R-G75: ``not_applicable`` and cancelled are left out."""
    plain, cancelled = await _open(conn), await _open(conn)
    await _set(conn, plain, "invoice_state = 'not_applicable'")
    await _cancel(conn, cancelled)

    assert await _ids(conn, plain) == []


async def test_another_vendors_expense_does_not(conn: Conn) -> None:
    """R-G75: only the payee's own."""
    mine, other = await _open(conn, "Acme"), await _open(conn, "Beta")

    assert await _ids(conn, mine) == [mine.id]
    assert await _ids(conn, other) == [other.id]


async def test_an_expense_out_of_scope_does_not(conn: Conn) -> None:
    """R-G75: the person sees only their own (created by ana)."""
    expense = await _open(conn)

    assert await _ids(conn, expense, queries.Scope(False, frozenset({"ana"}))) == [expense.id]
    assert await _ids(conn, expense, queries.Scope(False, frozenset({"luis"}))) == []


async def test_the_limit_holds_and_the_newest_comes_first(conn: Conn) -> None:
    """R-G75: at most ``limit``, newest first."""
    opened = [await _open(conn) for _ in range(4)]
    for i, expense in enumerate(opened):
        await _set(conn, expense, f"created_at = '{(NOW + timedelta(minutes=i)).isoformat()}'")

    assert await _ids(conn, opened[0]) == [e.id for e in reversed(opened)][:3]
    assert await _ids(conn, opened[0], limit=2) == [opened[3].id, opened[2].id]
