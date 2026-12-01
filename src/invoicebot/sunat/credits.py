"""Perunio credit bookkeeping (R-S7).

After every successful download the adapter's remaining credits are stored in
``kv``. This module depends on ``store.kv`` only, never on ``pipeline``, ``api``
or ``events``.
"""

import json
import logging
from datetime import datetime
from typing import Any

import psycopg
from psycopg import AsyncConnection

from invoicebot.store import kv
from invoicebot.store.db import Pool
from invoicebot.sunat.port import DocKey, Fetched, SunatPort, Taxpayer

#: The ``kv`` key that holds the latest Perunio credit count (R-S7).
CREDITS_KEY = "perunio.credits_left"

logger = logging.getLogger(__name__)


async def record_credits(conn: AsyncConnection[Any], remaining: int) -> None:
    """Store the remaining Perunio credits, stamped by the database clock (R-S7). Does not commit."""
    cursor = await conn.execute("SELECT now()")
    row = await cursor.fetchone()
    assert row is not None  # noqa: S101  SELECT now() always returns one row
    value = json.dumps({"credits": remaining, "at": row[0].isoformat()})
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

    async def fetch_document(self, key: DocKey, kinds: frozenset[str]) -> Fetched:
        """Fetch through the inner port, then record its credits when it reports them."""
        fetched = await self._inner.fetch_document(key, kinds)
        if fetched.credits_left is not None:
            await self._record(fetched.credits_left)
        return fetched

    async def _record(self, remaining: int) -> None:
        """Record the credits, never losing a download that is already paid for."""
        try:
            async with self._pool.connection() as conn, conn.transaction():
                await record_credits(conn, remaining)
        except psycopg.Error as err:
            # shortcut: the reading is lost until the next download. Raising would retry the job
            # and spend another credit for the same document.
            logger.warning("perunio credits not recorded: %s", type(err).__name__)

    async def lookup_ruc(self, ruc: str) -> Taxpayer:
        """Pass the lookup straight through to the inner port."""
        return await self._inner.lookup_ruc(ruc)
