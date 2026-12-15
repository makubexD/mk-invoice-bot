"""R-W4, R-W8, R-W12, R-W17: the container of a gasto and the amounts read through it."""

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
from invoicebot.kernel.store import By
from invoicebot.modules.expenses import containers

pytestmark = pytest.mark.asyncio(loop_scope="session")

Pool = AsyncConnectionPool[AsyncConnection[Any]]
Conn = AsyncConnection[Any]

NOW = datetime(2026, 12, 8, 15, 0, tzinfo=UTC)
BOX = 13
NUMBER = "COT-2026-013"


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


async def _gasto(conn: Conn, nn: int, category: str = "Transporte") -> int:
    party = await add_party(conn, f"Proveedor {nn}")
    cur = await conn.execute(
        "INSERT INTO expenses_expenses (number, year, month, nn, party_id, category_id, folder_name, "
        "invoice_state, created_by, created_at) "
        "VALUES (%s, 2026, 12, %s, %s, %s, %s, 'missing', 'yo', %s) RETURNING id",
        (f"G-2026-12-{nn:02d}", nn, party, await category_id(conn, category), f"{nn:02d} x", NOW),
    )
    row = await cur.fetchone()
    assert row is not None
    return int(row[0])


async def _pay(
    conn: Conn, expense_id: int, amount: str, currency: str = "PEN", direction: str = "out"
) -> None:
    await conn.execute(
        "INSERT INTO expenses_payments (expense_id, account_code, paid_on, amount, currency, direction, "
        "created_by, created_at) VALUES (%s, 'x', %s, %s, %s, %s, 'yo', %s)",
        (expense_id, date(2026, 12, 3), Decimal(amount), currency, direction, NOW),
    )


async def _link(conn: Conn, expense_id: int, box: int = BOX, skip: tuple[int, ...] = ()) -> bool:
    return await containers.link(conn, expense_id, box, NUMBER, By("yo", NOW), skip=skip)


async def test_a_linked_gasto_counts_payments_less_refunds(conn: Conn) -> None:
    """R-W12: a container's gasto is what was paid less what came back, per currency."""
    expense = await _gasto(conn, 1)
    await _pay(conn, expense, "1200")
    await _pay(conn, expense, "20", direction="in")
    await _pay(conn, expense, "5", currency="USD")

    assert await _link(conn, expense)

    [found] = await containers.of_container(conn, BOX)
    assert found.paid == {"PEN": Decimal("1180.00"), "USD": Decimal("5.00")}
    assert (found.number, found.category, found.invoice_missing) == ("G-2026-12-01", "Transporte", True)


async def test_a_gasto_has_one_container_or_none(conn: Conn) -> None:
    """R-W4: a second link changes nothing and only its own container lets it go."""
    expense = await _gasto(conn, 1)
    assert await _link(conn, expense)

    assert not await _link(conn, expense, box=14)
    assert not await containers.unlink(conn, expense, 14, actor="yo", now=NOW)
    assert await containers.of_container(conn, 14) == []

    assert await containers.unlink(conn, expense, BOX, actor="yo", now=NOW)
    assert await containers.of_container(conn, BOX) == []


async def test_a_cancelled_or_skipped_gasto_is_in_no_list(conn: Conn) -> None:
    """R-W8: a supplier gasto and a cancelled one are neither offered nor counted."""
    cancelled = await _gasto(conn, 1)
    supplier = await _gasto(conn, 2)
    await _pay(conn, cancelled, "10")
    await _pay(conn, supplier, "20")
    await conn.execute(
        "UPDATE expenses_expenses SET state = 'cancelled', cancelled_at = %s WHERE id = %s", (NOW, cancelled)
    )

    assert not await _link(conn, cancelled)
    assert await containers.unlinked(conn, offset=0, limit=10, skip=[supplier]) == []
    assert await containers.spent_without_container(conn, 2026, 12, skip=[supplier]) == []
    assert await containers.count_without_invoice(conn) == 1


async def test_a_supplier_gasto_is_refused_by_the_link_itself(conn: Conn) -> None:
    """R-W8: a forged press cannot link what Compras opened: False, no row, no audit line."""
    supplier = await _gasto(conn, 1)
    normal = await _gasto(conn, 2)

    assert not await _link(conn, supplier, skip=(supplier,))
    assert await containers.of_container(conn, BOX) == []
    audited = await conn.execute("SELECT count(*) FROM k_audit WHERE action = 'container_linked'")
    assert (await audited.fetchone()) == (0,)

    assert await _link(conn, normal, skip=(supplier,))
    assert not await _link(conn, normal, skip=(supplier,))


async def test_a_month_sums_the_gastos_with_no_container(conn: Conn) -> None:
    """R-W17: by category and currency, the linked ones left out."""
    linked = await _gasto(conn, 1)
    first = await _gasto(conn, 2, "Salud")
    second = await _gasto(conn, 3, "Salud")
    for expense, amount in ((linked, "99"), (first, "40"), (second, "2")):
        await _pay(conn, expense, amount)
    await _link(conn, linked)

    spent = await containers.spent_without_container(conn, 2026, 12)

    assert spent == [containers.Spent("Salud", "PEN", Decimal("42.00"))]
    assert await containers.spent_without_container(conn, 2026, 11) == []
    assert [g.expense_id for g in await containers.unlinked(conn, offset=0, limit=10)] == [second, first]
