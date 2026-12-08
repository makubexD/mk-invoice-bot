"""What purchases is told about a sale (E-D354)."""

from __future__ import annotations

import pytest
from psycopg import errors

from integration.catalog_chat import clean_catalog_chat  # noqa: F401  autouse once imported
from integration.purchases_chat import clean_purchases  # noqa: F401  autouse once imported
from integration.sales_pay_chat import add_quote
from invoicebot.modules.sales import api
from invoicebot.store.db import Pool

pytestmark = pytest.mark.asyncio(loop_scope="session")


@pytest.mark.parametrize(
    ("state", "cancelled"), [("draft", False), ("sent", False), ("lapsed", False), ("cancelled", True)]
)
async def test_only_a_cancelled_sale_is_cancelled(db_pool: Pool, state: str, cancelled: bool) -> None:
    """E-D354: any other state still takes requests; so does a number with no quotation."""
    await add_quote(db_pool, "COT-2027-001", state=state)

    async with db_pool.connection() as conn:
        assert await api.is_cancelled(conn, "COT-2027-001") is cancelled
        assert await api.is_cancelled(conn, "COT-2027-999") is False


async def test_a_cancellation_waits_for_whoever_asked(db_pool: Pool) -> None:
    """E-D354: until the asking transaction ends, the sale cannot be cancelled."""
    await add_quote(db_pool, "COT-2027-001")
    cancel = "UPDATE sales_quotes SET state = 'cancelled' WHERE number = 'COT-2027-001'"

    async with db_pool.connection() as asking, db_pool.connection() as cancelling:
        await api.is_cancelled(asking, "COT-2027-001")
        await cancelling.execute("SET LOCAL lock_timeout = '200ms'")
        with pytest.raises(errors.LockNotAvailable):
            await cancelling.execute(cancel)
        await cancelling.rollback()
        await asking.commit()
        assert (await cancelling.execute(cancel)).rowcount == 1
