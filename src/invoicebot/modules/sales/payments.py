"""What customers have paid: the ``sales_receipts`` and ``sales_shares`` rows (R-Q40 to R-Q44)."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from psycopg import AsyncConnection

from invoicebot.modules.sales import records

_RECEIVED_SQL = "SELECT coalesce(sum(amount), 0) FROM sales_shares WHERE quote_id = %s"


async def received(conn: AsyncConnection[Any], quote_id: int) -> Decimal:
    """The sum of the shares the quotation has received, in its currency."""
    row = await (await conn.execute(_RECEIVED_SQL, (quote_id,))).fetchone()
    return Decimal(0) if row is None else Decimal(row[0])


async def owed(conn: AsyncConnection[Any], quote: records.Quote) -> Decimal:
    """The current version's total minus the shares received (R-Q41); negative with money in favour."""
    version = await records.current_version(conn, quote)
    return version.total - await received(conn, quote.id)
