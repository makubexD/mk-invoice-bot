"""Read-only questions about Embarques' records, for results (R-W9, R-W17, E-D463).

Embarques has no public API yet, so these two reads live here, as capture's do in
``capture_lookup``. A cancelled operation is never read.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any

from psycopg import AsyncConnection

# shortcut: an export file has no currency and a document filed twice would count twice; the amounts
# are taken as the quotation's until Embarques, which writes them, has an API (E-D463).
_SHIPPED_SQL = """
    SELECT o.quote_id, o.load_date,
           sum(CASE f.kind WHEN 'invoice' THEN f.total WHEN 'credit_note' THEN -f.total END),
           count(*) FILTER (WHERE f.kind = 'invoice') > 0
               AND count(*) FILTER (WHERE f.kind IN ('invoice', 'credit_note') AND f.total IS NULL) = 0
    FROM exports_operations o LEFT JOIN exports_files f ON f.operation_id = o.id
    WHERE o.state <> 'cancelled' AND o.quote_id = ANY(%s)
    GROUP BY o.id, o.quote_id, o.load_date ORDER BY o.id
"""
_LOADED_SQL = """
    SELECT quote_id FROM exports_operations
    WHERE state <> 'cancelled' AND load_date >= %s AND load_date < %s
    ORDER BY load_date, id
"""


@dataclass(frozen=True)
class Shipped:
    """One quotation's embarque.

    ``invoiced`` is its export invoices less its credit notes, None until there is an invoice and
    every one of those files has its amount.
    """

    load_date: date | None
    invoiced: Decimal | None


async def shipped(conn: AsyncConnection[Any], quote_ids: Sequence[int]) -> dict[int, Shipped]:
    """The embarque of each of ``quote_ids`` that has one, by quotation id."""
    cur = await conn.execute(_SHIPPED_SQL, (list(quote_ids),))
    return {
        quote_id: Shipped(load_date, total if complete else None)
        for quote_id, load_date, total, complete in await cur.fetchall()
    }


async def loaded_in(conn: AsyncConnection[Any], year: int, month: int) -> list[int]:
    """The quotation ids whose container was loaded that month, by load date."""
    first = date(year, month, 1)
    after = date(year + month // 12, month % 12 + 1, 1)
    cur = await conn.execute(_LOADED_SQL, (first, after))
    return [row[0] for row in await cur.fetchall()]
