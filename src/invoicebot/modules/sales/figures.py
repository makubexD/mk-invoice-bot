"""What Ventas tells results about money (R-W9, R-W10, R-W13, R-W18). Reads only."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from psycopg import AsyncConnection
from psycopg.rows import class_row

from invoicebot.modules.sales import payments, records

_CANCELLED_SQL = "SELECT id FROM sales_quotes WHERE state = 'cancelled'"

#: The money version is the one ``records.money_total`` reads.
_SOLD_SQL = """
    SELECT q.id AS quote_id, q.number, p.short_name AS customer, q.currency, v.total, v.rate,
           coalesce((SELECT sum(s.amount) FROM sales_shares s WHERE s.quote_id = q.id), 0) AS received,
           q.pay_state = 'closed' AS closed
    FROM sales_quotes q
    JOIN sales_versions v ON v.quote_id = q.id
                         AND v.version = coalesce(q.agreed_version, q.current_version)
    JOIN catalog_parties p ON p.id = q.customer_id
    WHERE q.state = 'accepted' AND (%(ids)s::bigint[] IS NULL OR q.id = ANY(%(ids)s::bigint[]))
    ORDER BY q.id DESC
"""


@dataclass(frozen=True)
class Sold:
    """One accepted quotation's money, in its currency.

    ``rate`` is soles per unit of ``currency`` when the quotation kept one; ``closed`` says its
    balance was closed with a note.
    """

    quote_id: int
    number: str
    customer: str
    currency: str
    total: Decimal
    rate: Decimal | None
    received: Decimal
    closed: bool


async def sold(conn: AsyncConnection[Any], quote_ids: Sequence[int] | None = None) -> list[Sold]:
    """The accepted quotations of ``quote_ids`` (None: all), newest first."""
    async with conn.cursor(row_factory=class_row(Sold)) as cur:
        await cur.execute(_SOLD_SQL, {"ids": None if quote_ids is None else list(quote_ids)})
        return await cur.fetchall()


async def to_collect(conn: AsyncConnection[Any]) -> dict[str, Decimal]:
    """What customers still owe, per currency: the sum of Ventas' own owed list."""
    total: defaultdict[str, Decimal] = defaultdict(Decimal)
    everyone = await records.count_owed(conn, None)
    for quote in await records.list_owed(conn, None, 0, everyone):
        owed = await payments.owed(conn, quote)
        if owed > 0:
            total[quote.currency] += owed
    return dict(total)


async def cancelled(conn: AsyncConnection[Any]) -> list[int]:
    """The ids of the cancelled quotations: no longer containers, so their gastos count as loose."""
    cur = await conn.execute(_CANCELLED_SQL)
    return [row[0] for row in await cur.fetchall()]
