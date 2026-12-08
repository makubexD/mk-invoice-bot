"""What ``sales`` reads of its purchases, against real Postgres (R-Q26, R-Q47, R-Q78)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from decimal import Decimal

import pytest
import pytest_asyncio

from invoicebot.modules.purchases import api, records
from invoicebot.modules.purchases.audit import By
from invoicebot.store.db import Pool

pytestmark = pytest.mark.asyncio(loop_scope="session")

BY = By("ana", datetime(2027, 3, 2, 12, tzinfo=UTC))
SALE = "COT-2027-007"
IGV = Decimal(18)


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def clean(db_pool: Pool) -> AsyncIterator[None]:
    """Give each test no requests."""
    async with db_pool.connection() as conn:
        await conn.execute("TRUNCATE purchases_requests CASCADE")
    yield


async def _request(
    pool: Pool,
    price: str,
    *,
    offered: int = 11,
    replacement: str = "none",
    includes_igv: bool = False,
    confirm: bool = True,
) -> records.Request:
    """A request of the sale asking for product 11, priced and maybe confirmed."""
    new = records.NewRequest(7, "PEN", (records.Line(11, 11, Decimal(4), "UND"),))
    line = records.Line(11, offered, Decimal(4), "UND", Decimal(price), replacement)
    async with pool.connection() as conn:
        request = await records.create_request(conn, BY, new, SALE)
        await records.add_version(conn, BY, request, records.Offer((line,), includes_igv), IGV)
        if confirm:
            await records.set_final(conn, BY, request, 1)
    return request


async def _costs(pool: Pool) -> dict[int, api.Cost]:
    async with pool.connection() as conn:
        return await api.costs(conn, SALE, IGV)


async def test_a_sale_with_no_purchase_has_no_cost(db_pool: Pool) -> None:
    """R-Q26: nothing ordered, nothing to read."""
    assert await _costs(db_pool) == {}


@pytest.mark.parametrize(("includes_igv", "typed"), [(False, "10"), (True, "11.80")])
async def test_the_cost_is_the_ordered_price_without_igv(
    db_pool: Pool, includes_igv: bool, typed: str
) -> None:
    """R-Q26, E-D161: whichever way the supplier quoted."""
    await _request(db_pool, typed, includes_igv=includes_igv)

    cost = (await _costs(db_pool))[11]

    assert (cost.price, cost.currency) == (Decimal("10.0000"), "PEN")


async def test_the_newest_confirmation_wins(db_pool: Pool) -> None:
    """R-Q26: two orders of one product; the later one is the cost."""
    await _request(db_pool, "10")
    await _request(db_pool, "12")

    assert (await _costs(db_pool))[11].price == Decimal(12)


async def test_an_accepted_replacement_prices_the_product_asked_for(db_pool: Pool) -> None:
    """R-Q59, R-Q78: the sale's line keeps its cost when the supplier sends another product."""
    await _request(db_pool, "9", offered=22, replacement="accepted")

    assert list(await _costs(db_pool)) == [11]


async def test_a_draft_a_cancelled_one_or_an_open_replacement_gives_no_cost(db_pool: Pool) -> None:
    """R-Q26, R-Q59: only what was ordered counts."""
    await _request(db_pool, "10", confirm=False)
    cancelled = await _request(db_pool, "10")
    await _request(db_pool, "10", offered=22, replacement="pending")
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE purchases_requests SET state = 'cancelled' WHERE id = %s", (cancelled.id,))

    assert await _costs(db_pool) == {}


async def test_the_requests_of_a_sale_are_listed_with_their_state(db_pool: Pool) -> None:
    """R-Q47: what a cancelled sale has to deal with."""
    first = await _request(db_pool, "10")
    second = await _request(db_pool, "10", confirm=False)

    async with db_pool.connection() as conn:
        found = await api.requests_of(conn, SALE)

    assert found == [
        api.SaleRequest(first.id, 7, "accepted"),
        api.SaleRequest(second.id, 7, "draft"),
    ]


async def test_open_request_is_a_purchases_button() -> None:
    """R-Q78: the press comes back to purchases, which checks the rights."""
    assert api.open_request(5, "Ver compra").id == "com_card_5"
