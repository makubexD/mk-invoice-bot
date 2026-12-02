"""Run the modules' daily tasks: their ``TaskContext`` and the ops loop's tasks (R-C21)."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime
from functools import partial
from typing import Any

from psycopg import AsyncConnection

from invoicebot.channels.base import Button
from invoicebot.kernel.context import KernelServices, heading
from invoicebot.kernel.registry import Module, Registry
from invoicebot.ops.daily import DailyTask
from invoicebot.pipeline.outgoing import Addressee, queue_message
from invoicebot.store.db import Pool


@dataclass(eq=False)
class KernelTaskContext:
    """The context one module's daily tasks get; each ``transaction()`` commits on its own."""

    pool: Pool
    module: Module
    services: KernelServices
    texts: Mapping[str, str]
    owner: str
    clock: Callable[[], datetime]

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[AsyncConnection[Any]]:
        """Open a pool connection and a transaction around the ``with`` body."""
        async with self.pool.connection() as conn, conn.transaction():
            yield conn

    def now(self) -> datetime:
        """The injected clock's time."""
        return self.clock()

    async def notify(
        self,
        conn: AsyncConnection[Any],
        profile_id: str,
        text_id: str,
        *,
        buttons: tuple[Button, ...] = (),
        record: str | None = None,
        **values: object,
    ) -> None:
        """Queue the catalog text, under the area and ``record`` heading, to ``profile_id`` (R-K10)."""
        to = Addressee(self.services.recipient_channel(profile_id), profile_id)
        body = f"{heading(self.module.area, record)}\n{self.texts[text_id].format(**values)}"
        await queue_message(conn, to, body, rule_id=text_id, buttons=buttons)


def module_daily_tasks(
    registry: Registry,
    pool: Pool,
    services: KernelServices,
    texts: Mapping[str, str],
    owner: str,
    clock: Callable[[], datetime],
) -> tuple[DailyTask, ...]:
    """Return one ops task per module task, keyed ``erp_<module>_<task>`` (R-C21).

    A task's error propagates; ``ops.daily.run_due`` logs it and keeps the day's claim.
    """
    tasks: list[DailyTask] = []
    for module in registry.modules:
        context = KernelTaskContext(pool, module, services, texts, owner, clock)
        tasks.extend(
            DailyTask(f"erp_{module.name}_{task.key}", task.at, partial(task.run, context))
            for task in module.daily
        )
    return tuple(tasks)
