"""Postgres session advisory locks shared by the filing tool and the bot's book writers (R-9.16)."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import psycopg
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from invoicebot.kernel.module_control import Tx
from invoicebot.kernel.storage import StorageUnavailable

logger = logging.getLogger(__name__)

#: Advisory lock name: an exclusive filing run excludes every shared book writer (R-9.16).
BOOK_FILING_LOCK = "expenses_book_filing"


class BookLocked(StorageUnavailable):
    """The book is being filed by an exclusive run; a writer may retry (R-9.16)."""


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
        may_hold = True
        body_failed = False
        try:
            acquired = await _try_lock(conn, name, shared=shared)
            may_hold = acquired
            yield acquired
        except BaseException:
            body_failed = True
            raise
        finally:
            if may_hold:
                await _release(conn, name, shared=shared, suppress_error=body_failed)


@asynccontextmanager
async def held_shared(tx: Tx, name: str) -> AsyncIterator[None]:
    """Hold the shared session advisory lock ``name`` on a connection from ``tx`` (R-9.16).

    Raises ``BookLocked`` when an exclusive holder has the lock, so the caller writes nothing.
    """
    async with tx() as conn:
        may_hold = True
        body_failed = False
        # shortcut: the held connection sits idle inside an open transaction for the whole BOOK_LOCK
        # section, so an idle_in_transaction_session_timeout added later would drop the lock mid-write.
        try:
            may_hold = await _try_lock(conn, name, shared=True, commit=False)
            if not may_hold:
                raise BookLocked("the book is being filed")
            yield
        except BaseException:
            body_failed = True
            raise
        finally:
            if may_hold:
                await _release(conn, name, shared=True, suppress_error=body_failed, commit=False)


async def _release(
    conn: AsyncConnection[Any], name: str, *, shared: bool, suppress_error: bool, commit: bool = True
) -> None:
    """Release the lock, closing the connection if Postgres can no longer answer (R-9.16).

    ``commit`` is False when ``conn`` is inside the caller's transaction, whose context owns the commit.
    If the unlock fails after a successful write the caller still gets the psycopg error although the write
    is committed.
    """
    if conn.closed or conn.broken:
        # shortcut: a connection lost mid-run loses the lock without telling the holder.
        return
    try:
        released = await _unlock(conn, name, shared=shared, commit=commit)
    except psycopg.Error:
        await conn.close()
        if not suppress_error:
            raise
        return
    if not released:
        logger.warning("advisory lock %r was not held when releasing it", name)


async def _try_lock(conn: AsyncConnection[Any], name: str, *, shared: bool, commit: bool = True) -> bool:
    """Try to take the lock without blocking, returning whether this connection owns it."""
    statement = (
        "SELECT pg_try_advisory_lock_shared(hashtext(%s))"
        if shared
        else "SELECT pg_try_advisory_lock(hashtext(%s))"
    )
    cursor = await conn.execute(statement, (name,))
    row = await cursor.fetchone()
    if commit:
        await conn.commit()
    return bool(row and row[0])


async def _unlock(conn: AsyncConnection[Any], name: str, *, shared: bool, commit: bool = True) -> bool:
    """Release the lock this connection owns, returning whether it was held."""
    statement = (
        "SELECT pg_advisory_unlock_shared(hashtext(%s))"
        if shared
        else "SELECT pg_advisory_unlock(hashtext(%s))"
    )
    cursor = await conn.execute(statement, (name,))
    row = await cursor.fetchone()
    if commit:
        await conn.commit()
    return bool(row and row[0])
