"""R-W8 to R-W11, R-W13, R-W18: what Ventas and Compras tell results."""

from collections.abc import AsyncIterator
from decimal import Decimal
from typing import Any

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from integration.results_db import Conn, Order, Terms, clear_results, purchase, sale
from invoicebot.modules.purchases import api as purchases
from invoicebot.modules.sales import api as sales

pytestmark = pytest.mark.asyncio(loop_scope="session")

Pool = AsyncConnectionPool[AsyncConnection[Any]]


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def _clean(db_pool: Pool) -> AsyncIterator[None]:
    async with db_pool.connection() as conn:
        await clear_results(conn)
    yield
    async with db_pool.connection() as conn:
        await clear_results(conn)


@pytest_asyncio.fixture(loop_scope="session")
async def conn(db_pool: Pool) -> AsyncIterator[Conn]:
    """Yield a connection whose writes are all rolled back."""
    async with db_pool.connection() as connection, connection.transaction(force_rollback=True):
        yield connection


async def test_a_sale_gives_its_money_and_a_missing_rate(conn: Conn) -> None:
    """R-W10, R-W13: total, rate or none, received and whether the balance was closed."""
    first = await sale(conn, "COT-2026-011", "14000", Terms(received="13960", pay_state="closed"))
    await sale(conn, "COT-2026-012", "12000", Terms(rate=None))

    found = await sales.figures.sold(conn)

    assert [(s.number, s.rate, s.received, s.closed) for s in found] == [
        ("COT-2026-012", None, Decimal(0), False),
        ("COT-2026-011", Decimal("3.400000"), Decimal("13960.00"), True),
    ]
    assert [s.quote_id for s in await sales.figures.sold(conn, [first])] == [first]
    assert await sales.figures.to_collect(conn) == {"USD": Decimal("12000.00")}


@pytest.mark.parametrize(
    ("invoiced", "noted", "net", "gross"),
    [
        (None, None, "44000.00", "51920.00"),
        ("47200", None, "40000.00", "47200.00"),
        ("51920", "5192", "39600.00", "46728.00"),
    ],
    ids=["order only", "invoice in the order's proportion", "credit note lowers it"],
)
async def test_goods_are_without_igv(
    conn: Conn, invoiced: str | None, noted: str | None, net: str, gross: str
) -> None:
    """R-W11: the invoice in the order's net to gross proportion, less the credit notes."""
    request = await purchase(conn, "COT-2026-013", "44000", "51920", Order(invoiced=invoiced))
    if noted is not None:
        await conn.execute(
            "INSERT INTO purchases_credit_notes (request_id, doc, amount, created_by) "
            "VALUES (%s, 'FC01-1', %s, 'yo')",
            (request, Decimal(noted)),
        )

    [found] = await purchases.figures.bought(conn, "COT-2026-013")

    assert (found.net, found.gross) == (Decimal(net), Decimal(gross))
    assert (found.invoice is None) == (invoiced is None)


async def test_a_cancelled_request_is_not_goods(conn: Conn) -> None:
    """R-W8, R-W11, R-W18: only live requests are goods; every Compras gasto is named."""
    await purchase(conn, "COT-2026-013", "100", "118", Order(state="cancelled", expense_id=7))
    await purchase(conn, "COT-2026-014", "100", "118")

    assert await purchases.figures.bought(conn, "COT-2026-013") == []
    assert await purchases.figures.supplier_expenses(conn) == [7]
    assert await purchases.figures.to_pay(conn) == {"PEN": Decimal("118.00")}


async def test_goods_invoiced_in_another_currency_keep_it(conn: Conn) -> None:
    """R-W11, E-D466: a dollar invoice on a soles order is dollars, never read as soles."""
    request = await purchase(conn, "COT-2026-013", "44000", "51920", Order(invoiced="15270"))
    await conn.execute(
        'UPDATE purchases_requests SET invoice_lines = \'{"currency": "USD", "lines": []}\' WHERE id = %s',
        (request,),
    )

    [found] = await purchases.figures.bought(conn, "COT-2026-013")

    assert (found.currency, found.gross) == ("USD", Decimal("15270"))
