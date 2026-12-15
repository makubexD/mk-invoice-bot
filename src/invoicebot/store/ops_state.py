"""Operations rate-limit state: one claim per key per window (BR-O01, BR-D05).

``claim`` is an atomic check-and-stamp on the database clock, so two callers
racing for the same alert produce one send. Every function takes the caller's
connection and never commits: the caller owns the transaction.
"""

from collections.abc import Sequence
from datetime import datetime, time, timedelta
from typing import Any, cast

from psycopg import AsyncConnection


async def claim(conn: AsyncConnection[Any], key: str, every: timedelta) -> bool:
    """Stamp ``key`` with ``now()`` and report whether its window had elapsed (BR-O01).

    Returns True when the key is new or its last claim is older than ``every``.
    The check and the stamp are one statement, so concurrent callers get True
    for exactly one of them.
    """
    cur = await conn.execute(
        """
        INSERT INTO ops_state AS s (key, last_at)
        VALUES (%s, now())
        ON CONFLICT (key) DO UPDATE
        SET last_at = now()
        WHERE s.last_at < now() - %s
        RETURNING key
        """,
        (key, every),
    )
    return await cur.fetchone() is not None


async def claim_daily(conn: AsyncConnection[Any], key: str, timezone: str, at: time) -> bool:
    """Claim ``key`` for today when its local time has passed ``at`` (R-9.11, D114).

    Returns True when the local time in ``timezone`` is at or past ``at`` and the
    key was not claimed on today's local date; the claim is stamped with ``now()``.
    The check and the stamp are one statement on the database clock. Does not commit.
    """
    cur = await conn.execute(
        """
        INSERT INTO ops_state AS s (key, last_at)
        SELECT %s, now()
        WHERE (now() AT TIME ZONE %s)::time >= %s
        ON CONFLICT (key) DO UPDATE
        SET last_at = now()
        WHERE (s.last_at AT TIME ZONE %s)::date < (now() AT TIME ZONE %s)::date
        RETURNING key
        """,
        (key, timezone, at, timezone, timezone),
    )
    return await cur.fetchone() is not None


async def last(conn: AsyncConnection[Any], key: str) -> datetime | None:
    """Return when ``key`` was last claimed, or None when it never was (BR-O01)."""
    cur = await conn.execute("SELECT last_at FROM ops_state WHERE key = %s", (key,))
    row = await cur.fetchone()
    return None if row is None else cast(datetime, row[0])


async def stamp(conn: AsyncConnection[Any], key: str) -> None:
    """Set ``key``'s last claim to ``now()`` whatever it was (R-6.7). Does not commit."""
    await conn.execute(
        "INSERT INTO ops_state (key, last_at) VALUES (%s, now()) "
        "ON CONFLICT (key) DO UPDATE SET last_at = now()",
        (key,),
    )


async def not_claimed_since(
    conn: AsyncConnection[Any], keys: Sequence[str], age: timedelta
) -> tuple[list[str], list[str]]:
    """Split ``keys`` into those last claimed more than ``age`` ago and those never claimed (BR-O09).

    Each list keeps the order of ``keys``. Compared on the database clock. Does not commit.
    """
    cur = await conn.execute(
        "SELECT key, last_at < now() - %s FROM ops_state WHERE key = ANY(%s)", (age, list(keys))
    )
    seen = {str(row[0]): bool(row[1]) for row in await cur.fetchall()}
    return [k for k in keys if seen.get(k)], [k for k in keys if k not in seen]


async def delete(conn: AsyncConnection[Any], key: str) -> None:
    """Remove ``key`` (R-K05). Does not commit."""
    await conn.execute("DELETE FROM ops_state WHERE key = %s", (key,))


async def take(conn: AsyncConnection[Any], prefix: str) -> bool:
    """Remove every key starting with ``prefix`` and say whether there was one. Does not commit."""
    cur = await conn.execute("DELETE FROM ops_state WHERE starts_with(key, %s) RETURNING key", (prefix,))
    return await cur.fetchone() is not None
