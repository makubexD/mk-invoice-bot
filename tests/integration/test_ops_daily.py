"""Integration tests for the daily task loop (R-9.11, D114, BR-D05)."""

import asyncio
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import time, timedelta
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from invoicebot.app import _github_health
from invoicebot.config.loader import load_config
from invoicebot.github.app_token import GitHubTokenError, TokenFailure
from invoicebot.ops import daily
from invoicebot.ops.daily import DailyTask, failure_alert, run_due, stuck_alert
from invoicebot.pipeline.outgoing import RULE_GITHUB_ALERT

pytestmark = pytest.mark.asyncio(loop_scope="session")

EXAMPLE = Path(__file__).resolve().parents[2] / "config" / "example.yaml"
#: The owner timezone, where a task's local date is decided (D114).
TIMEZONE = "America/Lima"
#: Every key this file writes, so the cleanup deletes only its own claims.
KEY_PREFIX = "daily-test-"
ALL_DUE = time(0, 0)
ALMOST_MIDNIGHT = time(23, 59, 59, 999999)


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def clean_daily_keys(db_pool: AsyncConnectionPool[AsyncConnection[Any]]) -> AsyncIterator[None]:
    """Delete this file's ops_state claims before each test."""
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM ops_state WHERE key LIKE %s", (f"{KEY_PREFIX}%",))
    yield


class _FakeGitHubApp:
    """A token source that either mints a token or fails with a fixed reason (BR-D05)."""

    def __init__(self, failure: TokenFailure | None = None) -> None:
        self._failure = failure
        self.invalidations = 0

    async def token(self) -> str:
        if self._failure is not None:
            raise GitHubTokenError(self._failure)
        return "synthetic-installation-token"

    def invalidate(self) -> None:
        self.invalidations += 1


async def _delete_token_alert_state(pool: AsyncConnectionPool[AsyncConnection[Any]]) -> None:
    """Delete BR-D05's alert rows and its rate-limit claim (BR-D05)."""
    async with pool.connection() as conn:
        await conn.execute("DELETE FROM outbox WHERE payload_json->>'rule_id' = %s", (RULE_GITHUB_ALERT,))
        await conn.execute("DELETE FROM ops_state WHERE key = %s", (RULE_GITHUB_ALERT,))


@pytest_asyncio.fixture(loop_scope="session")
async def clean_token_alert(db_pool: AsyncConnectionPool[AsyncConnection[Any]]) -> AsyncIterator[None]:
    """BR-D05: start and end a token-alert test with no alert row or claim of its own."""
    await _delete_token_alert_state(db_pool)
    yield
    await _delete_token_alert_state(db_pool)


def _recorder(calls: list[str], key: str) -> Callable[[], Awaitable[None]]:
    """Return a task body that records having run under ``key``."""

    async def run() -> None:
        calls.append(key)

    return run


async def test_task_before_its_time_does_not_run(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-9.11: a task whose local time has not passed does not run."""
    calls: list[str] = []
    tasks = [DailyTask(key=f"{KEY_PREFIX}later", at=ALMOST_MIDNIGHT, run=_recorder(calls, "later"))]

    started = await run_due(db_pool, TIMEZONE, tasks)

    assert started == []
    assert calls == []


async def test_task_at_midnight_runs_once_and_not_again(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-9.11: a task at midnight runs once, and a second sweep the same day skips it."""
    key = f"{KEY_PREFIX}midnight"
    calls: list[str] = []
    tasks = [DailyTask(key=key, at=ALL_DUE, run=_recorder(calls, key))]

    first = await run_due(db_pool, TIMEZONE, tasks)
    second = await run_due(db_pool, TIMEZONE, tasks)

    assert first == [key]
    assert second == []
    assert calls == [key]


async def test_task_claimed_yesterday_runs_today(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-9.11: a claim stamped yesterday in the local zone runs at the next sweep."""
    key = f"{KEY_PREFIX}yesterday"
    async with db_pool.connection() as conn:
        await conn.execute(
            "INSERT INTO ops_state (key, last_at) VALUES (%s, now() - interval '1 day')",
            (key,),
        )
    calls: list[str] = []

    started = await run_due(db_pool, TIMEZONE, [DailyTask(key=key, at=ALL_DUE, run=_recorder(calls, key))])

    assert started == [key]
    assert calls == [key]


async def test_failing_task_does_not_stop_the_next_and_keeps_its_claim(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-9.11: a task that raises is logged, the next still runs, and its claim stays."""
    failing_key = f"{KEY_PREFIX}failing"
    next_key = f"{KEY_PREFIX}next"
    calls: list[str] = []

    async def failing() -> None:
        raise RuntimeError("task failed")

    tasks = [
        DailyTask(key=failing_key, at=ALL_DUE, run=failing),
        DailyTask(key=next_key, at=ALL_DUE, run=_recorder(calls, next_key)),
    ]

    first = await run_due(db_pool, TIMEZONE, tasks)
    second = await run_due(db_pool, TIMEZONE, tasks)

    assert first == [failing_key, next_key]
    assert calls == [next_key]
    assert second == []


async def test_claim_before_today_in_lima_runs(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-9.11: a claim one second before today in America/Lima runs at the next sweep."""
    key = f"{KEY_PREFIX}before-today"
    async with db_pool.connection() as conn:
        await conn.execute(
            """
            INSERT INTO ops_state (key, last_at)
            VALUES (
                %s,
                (date_trunc('day', now() AT TIME ZONE 'America/Lima')
                 AT TIME ZONE 'America/Lima') - interval '1 second'
            )
            """,
            (key,),
        )
    calls: list[str] = []

    started = await run_due(db_pool, TIMEZONE, [DailyTask(key=key, at=ALL_DUE, run=_recorder(calls, key))])

    assert started == [key]
    assert calls == [key]


async def test_claim_at_start_of_today_in_lima_does_not_run(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-9.11: a claim at today's start in America/Lima does not run again today."""
    key = f"{KEY_PREFIX}today"
    async with db_pool.connection() as conn:
        await conn.execute(
            """
            INSERT INTO ops_state (key, last_at)
            VALUES (
                %s,
                (date_trunc('day', now() AT TIME ZONE 'America/Lima')
                 AT TIME ZONE 'America/Lima') + interval '2 seconds'
            )
            """,
            (key,),
        )
    calls: list[str] = []

    started = await run_due(db_pool, TIMEZONE, [DailyTask(key=key, at=ALL_DUE, run=_recorder(calls, key))])

    assert started == []
    assert calls == []


async def test_github_health_failure_drops_the_cache_and_queues_one_alert(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], clean_token_alert: None
) -> None:
    """BR-D05: a token check that fails invalidates the cache and queues one admin alert."""
    cfg = load_config(EXAMPLE)
    app = _FakeGitHubApp("uninstalled")

    await _github_health(app, db_pool, cfg)

    async with db_pool.connection() as conn:
        cur = await conn.execute(
            """SELECT payload_json->>'text' FROM outbox
               WHERE payload_json->>'rule_id' = %s""",
            (RULE_GITHUB_ALERT,),
        )
        texts = [str(row[0]) for row in await cur.fetchall()]

    assert app.invalidations == 1
    assert len(texts) == 1
    assert cfg.gaps.github.repo in texts[0]


async def test_github_health_success_drops_the_cache_and_queues_no_alert(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], clean_token_alert: None
) -> None:
    """BR-D05: a token check that succeeds invalidates the cache and queues no alert."""
    cfg = load_config(EXAMPLE)
    app = _FakeGitHubApp()

    await _github_health(app, db_pool, cfg)

    async with db_pool.connection() as conn:
        cur = await conn.execute(
            "SELECT count(*) FROM outbox WHERE payload_json->>'rule_id' = %s",
            (RULE_GITHUB_ALERT,),
        )
        row = await cur.fetchone()

    assert app.invalidations == 1
    assert row is not None
    assert row[0] == 0


async def test_a_changed_time_is_read_at_the_next_sweep(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-A25: the time is read at each sweep, and a day that already ran does not run again."""
    key = f"{KEY_PREFIX}live"
    calls: list[str] = []
    now_at = [ALMOST_MIDNIGHT]
    task = DailyTask(key, lambda: now_at[0], _recorder(calls, key))

    assert await run_due(db_pool, TIMEZONE, [task]) == []
    now_at[0] = ALL_DUE
    assert await run_due(db_pool, TIMEZONE, [task]) == [key]
    now_at[0] = time(0, 1)
    assert await run_due(db_pool, TIMEZONE, [task]) == []
    assert calls == [key]


async def _fails() -> None:
    raise RuntimeError("synthetic failure")


async def test_a_task_that_works_logs_its_start_and_end_and_tells_nobody(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], caplog: pytest.LogCaptureFixture
) -> None:
    """BR-O06: start and outcome are logged for every task; no failure hook call for a good run."""
    key = f"{KEY_PREFIX}good"
    told: list[str] = []

    async def hook(task_key: str) -> None:
        told.append(task_key)

    with caplog.at_level(logging.INFO, logger="invoicebot.ops.daily"):
        await run_due(db_pool, TIMEZONE, [DailyTask(key=key, at=ALL_DUE, run=_recorder([], key))], hook)

    assert [r.getMessage() for r in caplog.records] == ["daily task started", "daily task finished"]
    assert all(r.task == key for r in caplog.records)
    assert told == []


async def test_a_failing_task_is_logged_told_and_does_not_stop_the_next(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], caplog: pytest.LogCaptureFixture
) -> None:
    """BR-O06: a task that raises is logged with its key, the hook hears it, the next task still runs."""
    bad, good = f"{KEY_PREFIX}bad", f"{KEY_PREFIX}next"
    told: list[str] = []
    calls: list[str] = []

    async def hook(task_key: str) -> None:
        told.append(task_key)

    tasks = [
        DailyTask(key=bad, at=ALL_DUE, run=_fails),
        DailyTask(key=good, at=ALL_DUE, run=_recorder(calls, good)),
    ]
    with caplog.at_level(logging.INFO, logger="invoicebot.ops.daily"):
        await run_due(db_pool, TIMEZONE, tasks, hook)

    assert told == [bad]
    assert calls == [good]
    [failed] = [r for r in caplog.records if r.getMessage() == "daily task failed"]
    # R-9.16: the class and the place, never a traceback that could hold the error's text.
    assert (failed.error_type, failed.exc_info) == ("RuntimeError", None)
    assert "test_ops_daily.py:" in failed.where


async def test_a_task_that_hangs_is_stopped_and_counts_as_failed(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """BR-O06: a task over its limit is cancelled, the hook hears it and the next task still runs."""
    monkeypatch.setattr(daily, "DAILY_TASK_TIMEOUT_S", 0.05)
    hung, good = f"{KEY_PREFIX}hung", f"{KEY_PREFIX}after"
    told: list[str] = []
    calls: list[str] = []

    async def hang() -> None:
        await asyncio.sleep(10)

    async def hook(task_key: str) -> None:
        told.append(task_key)

    tasks = [
        DailyTask(key=hung, at=ALL_DUE, run=hang),
        DailyTask(key=good, at=ALL_DUE, run=_recorder(calls, good)),
    ]
    await run_due(db_pool, TIMEZONE, tasks, hook)

    assert told == [hung]
    assert calls == [good]


async def test_the_failure_alert_reaches_the_admins_once_per_window(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-O06: the hook queues one admin alert naming the task, and a second failure adds none."""
    cfg = load_config(EXAMPLE)
    key = f"{KEY_PREFIX}alert"
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM outbox WHERE payload_json->>'rule_id' = 'BR-O06'")
        await conn.execute("DELETE FROM ops_state WHERE key LIKE 'BR-O06:%'")
    alert = failure_alert(db_pool, cfg.profiles, timedelta(hours=6))

    await alert(key)
    await alert(key)

    async with db_pool.connection() as conn:
        cur = await conn.execute(
            "SELECT payload_json->>'text' FROM outbox WHERE payload_json->>'rule_id' = 'BR-O06'"
        )
        texts = [str(row[0]) for row in await cur.fetchall()]
        await conn.execute("DELETE FROM outbox WHERE payload_json->>'rule_id' = 'BR-O06'")
        await conn.execute("DELETE FROM ops_state WHERE key LIKE 'BR-O06:%'")
    assert len(texts) == 1
    assert key in texts[0]


async def test_the_stuck_alert_reaches_the_admins_once_per_window(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-O08: the hook queues one admin alert naming the task and the count; a second adds none."""
    cfg = load_config(EXAMPLE)
    name = f"{KEY_PREFIX}mail_watch"
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM outbox WHERE payload_json->>'rule_id' = 'BR-O08'")
        await conn.execute("DELETE FROM ops_state WHERE key LIKE 'BR-O08:%'")
    alert = stuck_alert(db_pool, cfg.profiles, timedelta(hours=6))

    await alert(name, 3)
    await alert(name, 3)

    async with db_pool.connection() as conn:
        cur = await conn.execute(
            "SELECT payload_json->>'text' FROM outbox WHERE payload_json->>'rule_id' = 'BR-O08'"
        )
        texts = [str(row[0]) for row in await cur.fetchall()]
        await conn.execute("DELETE FROM outbox WHERE payload_json->>'rule_id' = 'BR-O08'")
        await conn.execute("DELETE FROM ops_state WHERE key LIKE 'BR-O08:%'")
    assert len(texts) == 1
    assert name in texts[0]
    assert "3 veces" in texts[0]


async def test_a_timeout_raised_by_the_task_is_a_failure_not_a_stuck_run(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], caplog: pytest.LogCaptureFixture
) -> None:
    """BR-O06: a task's own TimeoutError is logged as failed, not as running over the daily limit."""
    key = f"{KEY_PREFIX}own-timeout"

    async def times_out() -> None:
        raise TimeoutError

    with caplog.at_level(logging.ERROR, logger="invoicebot.ops.daily"):
        await run_due(db_pool, TIMEZONE, [DailyTask(key=key, at=ALL_DUE, run=times_out)])

    assert [r.getMessage() for r in caplog.records] == ["daily task failed"]


async def test_an_alert_that_fails_does_not_stop_the_next_task(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], caplog: pytest.LogCaptureFixture
) -> None:
    """BR-O06: if queuing the alert raises, it is logged and the following task still runs."""
    bad, good = f"{KEY_PREFIX}alert-bad", f"{KEY_PREFIX}alert-next"
    calls: list[str] = []

    async def broken_hook(task_key: str) -> None:
        raise ConnectionError("pool timeout")

    tasks = [
        DailyTask(key=bad, at=ALL_DUE, run=_fails),
        DailyTask(key=good, at=ALL_DUE, run=_recorder(calls, good)),
    ]
    with caplog.at_level(logging.ERROR, logger="invoicebot.ops.daily"):
        await run_due(db_pool, TIMEZONE, tasks, broken_hook)

    assert calls == [good]
    assert "daily task alert failed" in [r.getMessage() for r in caplog.records]
