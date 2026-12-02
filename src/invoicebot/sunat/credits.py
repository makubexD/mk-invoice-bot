"""Perunio credit bookkeeping (R-S7).

After every successful download the adapter's remaining credits are stored in
``kv``. This module depends on ``store.kv`` only, never on ``pipeline``, ``api``
or ``events``.
"""

import asyncio
import json
import logging
from datetime import datetime
from typing import Any

from psycopg import AsyncConnection

from invoicebot.store import kv
from invoicebot.store.db import Pool
from invoicebot.sunat.port import DocKey, Fetched, SunatPort, Taxpayer

#: The ``kv`` key that holds the latest Perunio credit count (R-S7).
CREDITS_KEY = "perunio.credits_left"

#: How long recording credits waits for a pool connection before giving up (seconds).
RECORD_TIMEOUT_SECONDS = 5

logger = logging.getLogger(__name__)


async def record_credits(conn: AsyncConnection[Any], remaining: int) -> None:
    """Store the remaining Perunio credits, stamped by the database clock (R-S7). Does not commit."""
    cursor = await conn.execute("SELECT now()")
    [(read_at,)] = await cursor.fetchall()
    value = json.dumps({"credits": remaining, "at": read_at.isoformat()})
    await kv.put(conn, CREDITS_KEY, value, ttl=None)


async def credits_left(conn: AsyncConnection[Any]) -> tuple[int, datetime] | None:
    """Return the stored credits and their time, or None when never recorded (R-S7)."""
    raw = await kv.get(conn, CREDITS_KEY)
    if raw is None:
        return None
    stored = json.loads(raw)
    return int(stored["credits"]), datetime.fromisoformat(stored["at"])


class RecordingPort:
    """A SunatPort that records Perunio's remaining credits after each successful download."""

    def __init__(self, inner: SunatPort, pool: Pool) -> None:
        self._inner = inner
        self._pool = pool
        self._pending: set[asyncio.Task[None]] = set()
        self._write_lock = asyncio.Lock()  # fair: records are written in the order they were started

    async def fetch_document(self, key: DocKey, kinds: frozenset[str]) -> Fetched:
        """Fetch through the inner port and return at once; its credits are recorded in the background.

        The caller keeps the paid files before the record can wait for a pool connection (R-S5, E-D055).
        """
        fetched = await self._inner.fetch_document(key, kinds)
        if fetched.credits_left is not None:
            task = asyncio.create_task(self._record(fetched.credits_left))
            self._pending.add(task)
            task.add_done_callback(self._pending.discard)
        return fetched

    async def settle(self) -> None:
        """Wait for the credit records started so far; a failed record is logged, never raised."""
        if self._pending:
            await asyncio.gather(*self._pending)

    async def _record(self, remaining: int) -> None:
        """Record the credits in start order, never losing a download that is already paid for.

        Any ``Exception`` is logged by type only: raising would retry the job and spend another credit
        for the same document. Only the cancellation passes.
        """
        async with self._write_lock:
            try:
                async with self._pool.connection(timeout=RECORD_TIMEOUT_SECONDS) as conn, conn.transaction():
                    await record_credits(conn, remaining)
            except Exception as err:
                # shortcut: the reading is lost until the next download's replaces it
                logger.warning("perunio credits not recorded: %s", type(err).__name__)

    async def lookup_ruc(self, ruc: str, conn: object | None = None) -> Taxpayer:
        """Pass the lookup straight through to the inner port."""
        return await self._inner.lookup_ruc(ruc, conn)
