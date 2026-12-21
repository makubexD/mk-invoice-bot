"""Postgres session advisory locks shared by the filing tool and the bot's book writers (R-9.16)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

#: Advisory lock name: an exclusive filing run excludes every shared book writer (R-9.16).
BOOK_FILING_LOCK = "expenses_book_filing"


@asynccontextmanager
async def hold(
    pool: AsyncConnectionPool[AsyncConnection[Any]], name: str, *, shared: bool = False
) -> AsyncIterator[bool]:
    """Hold the session advisory lock ``name`` on one pooled connection (R-9.16).

    Yields whether the lock was acquired. It is a session lock, not a transaction lock: an apply run spans
    many short transactions and the bot's Sheets write runs outside any transaction, so only a lock tied to
    the connection covers the whole work. The connection stays checked out until the block exits; a crashed
    process drops it and Postgres releases the lock too.
    """
    async with pool.connection() as conn:
        acquired = await _try_lock(conn, name, shared=shared)
        try:
            yield acquired
        finally:
            if acquired:
                await _unlock(conn, name, shared=shared)


async def _try_lock(conn: AsyncConnection[Any], name: str, *, shared: bool) -> bool:
    """Try to take the lock without blocking, returning whether this connection owns it."""
    statement = (
        "SELECT pg_try_advisory_lock_shared(hashtext(%s))"
        if shared
        else "SELECT pg_try_advisory_lock(hashtext(%s))"
    )
    cursor = await conn.execute(statement, (name,))
    row = await cursor.fetchone()
    await conn.commit()
    return bool(row and row[0])


async def _unlock(conn: AsyncConnection[Any], name: str, *, shared: bool) -> None:
    """Release the lock this connection owns."""
    statement = (
        "SELECT pg_advisory_unlock_shared(hashtext(%s))"
        if shared
        else "SELECT pg_advisory_unlock(hashtext(%s))"
    )
    await conn.execute(statement, (name,))
    await conn.commit()
