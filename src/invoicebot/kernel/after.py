"""Run a module's work after its message commits (D5): Drive and Sheets never hold a person's lock.

The front door starts the jobs a handler queued with ``after_commit`` once the message transaction is
committed. Jobs run one after the other in one task, each with the module's ``TaskContext``.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Sequence
from datetime import timedelta

from invoicebot.kernel.context import KernelServices
from invoicebot.kernel.daily import DailySettings, KernelTaskContext
from invoicebot.kernel.registry import Module, TaskContext
from invoicebot.kernel.texts import LiveTexts
from invoicebot.logging import error_where
from invoicebot.store.db import Pool
from invoicebot.store.ops_state import claim

logger = logging.getLogger(__name__)

type AfterJob = Callable[[TaskContext], Awaitable[None]]

_JOB_FAILED = "K-033"
_JOB_FAILED_EVERY = timedelta(days=1)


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

    def start(self, module: Module, jobs: Sequence[AfterJob]) -> None:
        """Run ``jobs`` one after the other in a new task; a job's failure never stops the next."""
        if not jobs:
            return
        s = self._settings
        context = KernelTaskContext(
            self._pool, module, self._services, self._texts, s.owner, s.clock, s.focus_timeout, s.admins
        )
        task = asyncio.create_task(self._run(module, context, tuple(jobs)))
        self._running.add(task)
        task.add_done_callback(self._running.discard)

    async def settle(self) -> None:
        """Wait for every running job task to finish."""
        # Only unfinished ones: a finished task may still be listed until its callback runs, and
        # awaiting it would not yield, so that callback would never run.
        while running := [task for task in self._running if not task.done()]:
            await asyncio.gather(*running)

    async def _run(self, module: Module, context: KernelTaskContext, jobs: tuple[AfterJob, ...]) -> None:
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

    async def _tell_admins(self, module: Module, context: KernelTaskContext) -> None:
        """Queue K-033 to the owner and the admins, at most once a day per module (E-D505).

        The sender already got their reply. One outage fails many jobs, so the window stops a
        flood that would push an admin's held notices out.
        """
        try:
            async with context.transaction() as conn:
                if not await claim(conn, f"{_JOB_FAILED}:{module.name}", _JOB_FAILED_EVERY):
                    return
                for admin in sorted({context.owner, *await context.holders(conn, "admin")}):
                    await context.notify(conn, admin, _JOB_FAILED, module=module.title)
        # D5: the same boundary as the job's; a failed alert must not stop the next job.
        except Exception as exc:
            logger.error(
                "ERP module %s after-commit alert failed",
                module.name,
                extra={"erp_module": module.name, "error_type": type(exc).__name__},
            )
