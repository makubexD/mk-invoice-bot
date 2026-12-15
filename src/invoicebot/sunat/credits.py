"""Perunio credit bookkeeping (R-S7).

After every successful download the adapter's remaining credits are stored in
``kv``. A ``SunatBlocked`` answer sets Perunio's skip flag, and later calls are refused
before they reach the provider until a call succeeds (R-S13, E-D020). This module depends
on ``store`` and ``sunat`` only, never on ``pipeline``, ``api`` or ``events``.
"""

import asyncio
import json
import logging
from collections.abc import Coroutine
from datetime import date, datetime
from decimal import Decimal
from typing import Any

import psycopg
from psycopg import AsyncConnection

from invoicebot.logging import error_where
from invoicebot.store import kv
from invoicebot.store.db import Pool
from invoicebot.sunat.perunio_state import (
    PerunioEvent,
    PerunioNotices,
    clear_low_notice,
    low_notice,
    set_low_notice,
    skip,
    skipped,
    unskip,
)
from invoicebot.sunat.port import (
    BlockKind,
    DocKey,
    Fetched,
    SunatBlocked,
    SunatPort,
    SunatUnavailable,
    Taxpayer,
)

#: The ``kv`` key that holds the latest Perunio credit count (R-S7).
CREDITS_KEY = "perunio.credits_left"

#: The advisory-lock name that serialises credit records across processes (R-S7).
CREDITS_LOCK = "perunio.credits"

#: How long recording credits waits for a pool connection before giving up (seconds).
RECORD_TIMEOUT_SECONDS = 5

logger = logging.getLogger(__name__)


async def record_credits(conn: AsyncConnection[Any], remaining: int, fetched_at: datetime) -> bool:
    """Store the remaining Perunio credits unless a newer reading is stored; True when it wrote (R-S7).

    Under a transaction lock, the reading replaces the stored one only when the stored ``fetched_at``
    is older or missing (a value from E2a has none), so two records landing out of order across
    processes keep the later reading. Stamped by the database clock. Does not commit.
    """
    await conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (CREDITS_LOCK,))
    raw = await kv.get(conn, CREDITS_KEY)
    stored_at = None if raw is None else json.loads(raw).get("fetched_at")
    if stored_at is not None and datetime.fromisoformat(stored_at) >= fetched_at:
        return False
    cursor = await conn.execute("SELECT now()")
    [(read_at,)] = await cursor.fetchall()
    value = json.dumps(
        {"credits": remaining, "fetched_at": fetched_at.isoformat(), "at": read_at.isoformat()}
    )
    await kv.put(conn, CREDITS_KEY, value, ttl=None)
    return True


async def credits_left(conn: AsyncConnection[Any]) -> tuple[int, datetime] | None:
    """Return the stored credits and their time, or None when never recorded (R-S7)."""
    raw = await kv.get(conn, CREDITS_KEY)
    if raw is None:
        return None
    stored = json.loads(raw)
    return int(stored["credits"]), datetime.fromisoformat(stored["at"])


class RecordingPort:
    """A SunatPort that records Perunio's credits and blocks and refuses calls while blocked (R-S13)."""

    def __init__(
        self,
        inner: SunatPort,
        pool: Pool,
        notices: PerunioNotices | None = None,
        *,
        downloads: bool = True,
    ) -> None:
        self._inner = inner
        self._downloads = downloads
        self._pool = pool
        self._notices = notices
        self._pending: set[asyncio.Task[None]] = set()
        self._write_lock = asyncio.Lock()  # fair: records are written in the order they were started

    async def fetch_document(self, key: DocKey, kinds: frozenset[str]) -> Fetched:
        """Fetch through the inner port and return at once; its credits are recorded in the background.

        A skip flag from an earlier block raises ``SunatBlocked`` without calling the inner port;
        with downloads off the flag is not read, so the inner port says that instead (E-D660). A
        block from the inner port is re-raised as it came, with its paid files, and recorded in the
        background. The caller keeps the paid files before any record can wait for a pool connection
        (R-S5, E-D055).
        """
        blocked = await self._read_skip() if self._downloads else None
        if blocked is not None:
            raise SunatBlocked(blocked)
        try:
            fetched = await self._inner.fetch_document(key, kinds)
        except SunatBlocked as err:
            self._spawn(self._record_block(err.kind))
            raise
        self._spawn(self._record_success(fetched.credits_left, fetched.fetched_at))
        return fetched

    async def settle(self) -> None:
        """Wait for the records started so far; a failed record is logged, never raised."""
        if self._pending:
            await asyncio.gather(*self._pending)

    async def lookup_ruc(self, ruc: str, conn: object | None = None) -> Taxpayer:
        """Pass the lookup straight through to the inner port."""
        return await self._inner.lookup_ruc(ruc, conn)

    async def exchange_rate(self, day: date) -> Decimal:
        """Pass the rate straight through to the inner port."""
        return await self._inner.exchange_rate(day)

    async def _read_skip(self) -> BlockKind | None:
        """Return the block that stops Perunio calls, or None; an unreadable flag is a safe retry.

        Nothing was asked of the provider yet, so ``SunatUnavailable`` is raised with
        ``may_have_billed`` False. The error is logged by type only.
        """
        try:
            async with self._pool.connection(timeout=RECORD_TIMEOUT_SECONDS) as conn:
                return await skipped(conn)
        except (psycopg.Error, ValueError, TimeoutError) as err:
            logger.warning("perunio skip flag not read: %s", type(err).__name__)
            raise SunatUnavailable(None) from None

    def _spawn(self, record: Coroutine[Any, Any, None]) -> None:
        """Run ``record`` in the background, keeping the task until it ends."""
        task = asyncio.create_task(record)
        self._pending.add(task)
        task.add_done_callback(self._pending.discard)

    async def _record_success(self, remaining: int | None, fetched_at: datetime) -> None:
        """Record the credits and lift the skip flag, in start order (R-S7, R-S13).

        Never loses a download that is already paid for: any ``Exception`` is logged by type and place only,
        since raising would retry the job and spend another credit for the same document. Only the
        cancellation passes.
        """
        async with self._write_lock:
            try:
                async with self._pool.connection(timeout=RECORD_TIMEOUT_SECONDS) as conn, conn.transaction():
                    if remaining is not None and await record_credits(conn, remaining, fetched_at):
                        await self._settle_low_notice(conn, remaining)
                    await unskip(conn)
            except Exception as err:
                # shortcut: the reading is lost until the next download's replaces it
                logger.warning("perunio credits not recorded: %s at %s", type(err).__name__, error_where(err))

    async def _record_block(self, kind: BlockKind) -> None:
        """Set the skip flag and tell the admin, once per event (R-S13, E-D020).

        The notice goes out in the transaction that set the flag, and only for the call that set it.
        """
        async with self._write_lock:
            try:
                async with self._pool.connection(timeout=RECORD_TIMEOUT_SECONDS) as conn, conn.transaction():
                    if await skip(conn, kind) and self._notices is not None:
                        await self._notices.notify(conn, PerunioEvent(kind))
            except Exception as err:
                logger.warning("perunio block not recorded: %s at %s", type(err).__name__, error_where(err))

    async def _settle_low_notice(self, conn: AsyncConnection[Any], remaining: int) -> None:
        """Send the low-credit notice once per dip and clear it after a recharge (R-S13, BR-F24).

        Decided on the reading just stored, in the transaction that stored it.
        """
        if self._notices is None:
            return
        threshold = self._notices.low_credits
        marker = await low_notice(conn)
        if remaining <= threshold and marker is None:
            await set_low_notice(conn, remaining)
            await self._notices.notify(conn, PerunioEvent("low_credits", remaining, threshold))
        elif marker is not None and remaining > threshold and remaining > marker:
            await clear_low_notice(conn)
