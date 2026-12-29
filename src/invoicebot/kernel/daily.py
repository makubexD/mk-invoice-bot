"""Run the modules' tasks: their ``TaskContext``, the ops loop's daily ones and the periodic loops (R-C21)."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from functools import partial
from typing import Any

from psycopg import AsyncConnection

from invoicebot.channels.base import Button, InboundMessage, Link
from invoicebot.kernel import store
from invoicebot.kernel.access import Roles, areas_for
from invoicebot.kernel.context import KernelServices, context_for, fit, fit_buttons, heading
from invoicebot.kernel.live_settings import LiveSettings
from invoicebot.kernel.registry import (
    K_BOT,
    Module,
    ModuleContext,
    PeriodicTask,
    Registry,
    TaskContext,
)
from invoicebot.kernel.texts import LiveTexts
from invoicebot.logging import error_where
from invoicebot.ops.daily import DailyTask, StuckHook
from invoicebot.pipeline.intake import LOCK_PREFIX
from invoicebot.pipeline.outgoing import Addressee, outbound, queue_message, queue_outbound
from invoicebot.store.db import Pool

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class DailySettings:
    """What a daily task needs beyond the services: whose it is, the clock and the focus timeout."""

    owner: str
    clock: Callable[[], datetime]
    focus_timeout: timedelta
    admins: frozenset[str] = frozenset()


@dataclass(eq=False)
class KernelTaskContext:
    """The context one module's tasks get; each ``transaction()`` commits on its own."""

    pool: Pool
    module: Module
    services: KernelServices
    texts: LiveTexts
    owner: str
    clock: Callable[[], datetime]
    focus_timeout: timedelta
    admins: frozenset[str] = frozenset()

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[AsyncConnection[Any]]:
        """Open a pool connection and a transaction around the ``with`` body."""
        async with self.pool.connection() as conn, conn.transaction():
            yield conn

    @property
    def timezone(self) -> str:
        """The owner's time zone."""
        return self.services.timezone

    @property
    def settings(self) -> LiveSettings:
        """Every enabled module's settings as they are now (R-A16)."""
        return self.services.settings

    def now(self) -> datetime:
        """The injected clock's time."""
        return self.clock()

    def as_module(self, name: str) -> KernelTaskContext | None:
        """This task's context as the module ``name``; None while it is off (E-D292)."""
        registry = self.services.registry
        return replace(self, module=registry.by_name(name)) if registry.has(name) else None

    async def notify(
        self,
        conn: AsyncConnection[Any],
        profile_id: str,
        text_id: str,
        *,
        record: str | None = None,
        buttons: tuple[Button, ...] = (),
        **values: object,
    ) -> None:
        """Queue the catalog text, under the area and ``record`` heading, to ``profile_id`` (R-K10, R-G20)."""
        to = Addressee(self.services.recipient_channel(profile_id), profile_id)
        body = f"{heading(self.module.area, record)}\n{self.texts[text_id].format(**values)}"
        buttons = fit_buttons(buttons)
        await queue_message(conn, to, fit(body, buttons), rule_id=text_id, buttons=buttons)

    async def notify_links(
        self,
        conn: AsyncConnection[Any],
        profile_id: str,
        text_id: str,
        links: tuple[Link, ...],
        *,
        record: str | None = None,
        **values: object,
    ) -> None:
        """Queue the catalog text as ``notify`` does, with ``links`` under it (R-K10, D194, E-D861).

        The links travel with the message, as the one of ``ModuleContext.reply_link`` does.
        """
        to = Addressee(self.services.recipient_channel(profile_id), profile_id)
        body = f"{heading(self.module.area, record)}\n{self.texts[text_id].format(**values)}"
        await queue_outbound(conn, outbound(to, fit(body, ()), rule_id=text_id, links=links))

    async def open_focus(
        self, conn: AsyncConnection[Any], profile_id: str, step: str, state: dict[str, Any]
    ) -> bool:
        """Open this module's focus for ``profile_id`` unless a live one exists (R-G32, R-K8, D6)."""
        await conn.execute(store.LOCK_SQL, (LOCK_PREFIX + profile_id,))
        now = await store.db_now(conn)
        focus = await store.get_focus(conn, profile_id)
        if focus is not None and now - focus.last_activity_at <= self.focus_timeout:
            return False
        await store.set_focus(conn, profile_id, self.module.name, step, {**state, K_BOT: True}, now)
        return True

    async def holders(self, conn: AsyncConnection[Any], area: str) -> tuple[str, ...]:
        """Return the profile ids, config and database people, that hold ``area`` now (R-K11)."""
        return await holders_of(conn, Roles(self.owner, self.admins), area)

    async def message_context(self, conn: AsyncConnection[Any], msg: InboundMessage) -> ModuleContext:
        """Lock the person and return ``msg``'s context, with the focus only if still ours (R-K8)."""
        await conn.execute(store.LOCK_SQL, (LOCK_PREFIX + msg.profile_id,))
        focus = await store.get_focus(conn, msg.profile_id)
        if focus is not None and focus.module != self.module.name:
            focus = None
        ctx = await context_for(conn, msg, self.module, focus, self.texts, self.services)
        if focus is not None:
            # A later message may have touched the focus: a job's write never moves the stamp back.
            ctx.now = max(ctx.now, focus.last_activity_at)
            # R-K47: the answer of a job is the moment the person's clock starts, not the press.
            ctx.stamp_now = max(ctx.now, await store.db_now(conn))
        return ctx


async def holders_of(conn: AsyncConnection[Any], roles: Roles, area: str) -> tuple[str, ...]:
    """Return the profile ids, config and database people, that hold ``area`` now (R-K11)."""
    people = await store.people_with_grant(conn, area, await store.db_now(conn))
    return tuple(
        profile_id
        for profile_id, granted in people
        if area in areas_for(roles.of(profile_id), frozenset({area}) if granted else frozenset())
    )


def module_daily_tasks(
    registry: Registry,
    pool: Pool,
    services: KernelServices,
    texts: LiveTexts,
    settings: DailySettings,
) -> tuple[DailyTask, ...]:
    """Return one ops task per module task, keyed ``erp_<module>_<task>`` (R-C21).

    A task's error propagates; ``ops.daily.run_due`` logs it and keeps the day's claim.
    """
    tasks: list[DailyTask] = []
    for module in registry.modules:
        context = task_context(module, pool, services, texts, settings)
        tasks.extend(
            DailyTask(f"erp_{module.name}_{task.key}", task.at, partial(task.run, context))
            for task in module.daily
        )
    return tuple(tasks)


def module_periodic_loops(
    registry: Registry,
    pool: Pool,
    services: KernelServices,
    texts: LiveTexts,
    settings: DailySettings,
    on_stuck: StuckHook | None = None,
) -> tuple[Callable[[], Awaitable[None]], ...]:
    """Return one forever-loop per periodic module task, for the app to run and cancel (E-D050).

    ``on_stuck`` hears a task that has failed ``PERIODIC_STUCK_AFTER`` times or more in a row (BR-O08).
    """
    return tuple(
        partial(_forever, module.name, task, task_context(module, pool, services, texts, settings), on_stuck)
        for module in registry.modules
        for task in module.periodic
    )


def task_context(
    module: Module,
    pool: Pool,
    services: KernelServices,
    texts: LiveTexts,
    settings: DailySettings,
) -> KernelTaskContext:
    """Return ``module``'s task context."""
    s = settings
    return KernelTaskContext(pool, module, services, texts, s.owner, s.clock, s.focus_timeout, s.admins)


async def _forever(
    module_name: str, task: PeriodicTask, context: TaskContext, on_stuck: StuckHook | None
) -> None:
    await repeat(f"{module_name}_{task.key}", task.every, partial(task.run, context), on_stuck)


#: A periodic run that lasts longer than this is stopped and counts as a failure, so a hung call
#: cannot silence the task for good.
PERIODIC_RUN_TIMEOUT_S = 900


#: Failures in a row from which each failed run tells ``on_stuck``; its rate limit dedupes (BR-O08).
PERIODIC_STUCK_AFTER = 3


async def repeat(
    name: str,
    every: timedelta,
    run: Callable[[], Awaitable[None]],
    on_stuck: StuckHook | None = None,
) -> None:
    """Wait ``every``, run, and repeat; only cancellation ends it.

    A failure or timeout is logged with the count of runs failed in a row, and the first run that
    works again says so, so a task that keeps failing shows in the log without a message per success.
    From the ``PERIODIC_STUCK_AFTER``-th failure in a row, each failed run also tells ``on_stuck``,
    whose alert is rate-limited per task (BR-O08). The first good run after that tells it with 0,
    meaning the task works again.
    """
    failures = 0
    while True:
        await asyncio.sleep(every.total_seconds())
        try:
            async with asyncio.timeout(PERIODIC_RUN_TIMEOUT_S) as deadline:
                await run()
        except TimeoutError as err:
            failures += 1
            what = "timed out" if deadline.expired() else f"failed: {type(err).__name__}"
            logger.error(
                "periodic task %s %s (%d in a row)",
                name,
                what,
                failures,
                extra={"where": error_where(err.__cause__ or err)},
            )
        except Exception as err:  # the job runner's boundary: one failure must not end the loop
            failures += 1
            logger.error(
                "periodic task %s failed: %s (%d in a row)",
                name,
                type(err).__name__,
                failures,
                extra={"where": error_where(err)},
            )
        else:
            if failures:
                logger.info("periodic task %s works again after %d failures", name, failures)
            if failures >= PERIODIC_STUCK_AFTER and on_stuck is not None:
                await _tell_stuck(name, 0, on_stuck)
            failures = 0
            continue
        if failures >= PERIODIC_STUCK_AFTER and on_stuck is not None:
            await _tell_stuck(name, failures, on_stuck)


async def _tell_stuck(name: str, failures: int, on_stuck: StuckHook) -> None:
    try:
        await on_stuck(name, failures)
    except Exception as err:  # the job runner's boundary: a failed alert must not end the loop
        logger.error("periodic task %s alert failed: %s", name, type(err).__name__)
