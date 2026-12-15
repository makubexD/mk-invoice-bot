"""Worker loop that runs durable jobs (S1.4, R-9.4).

A worker holds one dedicated autocommit connection with ``LISTEN jobs`` for its
whole lifetime. Each cycle it drains every claimable job and then waits for the
next ``NOTIFY`` (or an idle timeout, as a safety net) before draining again.
The ``LISTEN`` is active before the first drain so a notification that arrives
while no job is claimable is not lost.

A job is claimed on one pooled connection, its handler runs with no database
transaction open, and its outcome is recorded on another pooled connection.
Cancellation is never swallowed: the job keeps its lease, so another worker
re-claims it once the lease expires.
"""

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

from psycopg import AsyncConnection

from invoicebot.config.models import JOB_LEASE_S
from invoicebot.logging import error_where
from invoicebot.queue.jobs import Job, OnDead, claim, complete, fail
from invoicebot.queue.retry import describe_error
from invoicebot.states import StateMoved
from invoicebot.store.db import Pool

logger = logging.getLogger(__name__)

Handler = Callable[[Job], Awaitable[None]]

#: The single heavy-work slot of this process. Heavy handlers (OCR, LLM calls)
#: must hold it with ``async with HEAVY:`` so at most one runs at a time.
HEAVY = asyncio.Semaphore(1)


def _context(job: Job) -> dict[str, object]:
    """The correlation fields of one job's log lines."""
    return {"job_id": job.id, "step": job.step, "invoice_id": job.invoice_id}


def _elapsed_ms(started: float) -> int:
    """Whole milliseconds since ``started`` on the performance counter (R-9.5)."""
    return int((time.perf_counter() - started) * 1000)


class Worker:
    """Claim and run jobs until cancelled (R-9.4)."""

    def __init__(
        self,
        pool: Pool,
        handlers: Mapping[str, Handler],
        *,
        on_dead: OnDead,
        worker_id: str = "worker-1",
        lease_s: int = JOB_LEASE_S,
        idle_timeout_s: float = 60.0,
    ) -> None:
        self._pool = pool
        self._handlers = handlers
        self._on_dead = on_dead
        self._worker_id = worker_id
        self._lease_s = lease_s
        self._idle_timeout_s = idle_timeout_s

    async def run(self) -> None:
        """Listen for jobs and run them until the task is cancelled (R-9.4)."""
        listen_conn = await self._pool.getconn()
        try:
            await listen_conn.set_autocommit(True)
            # LISTEN before the first drain: a NOTIFY committed between a drain
            # and the wait below would otherwise be lost.
            await listen_conn.execute("LISTEN jobs")
            logger.info("worker %s: listening for jobs", self._worker_id)
            while True:
                await self._drain()
                await self._wait_for_notification(listen_conn)
        finally:
            await self._release_listen_connection(listen_conn)

    async def _release_listen_connection(self, conn: AsyncConnection[Any]) -> None:
        """Give the LISTEN connection back to the pool with its defaults."""
        try:
            if not conn.closed:
                # A pooled connection must not keep receiving job notifications.
                await conn.execute("UNLISTEN *")
                await conn.set_autocommit(False)
        except Exception:  # the connection may have died while listening
            logger.warning("worker %s: could not reset the LISTEN connection", self._worker_id)
        await self._pool.putconn(conn)

    async def _drain(self) -> None:
        """Run claimable jobs one at a time until none is left (R-9.4)."""
        while True:
            async with self._pool.connection() as conn:
                job = await claim(conn, self._worker_id, self._lease_s, on_dead=self._on_dead)
            if job is None:
                return
            await self._run_job(job)

    async def _run_job(self, job: Job) -> None:
        """Run one handler outside a transaction and record the outcome.

        A handler whose guarded write lost to an earlier state change completes its job
        instead of retrying: the handler's transaction rolled back and another writer,
        such as ``/cancelar``, owns the invoice now (D95).
        """
        handler = self._handlers.get(job.step)
        if handler is None:
            await self._record_failure(job, f"unknown step: {job.step}")
            return
        context = _context(job)
        logger.info("worker %s: running job %d (%s)", self._worker_id, job.id, job.step, extra=context)
        started = time.perf_counter()
        succeeded = False
        try:
            # A hung handler would stop the one worker; past its lease it is a failed attempt (BR-O07).
            async with asyncio.timeout(self._lease_s):
                await handler(job)
            succeeded = True
        except asyncio.CancelledError:
            # Keep the lease: the job is re-claimed once it expires (R-1.11).
            raise
        except StateMoved as moved:
            logger.info(
                "invoice_moved_on",
                extra={
                    **context,
                    "expected": moved.expected,
                    "actual": moved.actual,
                    "duration_ms": _elapsed_ms(started),
                },
            )
        except Exception as exc:
            logger.warning(
                "worker %s: job %d (%s) raised %s at %s",
                self._worker_id,
                job.id,
                job.step,
                type(exc).__name__,
                error_where(exc),
                extra={**context, "duration_ms": _elapsed_ms(started)},
            )
            await self._record_failure(job, describe_error(exc))
            return
        async with self._pool.connection() as conn:
            if not await complete(conn, job):
                logger.warning(
                    "worker %s: job %d finished after losing its lease",
                    self._worker_id,
                    job.id,
                    extra={**context, "duration_ms": _elapsed_ms(started)},
                )
                return
        if succeeded:
            logger.info("job_done", extra={**context, "duration_ms": _elapsed_ms(started)})

    async def _record_failure(self, job: Job, error: str) -> None:
        """Record a failed attempt; a lost lease is only logged (R-9.4)."""
        async with self._pool.connection() as conn:
            if not await fail(conn, job, error, on_dead=self._on_dead):
                logger.warning(
                    "worker %s: job %d failed after losing its lease",
                    self._worker_id,
                    job.id,
                    extra=_context(job),
                )

    async def _wait_for_notification(self, conn: AsyncConnection[Any]) -> None:
        """Wait for one ``jobs`` notification, or the idle timeout (R-9.4)."""
        async for _notification in conn.notifies(timeout=self._idle_timeout_s):
            return
