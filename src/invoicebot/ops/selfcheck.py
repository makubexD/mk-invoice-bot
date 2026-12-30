"""The self-alerts: outbox backlog (BR-O01), disk usage (BR-O02) and overdue jobs (BR-O07) (S15.2).

Gap ``github`` rows waiting on a ``SendLater`` stay ``pending`` in the outbox, so
they count toward BR-O01 once a send was tried (failed, or postponed by the channel)
or once past their ``run_after``: a backlog that grows while GitHub is down is exactly
the signal BR-O01 exists to raise. A row never tried and not yet due is held on purpose
and does not count. Both alerts share the
``ops_state`` rate limit with the other self-alerts (BR-O01 to BR-O04, D114).
"""

import asyncio
import logging
import shutil
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Any, cast

from psycopg import AsyncConnection

from invoicebot.config.models import Profile, SelfAlerts
from invoicebot.ops.backup import (
    BACKUP_OK_KEY,
    BACKUP_STALE_AFTER,
    RULE_BACKUP_ALERT,
    STALE_BACKUP_KEY,
)
from invoicebot.ops.daily import DAILY_TASK_TIMEOUT_S, RULE_DAILY_FAILED
from invoicebot.pipeline.outgoing import queue_rate_limited_alert
from invoicebot.queue.held import AREA_LOST
from invoicebot.rules.messages_es import BACKUP_REASON_DESC, MESSAGES
from invoicebot.store import ops_state, padron
from invoicebot.store.clock import db_now
from invoicebot.store.db import Pool
from invoicebot.store.ops_state import not_claimed_since

logger = logging.getLogger(__name__)

#: How often the loop checks the outbox and the disk (S15.2).
SELFCHECK_SWEEP_S = 300

#: The outbox state of a row that has not been sent yet (migrations/versions/0003_outbox_retry.py).
PENDING = "pending"

#: The unsent messages (BR-O01): those waiting, and those given up after failed sends since the last
#: alert, or within one alert window before any. A row closed because its person lost the area was
#: never meant to go, and a pending row never tried and not yet due is scheduled for later. A
#: postponed send leaves ``attempts`` at 0 and sets ``last_error``, so both tell a tried row.
UNSENT_SQL = """
    SELECT count(*) FILTER (WHERE state = 'pending'),
           now() - min(created_at) FILTER (WHERE state = 'pending'),
           count(*),
           now() - min(created_at)
    FROM outbox
    WHERE (state = 'pending' AND NOT (attempts = 0 AND last_error IS NULL AND run_after > now()))
       OR (state = 'dead' AND attempts > 0 AND last_error IS DISTINCT FROM %(area_lost)s
           AND run_after > coalesce(%(told_at)s, now() - %(every)s))
"""

#: The rule ids, which are also the ``ops_state`` rate-limit keys (BR-O01, BR-O02, BR-O07).
RULE_OUTBOX_BACKLOG = "BR-O01"
RULE_DISK = "BR-O02"
RULE_JOBS_OVERDUE = "BR-O07"
RULE_DAILY_STALE = "BR-O09"
RULE_PADRON_STALE = "BR-O10"

#: A daily task whose last claim is older than this has stopped running (BR-O09): a day and two hours.
DAILY_STALE_AFTER = timedelta(hours=26)

#: The padrón is refreshed weekly; older than this, a week plus slack, it has stopped (BR-O10).
PADRON_STALE_AFTER = timedelta(days=9)

#: Jobs overdue while no worker holds any job (BR-O07): the one worker takes its jobs in turn, so a
#: queue behind a busy worker is not stuck. The age is the oldest ``run_after``.
OVERDUE_JOBS_SQL = """
    SELECT count(*), now() - min(run_after) FROM jobs
    WHERE run_after < now() - %s
      AND NOT EXISTS (SELECT 1 FROM jobs WHERE lease_until > now())
"""


@dataclass(frozen=True)
class Watch:
    """The daily tasks the self-check expects to run, and when this process started (BR-O09)."""

    daily_keys: tuple[str, ...] = ()
    started: float = field(default_factory=time.monotonic)
    clock: Callable[[], float] = time.monotonic

    def up_for(self) -> timedelta:
        """How long this process has been running."""
        return timedelta(seconds=self.clock() - self.started)


def disk_used_pct(path: Path) -> float:
    """Return the used percentage (0-100) of the volume that holds ``path`` (BR-O02)."""
    usage = shutil.disk_usage(path)
    return usage.used / usage.total * 100


def _age_text(age: timedelta) -> str:
    """Render a pending row's age in whole minutes under an hour, else in whole hours."""
    minutes = int(age.total_seconds() // 60)
    if minutes < 60:
        return f"{minutes} min"
    return f"{minutes // 60} h"


async def check(
    pool: Pool,
    profiles: Mapping[str, Profile],
    alerts: SelfAlerts,
    data_dir: Path,
    disk_usage: Callable[[Path], float],
    watch: Watch | None = None,
) -> None:
    """Queue BR-O01, BR-O02, BR-O07, BR-O09 and BR-O10's rate-limited admin alerts at a threshold.

    The unsent counts and ages come from one query on the database clock; a message
    given up raises BR-O01 too, whatever the thresholds. Gap ``github`` rows waiting
    on a ``SendLater`` count toward BR-O01 once a send was tried or they are due, not while
    never tried and scheduled for later; held rows wait for their person and do not (E-D220). Both alerts
    are queued in one transaction per check run. ``disk_usage`` returns the used
    percentage of the volume and is called off the event loop.
    """
    every = timedelta(hours=alerts.realert_hours)
    async with pool.connection() as conn:
        told_at = await ops_state.last(conn, RULE_OUTBOX_BACKLOG)
        values = {"area_lost": AREA_LOST, "told_at": told_at, "every": every}
        cur = await conn.execute(UNSENT_SQL, values)
        row = await cur.fetchone()
    if row is None:
        raise RuntimeError("the count of unsent outbox rows yielded no row")
    waiting, unsent = int(row[0]), int(row[2])
    waiting_age = cast(timedelta | None, row[1])
    oldest = cast(timedelta | None, row[3])
    async with pool.connection() as conn:
        cur = await conn.execute(OVERDUE_JOBS_SQL, (timedelta(minutes=alerts.outbox_backlog.max_age_min),))
        overdue = await cur.fetchone()
    pct = await asyncio.to_thread(disk_usage, data_dir)
    stopped = [] if watch is None else await _daily_stopped(pool, watch)

    backlog = alerts.outbox_backlog
    too_many = waiting > backlog.max_rows
    too_old = waiting_age is not None and waiting_age > timedelta(minutes=backlog.max_age_min)
    given_up = unsent > waiting
    # Logged after the commit, so a line never claims an alert that was rolled back.
    queued: list[dict[str, object]] = []
    async with pool.connection() as conn, conn.transaction():
        if too_many or too_old or given_up:
            text = MESSAGES[RULE_OUTBOX_BACKLOG].format(
                n=unsent, age=_age_text(oldest) if oldest is not None else "0 min"
            )
            if await queue_rate_limited_alert(
                conn, profiles, RULE_OUTBOX_BACKLOG, every, RULE_OUTBOX_BACKLOG, text
            ):
                queued.append({"rule_id": RULE_OUTBOX_BACKLOG, "count": unsent})
        if overdue is not None and int(overdue[0]) > 0:
            text = MESSAGES[RULE_JOBS_OVERDUE].format(n=int(overdue[0]), age=_age_text(overdue[1]))
            if await queue_rate_limited_alert(
                conn, profiles, RULE_JOBS_OVERDUE, every, RULE_JOBS_OVERDUE, text
            ):
                queued.append({"rule_id": RULE_JOBS_OVERDUE, "count": int(overdue[0])})
        if pct > alerts.disk_pct:
            text = MESSAGES[RULE_DISK].format(pct=round(pct))
            if await queue_rate_limited_alert(conn, profiles, RULE_DISK, every, RULE_DISK, text):
                queued.append({"rule_id": RULE_DISK, "disk_pct": round(pct)})
        queued += await _queue_stale_alerts(conn, profiles, every, stopped)
        if watch is not None and "backup" in watch.daily_keys:
            queued += await _queue_backup_alert(conn, profiles, every)
    for fields in queued:
        logger.info("selfcheck_alert_queued", extra=fields)


async def _queue_stale_alerts(
    conn: AsyncConnection[Any], profiles: Mapping[str, Profile], every: timedelta, stopped: list[str]
) -> list[dict[str, object]]:
    """Queue BR-O09 for each stopped daily task and BR-O10 for an old padron; return their log fields."""
    queued: list[dict[str, object]] = []
    for key in stopped:
        text = MESSAGES[RULE_DAILY_STALE].format(
            task=key, hours=int(DAILY_STALE_AFTER.total_seconds() // 3600)
        )
        if await queue_rate_limited_alert(
            conn, profiles, f"{RULE_DAILY_STALE}:{key}", every, RULE_DAILY_STALE, text
        ):
            queued.append({"rule_id": RULE_DAILY_STALE, "task": key})
    loaded = await padron.loaded_at(conn)
    now = await db_now(conn)
    if loaded is not None and now - loaded > PADRON_STALE_AFTER:
        text = MESSAGES[RULE_PADRON_STALE].format(days=(now - loaded).days)
        if await queue_rate_limited_alert(conn, profiles, RULE_PADRON_STALE, every, RULE_PADRON_STALE, text):
            queued.append({"rule_id": RULE_PADRON_STALE, "age_days": (now - loaded).days})
    return queued


async def _queue_backup_alert(
    conn: AsyncConnection[Any], profiles: Mapping[str, Profile], every: timedelta
) -> list[dict[str, object]]:
    """Queue BR-O04 when backups once worked and none has for too long (a killed run alerts nobody).

    A backup that never succeeded has no stamp, so a fresh install stays quiet. A failure told within that
    time already says why, so this one stays quiet; its own rate key never holds that alert back.
    """
    told = [RULE_BACKUP_ALERT, f"{RULE_DAILY_FAILED}:backup"]
    old, never = await not_claimed_since(conn, [BACKUP_OK_KEY, *told], BACKUP_STALE_AFTER)
    failure_told_lately = any(key not in old and key not in never for key in told)
    if BACKUP_OK_KEY not in old or failure_told_lately or not await _backup_run_died(conn):
        return []
    text = MESSAGES[RULE_BACKUP_ALERT].format(reason_desc=BACKUP_REASON_DESC["unfinished"])
    if not await queue_rate_limited_alert(conn, profiles, STALE_BACKUP_KEY, every, RULE_BACKUP_ALERT, text):
        return []
    return [{"rule_id": RULE_BACKUP_ALERT}]


async def _backup_run_died(conn: AsyncConnection[Any]) -> bool:
    """Whether a run started after the last upload and is past the time a daily run may take (BR-O04).

    Without one, the stamp is old only because the host was off or today's run is still going.
    """
    over, _ = await not_claimed_since(conn, ["backup"], timedelta(seconds=DAILY_TASK_TIMEOUT_S))
    started = await ops_state.last(conn, "backup")
    uploaded = await ops_state.last(conn, BACKUP_OK_KEY)
    return bool(over) and started is not None and uploaded is not None and started > uploaded


async def _daily_stopped(pool: Pool, watch: Watch) -> list[str]:
    """The daily keys last claimed, or never claimed, over :data:`DAILY_STALE_AFTER` ago.

    Only after that much uptime: the tasks claim one after another, so after a stop the first
    self-check would name every task still waiting its turn.
    """
    if watch.up_for() < DAILY_STALE_AFTER:
        return []
    async with pool.connection() as conn:
        old, never = await not_claimed_since(conn, watch.daily_keys, DAILY_STALE_AFTER)
    return [*old, *never]


async def selfcheck_forever(
    pool: Pool,
    profiles: Mapping[str, Profile],
    alerts: SelfAlerts,
    data_dir: Path,
    disk_usage: Callable[[Path], float],
    watch: Watch | None = None,
) -> None:
    """Run the self-check every ``SELFCHECK_SWEEP_S`` seconds (S15.2)."""
    while True:
        await asyncio.sleep(SELFCHECK_SWEEP_S)  # first, so the worker has taken its queue after a start
        await check(pool, profiles, alerts, data_dir, disk_usage, watch)
