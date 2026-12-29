"""Run a module's work after its message commits (D5): Drive and Sheets never hold a person's lock.

The front door starts the jobs a handler queued with ``after_commit`` once the message transaction is
committed. Jobs run one after the other in one task, each with the module's ``TaskContext``.

The jobs live in memory, so a marker is stored in the message's own transaction and removed once they have
all run. A marker found at start-up means a restart or a crash cut its jobs off.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Sequence
from datetime import timedelta
from typing import Any
from uuid import uuid4

from psycopg import AsyncConnection

from invoicebot.kernel import store
from invoicebot.kernel.context import KernelServices
from invoicebot.kernel.daily import DailySettings, KernelTaskContext
from invoicebot.kernel.registry import Module, TaskContext
from invoicebot.kernel.texts import LiveTexts
from invoicebot.logging import error_where
from invoicebot.store.db import Pool
from invoicebot.store.ops_state import claim, delete, stamp, take

logger = logging.getLogger(__name__)

type AfterJob = Callable[[TaskContext], Awaitable[None]]

_JOB_FAILED = "K-033"
_JOB_FAILED_EVERY = timedelta(days=1)
_RUNNING = "after_running"


class AfterCommit:
    """Starts a module's after-commit jobs in the background and lets a caller wait for them."""

    def __init__(
        self,
        pool: Pool,
        services: KernelServices,
        texts: LiveTexts,
        settings: DailySettings,
    ) -> None:
        self._pool = pool
        self._services = services
        self._texts = texts
        self._settings = settings
        self._running: set[asyncio.Task[None]] = set()

    async def mark(self, conn: AsyncConnection[Any], module: Module) -> str:
        """Store that ``module`` has jobs to run, in the caller's transaction, and return the marker."""
        marker = f"{_RUNNING}:{module.name}:{uuid4().hex}"
        await stamp(conn, marker)
        return marker

    def start(
        self,
        module: Module,
        jobs: Sequence[AfterJob],
        marker: str | None = None,
        person: str | None = None,
    ) -> None:
        """Run ``jobs`` one after the other in a new task; a job's failure never stops the next.

        ``marker`` is what :meth:`mark` returned; it is removed once every job has run. ``person`` is
        whose step the jobs work for: its idle clock starts when they end (R-K47).
        """
        if not jobs:
            return
        task = asyncio.create_task(self._run(module, self._context(module), tuple(jobs), marker, person))
        self._running.add(task)
        task.add_done_callback(self._running.discard)

    async def settle(self) -> None:
        """Wait for every running job task to finish."""
        # Only unfinished ones: a finished task may still be listed until its callback runs, and
        # awaiting it would not yield, so that callback would never run.
        while running := [task for task in self._running if not task.done()]:
            await asyncio.gather(*running)

    async def report_unfinished(self, modules: Sequence[Module]) -> None:
        """Tell the admins about jobs an earlier run never finished (K-033).

        Call it at start-up, before any message is taken: every marker found then is a leftover. A
        cut-off job may have done its work, so K-033 claims no loss (E-D123).
        """
        async with self._pool.connection() as conn, conn.transaction():
            await store.clear_working(conn)  # R-K47: a cut-off job leaves its step marked
        for module in modules:
            context = self._context(module)
            try:
                async with context.transaction() as conn:
                    if await take(conn, f"{_RUNNING}:{module.name}:"):
                        logger.error(
                            "ERP module %s had after-commit jobs cut off by a restart",
                            module.name,
                            extra={"erp_module": module.name},
                        )
                        await self._queue_alert(conn, module, context)
            # D5: a boundary like a job's; the marker stays for the next start.
            except Exception as exc:
                self._log_alert_failed(module, exc)

    def _context(self, module: Module) -> KernelTaskContext:
        s = self._settings
        return KernelTaskContext(
            self._pool, module, self._services, self._texts, s.owner, s.clock, s.focus_timeout, s.admins
        )

    async def _run(
        self,
        module: Module,
        context: KernelTaskContext,
        jobs: tuple[AfterJob, ...],
        marker: str | None,
        person: str | None,
    ) -> None:
        """Run each job; a failed one is logged and told to the admins (K-033).

        The log carries the module and the error type only, since an error can echo row values.
        """
        for job in jobs:
            try:
                await job(context)
            # D5: the message is already committed, so a job is a boundary and its failure ends here.
            except Exception as exc:
                logger.error(
                    "ERP module %s after-commit job failed",
                    module.name,
                    extra={
                        "erp_module": module.name,
                        "error_type": type(exc).__name__,
                        "where": error_where(exc),
                    },
                )
                await self._tell_admins(module, context)
        # Not in a ``finally``: a cancelled job must leave its marker for the next start.
        if person is not None:
            await self._restart_clock(module, context, person)
        if marker is not None:
            await self._unmark(module, marker)

    async def _restart_clock(self, module: Module, context: KernelTaskContext, person: str) -> None:
        """The work ended: the person's step, if still open, is idle from now (R-K47)."""
        try:
            async with context.transaction() as conn:
                await store.restart_after_work(
                    conn, person, module.name, int(self._settings.focus_timeout.total_seconds() // 60)
                )
        # D5: the jobs ran; a step left marked as working ends at the focus timeout (R-K8) or at start-up.
        except Exception as exc:
            logger.error(
                "ERP module %s idle clock restart failed",
                module.name,
                extra={"erp_module": module.name, "error_type": type(exc).__name__},
            )

    async def _unmark(self, module: Module, marker: str) -> None:
        try:
            async with self._pool.connection() as conn, conn.transaction():
                await delete(conn, marker)
        # D5: the jobs ran; a marker left behind costs one alert at the next start.
        except Exception as exc:
            logger.error(
                "ERP module %s after-commit marker stayed",
                module.name,
                extra={"erp_module": module.name, "error_type": type(exc).__name__},
            )

    async def _tell_admins(self, module: Module, context: KernelTaskContext) -> None:
        try:
            async with context.transaction() as conn:
                await self._queue_alert(conn, module, context)
        # D5: the same boundary as the job's; a failed alert must not stop the next job.
        except Exception as exc:
            self._log_alert_failed(module, exc)

    async def _queue_alert(
        self, conn: AsyncConnection[Any], module: Module, context: KernelTaskContext
    ) -> None:
        """Queue K-033 to the owner and the admins, at most once a day per module (E-D505).

        The sender already got their reply. One outage fails many jobs, so the window stops a
        flood that would push an admin's held notices out.
        """
        if not await claim(conn, f"{_JOB_FAILED}:{module.name}", _JOB_FAILED_EVERY):
            return
        for admin in sorted({context.owner, *await context.holders(conn, "admin")}):
            await context.notify(conn, admin, _JOB_FAILED, module=module.title)

    def _log_alert_failed(self, module: Module, exc: Exception) -> None:
        logger.error(
            "ERP module %s after-commit alert failed",
            module.name,
            extra={"erp_module": module.name, "error_type": type(exc).__name__},
        )
