"""The daily task loop: run each due task once per local date (R-9.11, D114).

A task is due when the owner's local time has passed its ``at`` and its
``ops_state`` claim is not from today. The claim commits before the task runs,
so a failing task reports its own failure and does not retry every sweep.
"""

import asyncio
import logging
import time as clock
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import time, timedelta

from invoicebot.config.models import Profile
from invoicebot.logging import error_where
from invoicebot.pipeline.outgoing import queue_rate_limited_alert
from invoicebot.rules.messages_es import MESSAGES
from invoicebot.store.db import Pool
from invoicebot.store.ops_state import claim_daily

logger = logging.getLogger(__name__)

#: How often the loop looks for a task that has become due (D114).
DAILY_SWEEP_S = 300


#: A task that runs longer than this is stopped and counts as failed, so one stuck task cannot hold
#: back the others (BR-O06). It is above the padrón refresh's own deadlines (two of 1800 s and a swap).
DAILY_TASK_TIMEOUT_S = 7200

#: The rule id of the admin alert for a failed or stuck daily task, and its rate-limit key prefix.
RULE_DAILY_FAILED = "BR-O06"

#: The rule id of the admin alert for a periodic task that failed again and again.
RULE_PERIODIC_STUCK = "BR-O08"

#: Called with a daily task's key after it failed or timed out.
type FailureHook = Callable[[str], Awaitable[None]]

#: Called with a periodic task's name and its failures in a row; 0 means it works again.
type StuckHook = Callable[[str, int], Awaitable[None]]

#: A time of day, or how to read one that can change while the app runs (R-A25).
type DailyTime = time | Callable[[], time]


@dataclass(frozen=True)
class DailyTask:
    """One task that runs once per local date after ``at`` in the owner's timezone."""

    key: str
    at: DailyTime
    run: Callable[[], Awaitable[None]]


def failure_alert(pool: Pool, profiles: Mapping[str, Profile], every: timedelta) -> FailureHook:
    """Return the hook that queues BR-O06 to the admins, once per ``every`` for each task."""

    async def alert(task_key: str) -> None:
        text = MESSAGES[RULE_DAILY_FAILED].format(task=task_key)
        async with pool.connection() as conn, conn.transaction():
            await queue_rate_limited_alert(
                conn, profiles, f"{RULE_DAILY_FAILED}:{task_key}", every, RULE_DAILY_FAILED, text
            )

    return alert


def stuck_alert(pool: Pool, profiles: Mapping[str, Profile], every: timedelta) -> StuckHook:
    """Return the hook that queues BR-O08 to the admins, once per ``every`` for each task."""

    async def alert(task_name: str, failures: int) -> None:
        if failures == 0:  # the task works again: nothing to tell
            return
        text = MESSAGES[RULE_PERIODIC_STUCK].format(task=task_name, n=failures)
        async with pool.connection() as conn, conn.transaction():
            await queue_rate_limited_alert(
                conn, profiles, f"{RULE_PERIODIC_STUCK}:{task_name}", every, RULE_PERIODIC_STUCK, text
            )

    return alert


def _log_failure(message: str, task_key: str, err: BaseException) -> None:
    """Log the class and the place only: an error's text can hold a RUC or a file name (R-9.16)."""
    extra = {"task": task_key, "error_type": type(err).__name__, "where": error_where(err)}
    logger.error(message, extra=extra)


async def _run_one(task: DailyTask, on_failure: FailureHook | None) -> None:
    """Run one claimed task, logging its start and outcome; a failure or timeout raises the alert."""
    logger.info("daily task started", extra={"task": task.key})
    began = clock.monotonic()
    try:
        async with asyncio.timeout(DAILY_TASK_TIMEOUT_S) as deadline:
            await task.run()
    except TimeoutError as timeout:
        if deadline.expired():
            logger.error("daily task timed out", extra={"task": task.key, "limit_s": DAILY_TASK_TIMEOUT_S})
        else:
            _log_failure("daily task failed", task.key, timeout)
    except Exception as err:  # the job runner's boundary: one task must not stop the next
        _log_failure("daily task failed", task.key, err)
    else:
        logger.info(
            "daily task finished",
            extra={"task": task.key, "seconds": round(clock.monotonic() - began, 1)},
        )
        return
    if on_failure is not None:
        try:
            await on_failure(task.key)
        except Exception as err:  # the alert must not stop the tasks after this one
            _log_failure("daily task alert failed", task.key, err)


async def run_due(
    pool: Pool, timezone: str, tasks: Sequence[DailyTask], on_failure: FailureHook | None = None
) -> list[str]:
    """Claim and run every task that is due, returning the keys whose run was started.

    Each claim is its own short transaction, committed before its task runs. A
    task that raises or runs too long is logged, ``on_failure`` is told, and the
    next task still runs; the claim stays.
    """
    started: list[str] = []
    for task in tasks:
        at = task.at() if callable(task.at) else task.at
        async with pool.connection() as conn, conn.transaction():
            claimed = await claim_daily(conn, task.key, timezone, at)
        if not claimed:
            continue
        started.append(task.key)
        await _run_one(task, on_failure)
    return started


async def daily_forever(
    pool: Pool, timezone: str, tasks: Sequence[DailyTask], on_failure: FailureHook | None = None
) -> None:
    """Run the due tasks now and every ``DAILY_SWEEP_S`` seconds (R-9.11, D114)."""
    while True:
        await run_due(pool, timezone, tasks, on_failure)
        await asyncio.sleep(DAILY_SWEEP_S)
