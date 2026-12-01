"""A pair of products a person has said are two (R-C15, R-C16).

Apart from ``doubts``, which imports ``products``: both ``doubts`` and ``products`` may need
this, and neither may import the other back.
"""

from datetime import datetime
from typing import Any

from psycopg import AsyncConnection


async def record_distinct(
    conn: AsyncConnection[Any], first: int, second: int, *, actor: str, now: datetime
) -> None:
    """Store the pair as ``distinct``, whether or not a doubt about it was stored.

    Never commits and writes no audit row: the change that separates them writes its own.
    """
    pair = (min(first, second), max(first, second))
    await conn.execute(
        "INSERT INTO catalog_doubts (product_a, product_b, score, reason, state, answered_by, answered_at) "
        "VALUES (%s, %s, 1, 'similar', 'distinct', %s, %s) "
        "ON CONFLICT (product_a, product_b) DO UPDATE SET state = 'distinct', "
        "answered_by = EXCLUDED.answered_by, answered_at = EXCLUDED.answered_at",
        (*pair, actor, now),
    )
