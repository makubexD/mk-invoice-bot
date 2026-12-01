"""Perunio credit bookkeeping (R-S7).

After every successful download the adapter's remaining credits are stored in
``kv``. This module depends on ``store.kv`` only, never on ``pipeline``, ``api``
or ``events``.
"""

import json
from collections.abc import Callable
from datetime import datetime
from typing import Any

from psycopg import AsyncConnection

from invoicebot.store import kv
from invoicebot.store.db import Pool
from invoicebot.sunat.port import DocKey, Fetched, SunatPort, Taxpayer

#: The ``kv`` key that holds the latest Perunio credit count (R-S7).
CREDITS_KEY = "perunio.credits_left"


async def record_credits(conn: AsyncConnection[Any], remaining: int, now: datetime) -> None:
    """Store the remaining Perunio credits and when they were read (R-S7). Does not commit."""
    value = json.dumps({"credits": remaining, "at": now.isoformat()})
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

    def __init__(self, inner: SunatPort, pool: Pool, now: Callable[[], datetime]) -> None:
        self._inner = inner
        self._pool = pool
        self._now = now

    async def fetch_document(self, key: DocKey, kinds: frozenset[str]) -> Fetched:
        """Fetch through the inner port, then record its credits when it reports them."""
        fetched = await self._inner.fetch_document(key, kinds)
        if fetched.credits_left is not None:
            async with self._pool.connection() as conn, conn.transaction():
                await record_credits(conn, fetched.credits_left, self._now())
        return fetched

    async def lookup_ruc(self, ruc: str) -> Taxpayer:
        """Pass the lookup straight through to the inner port."""
        return await self._inner.lookup_ruc(ruc)
