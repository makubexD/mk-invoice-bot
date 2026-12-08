"""The rate the owner typed for a container whose quotation has none (R-W13, E-D462)."""

from __future__ import annotations

from collections.abc import Sequence
from decimal import Decimal
from typing import Any

from psycopg import AsyncConnection

Conn = AsyncConnection[Any]


async def kept(conn: Conn, quote_ids: Sequence[int]) -> dict[int, Decimal]:
    """The typed rate of each of ``quote_ids`` that has one."""
    cur = await conn.execute(
        "SELECT quote_id, rate FROM results_rates WHERE quote_id = ANY(%s)", (list(quote_ids),)
    )
    return dict(await cur.fetchall())


async def keep(conn: Conn, quote_id: int, rate: Decimal, *, actor: str) -> bool:
    """Keep the rate; False when the container already has one, which stays."""
    cur = await conn.execute(
        "INSERT INTO results_rates (quote_id, rate, set_by) VALUES (%s, %s, %s) "
        "ON CONFLICT (quote_id) DO NOTHING",
        (quote_id, rate, actor),
    )
    return cur.rowcount == 1
