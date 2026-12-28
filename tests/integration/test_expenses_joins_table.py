"""R-G74: the join of two expenses is remembered in its own table."""

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg.errors import CheckViolation, UniqueViolation
from psycopg_pool import AsyncConnectionPool

from integration.catalog_db import clear_catalog
from integration.expenses_db import add_party, category_id, clear_expenses
from invoicebot.modules.expenses import expenses
from invoicebot.modules.expenses.records import NewExpense

pytestmark = pytest.mark.asyncio(loop_scope="session")

Pool = AsyncConnectionPool[AsyncConnection[Any]]
Conn = AsyncConnection[Any]

NOW = datetime(2026, 12, 27, 15, 0, tzinfo=UTC)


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


async def _two(conn: Conn) -> tuple[int, int]:
    party = await add_party(conn, "Acme")
    category = await category_id(conn, "Combustible")
    new = NewExpense(2026, 12, frozenset(), party, "Acme", category, invoice_expected=True, payment=None)
    first = await expenses.open_expense(conn, new, actor="ana", now=NOW)
    second = await expenses.open_expense(conn, new, actor="ana", now=NOW)
    return first.id, second.id


async def test_no_join_reads_none(conn: Conn) -> None:
    """R-G74: an expense never joined reads None."""
    first, _ = await _two(conn)

    assert await expenses.joined_into(conn, first) is None


async def test_a_recorded_join_reads_back(conn: Conn) -> None:
    """R-G74: the closed expense reads the id it was joined into."""
    first, second = await _two(conn)

    await expenses.record_join(conn, second, first)

    assert await expenses.joined_into(conn, second) == first
    assert await expenses.joined_into(conn, first) is None


async def test_a_second_record_for_one_closed_expense_fails(conn: Conn) -> None:
    """R-G74: an expense is joined into another once."""
    first, second = await _two(conn)
    await expenses.record_join(conn, second, first)

    with pytest.raises(UniqueViolation):
        await expenses.record_join(conn, second, first)


async def test_closed_and_kept_must_differ(conn: Conn) -> None:
    """R-G74: an expense is never joined into itself."""
    first, _ = await _two(conn)

    with pytest.raises(CheckViolation):
        await expenses.record_join(conn, first, first)
