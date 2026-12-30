"""Integration tests for the self-alerts on the outbox backlog and the disk (BR-O01, BR-O02)."""

import logging
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from invoicebot import app as app_module
from invoicebot.config.loader import load_config
from invoicebot.config.models import Config, Profile
from invoicebot.ops.backup import BACKUP_OK_KEY, BackupError, BackupSizes
from invoicebot.ops.selfcheck import DAILY_STALE_AFTER, Watch, check
from invoicebot.queue import outbox
from invoicebot.queue.held import AREA_LOST, OVERFLOWED
from invoicebot.queue.outbox import OutboxRow, OutboxSender, OutsideWindow
from invoicebot.store import kv, ops_state
from invoicebot.store.padron import RUC_LOADED_KEY

pytestmark = pytest.mark.asyncio(loop_scope="session")

EXAMPLE = Path(__file__).resolve().parents[2] / "config" / "example.yaml"
DATA_DIR = Path("/data")
RULE_OUTBOX_BACKLOG = "BR-O01"
RULE_DISK = "BR-O02"
RULE_JOBS_OVERDUE = "BR-O07"
RULE_DAILY_STALE = "BR-O09"
RULE_PADRON_STALE = "BR-O10"


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def clean_outbox_and_selfcheck_claims(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> AsyncIterator[None]:
    """Start each test with no outbox rows and no BR-O01 or BR-O02 rate-limit claim."""
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM outbox")
        await conn.execute("DELETE FROM jobs")
        await conn.execute("DELETE FROM invoices WHERE profile_id = 'yo' AND state = 'FETCHING'")
        await conn.execute(
            "DELETE FROM ops_state WHERE key IN (%s, %s, %s) "
            "OR key LIKE 'BR-O09:%%' OR key LIKE 'test.daily.%%' OR key LIKE 'BR-O04%%' OR key = 'backup_ok'",
            (RULE_OUTBOX_BACKLOG, RULE_DISK, RULE_JOBS_OVERDUE),
        )
        await conn.execute("DELETE FROM ops_state WHERE key = %s", (RULE_PADRON_STALE,))
        await conn.execute("DELETE FROM kv WHERE key = 'padron.ruc_loaded_at'")
    yield


def _config_with_two_admins() -> Config:
    """Return the example config with a second admin profile on WhatsApp."""
    cfg = load_config(EXAMPLE)
    owner = cfg.profiles["yo"]
    profiles: dict[str, Profile] = {
        "yo": owner,
        "segundo": owner.model_copy(update={"name": "Segundo", "whatsapp": "51977777777"}),
    }
    return cfg.model_copy(update={"profiles": profiles})


async def _queue_pending(
    pool: AsyncConnectionPool[AsyncConnection[Any]],
    rows: int,
    age: timedelta | None = None,
) -> None:
    """Insert ``rows`` pending outbox rows, all ``age`` old when one is given."""
    async with pool.connection() as conn, conn.transaction():
        for _ in range(rows):
            await outbox.add(conn, "whatsapp", "yo", {"text": "pendiente"})
        if age is not None:
            await conn.execute("UPDATE outbox SET created_at = now() - %s", (age,))


async def _alert_texts(pool: AsyncConnectionPool[AsyncConnection[Any]], rule_id: str) -> list[str]:
    """Return the texts of the outbox rows carrying ``rule_id``, in insertion order."""
    async with pool.connection() as conn:
        cur = await conn.execute(
            "SELECT payload_json->>'text' FROM outbox WHERE payload_json->>'rule_id' = %s ORDER BY id",
            (rule_id,),
        )
        return [str(row[0]) for row in await cur.fetchall()]


async def test_outbox_backlog_over_max_rows_alerts_once_per_admin(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-O01: 21 pending rows alert each admin once, and a second check adds none."""
    cfg = _config_with_two_admins()
    await _queue_pending(db_pool, rows=21)

    await check(db_pool, cfg.profiles, cfg.ops.self_alerts, DATA_DIR, lambda _: 0.0)
    await check(db_pool, cfg.profiles, cfg.ops.self_alerts, DATA_DIR, lambda _: 0.0)

    texts = await _alert_texts(db_pool, RULE_OUTBOX_BACKLOG)
    assert len(texts) == 2
    assert all("Hay 21 mensajes sin enviar" in text for text in texts)


async def test_outbox_row_older_than_max_age_alerts(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-O01: one pending row 16 minutes old alerts with its age in minutes."""
    cfg = load_config(EXAMPLE)
    await _queue_pending(db_pool, rows=1, age=timedelta(minutes=16))

    await check(db_pool, cfg.profiles, cfg.ops.self_alerts, DATA_DIR, lambda _: 0.0)

    texts = await _alert_texts(db_pool, RULE_OUTBOX_BACKLOG)
    assert len(texts) == 1
    assert "16 min" in texts[0]


async def test_one_fresh_outbox_row_does_not_alert(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-O01: one fresh pending row is below both thresholds and alerts nobody."""
    cfg = load_config(EXAMPLE)
    await _queue_pending(db_pool, rows=1)

    await check(db_pool, cfg.profiles, cfg.ops.self_alerts, DATA_DIR, lambda _: 0.0)

    assert await _alert_texts(db_pool, RULE_OUTBOX_BACKLOG) == []


async def test_held_rows_do_not_count_as_a_backlog(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """E-D220, BR-O01: notices waiting for their person to write are not a stuck outbox."""
    cfg = load_config(EXAMPLE)
    await _queue_pending(db_pool, rows=21, age=timedelta(days=3))

    async def closed(_row: OutboxRow) -> str | None:
        raise OutsideWindow

    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT DISTINCT channel FROM outbox")
        channels = [row[0] for row in await cur.fetchall()]
    await OutboxSender(db_pool, dict.fromkeys(channels, closed)).send_pending()

    await check(db_pool, cfg.profiles, cfg.ops.self_alerts, DATA_DIR, lambda _: 0.0)

    assert await _alert_texts(db_pool, RULE_OUTBOX_BACKLOG) == []


async def _schedule_old_row(
    pool: AsyncConnectionPool[AsyncConnection[Any]],
    run_after: str,
    attempts: int,
    last_error: str | None = None,
) -> None:
    """Insert one pending row created 6 hours ago, due ``run_after`` from now, tried ``attempts`` times."""
    await _queue_pending(pool, rows=1, age=timedelta(hours=6))
    async with pool.connection() as conn:
        await conn.execute(
            "UPDATE outbox SET run_after = now() + %s::interval, attempts = %s, last_error = %s",
            (run_after, attempts, last_error),
        )


async def test_a_row_scheduled_for_later_and_never_tried_does_not_alert(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-O01: a pending row with no attempt and a future run_after is held on purpose, not stuck."""
    cfg = load_config(EXAMPLE)
    await _schedule_old_row(db_pool, "6 hours", attempts=0)

    await check(db_pool, cfg.profiles, cfg.ops.self_alerts, DATA_DIR, lambda _: 0.0)

    assert await _alert_texts(db_pool, RULE_OUTBOX_BACKLOG) == []


async def test_a_row_tried_and_put_back_still_alerts(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-O01: a row whose send failed and that waits its backoff counts."""
    cfg = load_config(EXAMPLE)
    await _schedule_old_row(db_pool, "1 hour", attempts=2, last_error="TransportError")

    await check(db_pool, cfg.profiles, cfg.ops.self_alerts, DATA_DIR, lambda _: 0.0)

    texts = await _alert_texts(db_pool, RULE_OUTBOX_BACKLOG)
    assert len(texts) == 1
    assert "6 h" in texts[0]


async def test_a_row_the_channel_postponed_still_alerts(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-O01: a send the channel postponed keeps attempts at 0 and counts: a GitHub outage is seen."""
    cfg = load_config(EXAMPLE)
    await _schedule_old_row(db_pool, "15 minutes", attempts=0, last_error="SendLater")

    await check(db_pool, cfg.profiles, cfg.ops.self_alerts, DATA_DIR, lambda _: 0.0)

    texts = await _alert_texts(db_pool, RULE_OUTBOX_BACKLOG)
    assert len(texts) == 1
    assert "6 h" in texts[0]


async def test_a_row_past_its_run_after_still_alerts(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-O01: a never-tried row whose run_after has passed is due and unsent, so it counts."""
    cfg = load_config(EXAMPLE)
    await _schedule_old_row(db_pool, "-1 hour", attempts=0)

    await check(db_pool, cfg.profiles, cfg.ops.self_alerts, DATA_DIR, lambda _: 0.0)

    assert len(await _alert_texts(db_pool, RULE_OUTBOX_BACKLOG)) == 1


async def test_disk_above_threshold_alerts(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-O02: an 81% disk alerts once per admin with the rounded percentage."""
    cfg = _config_with_two_admins()

    await check(db_pool, cfg.profiles, cfg.ops.self_alerts, DATA_DIR, lambda _: 81.0)

    texts = await _alert_texts(db_pool, RULE_DISK)
    assert len(texts) == 2
    assert all("81%" in text for text in texts)


async def test_disk_below_threshold_does_not_alert(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-O02: a 79% disk is below the 80% threshold and alerts nobody."""
    cfg = load_config(EXAMPLE)

    await check(db_pool, cfg.profiles, cfg.ops.self_alerts, DATA_DIR, lambda _: 79.0)

    assert await _alert_texts(db_pool, RULE_DISK) == []


async def _queue_job(
    pool: AsyncConnectionPool[AsyncConnection[Any]],
    run_after: timedelta | None,
    *,
    leased: bool = False,
    attempts: int = 0,
) -> None:
    """Insert a job due ``run_after`` from now (None: parked for good), held by a worker when ``leased``."""
    async with pool.connection() as conn, conn.transaction():
        cur = await conn.execute(
            "INSERT INTO invoices (profile_id, origin_channel, state) VALUES ('yo', 'whatsapp', 'FETCHING') "
            "RETURNING id"
        )
        row = await cur.fetchone()
        assert row is not None
        await conn.execute(
            "INSERT INTO jobs (invoice_id, step, run_after, attempts, lease_until) VALUES "
            "(%s, 'fetch', COALESCE(now() + %s, 'infinity'), %s, "
            "CASE WHEN %s THEN now() + interval '5 minutes' END)",
            (row[0], run_after, attempts, leased),
        )


async def test_an_overdue_job_nobody_holds_alerts_once(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-O07: a job due 20 minutes ago while no worker holds any job alerts, and a second check adds none."""
    cfg = load_config(EXAMPLE)
    await _queue_job(db_pool, -timedelta(minutes=20))

    await check(db_pool, cfg.profiles, cfg.ops.self_alerts, DATA_DIR, lambda _: 0.0)
    await check(db_pool, cfg.profiles, cfg.ops.self_alerts, DATA_DIR, lambda _: 0.0)

    texts = await _alert_texts(db_pool, RULE_JOBS_OVERDUE)
    assert len(texts) == 1
    assert "1 trabajos atrasados" in texts[0]
    assert "20 min" in texts[0]


@pytest.mark.parametrize(
    ("run_after", "attempts", "busy_worker"),
    [
        (-timedelta(minutes=2), 0, False),
        (None, 0, False),
        (timedelta(minutes=10), 3, False),
        (timedelta(hours=1), 0, False),
        (-timedelta(minutes=20), 0, True),
    ],
    ids=["only_just_due", "parked", "retry_backoff", "captcha_not_due", "queue_behind_a_busy_worker"],
)
async def test_a_job_that_is_not_stuck_does_not_alert(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
    run_after: timedelta | None,
    attempts: int,
    busy_worker: bool,
) -> None:
    """BR-O07: recent, parked, backing off, not yet due, or queued behind a worker that is busy."""
    cfg = load_config(EXAMPLE)
    await _queue_job(db_pool, run_after, attempts=attempts)
    if busy_worker:
        await _queue_job(db_pool, -timedelta(minutes=1), leased=True)

    await check(db_pool, cfg.profiles, cfg.ops.self_alerts, DATA_DIR, lambda _: 0.0)

    assert await _alert_texts(db_pool, RULE_JOBS_OVERDUE) == []


async def _claimed(pool: AsyncConnectionPool[AsyncConnection[Any]], key: str, ago: timedelta) -> None:
    async with pool.connection() as conn:
        await conn.execute(
            "INSERT INTO ops_state (key, last_at) VALUES (%s, now() - %s) "
            "ON CONFLICT (key) DO UPDATE SET last_at = EXCLUDED.last_at",
            (key, ago),
        )


async def test_a_daily_task_not_run_for_over_26_hours_alerts_once(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], caplog: pytest.LogCaptureFixture
) -> None:
    """BR-O09: a stale daily key alerts with its name and the hours; a fresh one and a rerun add nothing."""
    cfg = load_config(EXAMPLE)
    await _claimed(db_pool, "test.daily.old", timedelta(hours=27))
    await _claimed(db_pool, "test.daily.fresh", timedelta(hours=2))
    watch = Watch(
        ("test.daily.old", "test.daily.fresh"), started=-DAILY_STALE_AFTER.total_seconds(), clock=lambda: 0.0
    )
    caplog.set_level(logging.INFO, logger="invoicebot.ops.selfcheck")

    await check(db_pool, cfg.profiles, cfg.ops.self_alerts, DATA_DIR, lambda _: 0.0, watch)
    await check(db_pool, cfg.profiles, cfg.ops.self_alerts, DATA_DIR, lambda _: 0.0, watch)

    (text,) = await _alert_texts(db_pool, RULE_DAILY_STALE)
    assert "«test.daily.old»" in text
    assert "26 h" in text
    (record,) = caplog.records
    assert (record.__dict__["rule_id"], record.__dict__["task"]) == (RULE_DAILY_STALE, "test.daily.old")


async def test_a_daily_task_that_never_ran_alerts_only_after_a_day_of_uptime(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-O09: no claim row is a fault only once the process has been up 26 hours."""
    cfg = load_config(EXAMPLE)
    now = [0.0]
    watch = Watch(("test.daily.never",), started=0.0, clock=lambda: now[0])

    await check(db_pool, cfg.profiles, cfg.ops.self_alerts, DATA_DIR, lambda _: 0.0, watch)
    assert await _alert_texts(db_pool, RULE_DAILY_STALE) == []

    now[0] = DAILY_STALE_AFTER.total_seconds() + 1
    await check(db_pool, cfg.profiles, cfg.ops.self_alerts, DATA_DIR, lambda _: 0.0, watch)

    (text,) = await _alert_texts(db_pool, RULE_DAILY_STALE)
    assert "«test.daily.never»" in text


async def _padron_loaded(pool: AsyncConnectionPool[AsyncConnection[Any]], ago: timedelta) -> None:
    async with pool.connection() as conn:
        await kv.put(conn, RUC_LOADED_KEY, (datetime.now(UTC) - ago).isoformat(), None)


async def test_a_padron_loaded_over_9_days_ago_alerts_once(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], caplog: pytest.LogCaptureFixture
) -> None:
    """BR-O10: ten days old alerts with the days; a repeat check adds none."""
    cfg = load_config(EXAMPLE)
    await _padron_loaded(db_pool, timedelta(days=10))
    caplog.set_level(logging.INFO, logger="invoicebot.ops.selfcheck")

    await check(db_pool, cfg.profiles, cfg.ops.self_alerts, DATA_DIR, lambda _: 0.0)
    await check(db_pool, cfg.profiles, cfg.ops.self_alerts, DATA_DIR, lambda _: 0.0)

    (text,) = await _alert_texts(db_pool, RULE_PADRON_STALE)
    assert "10 días" in text
    (record,) = caplog.records
    assert (record.__dict__["rule_id"], record.__dict__["age_days"]) == (RULE_PADRON_STALE, 10)


async def test_a_recent_or_never_loaded_padron_does_not_alert(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-O10: the padrón is optional, so no load at all is quiet, and so is one from two days ago."""
    cfg = load_config(EXAMPLE)
    await check(db_pool, cfg.profiles, cfg.ops.self_alerts, DATA_DIR, lambda _: 0.0)
    await _padron_loaded(db_pool, timedelta(days=2))
    await check(db_pool, cfg.profiles, cfg.ops.self_alerts, DATA_DIR, lambda _: 0.0)

    assert await _alert_texts(db_pool, RULE_PADRON_STALE) == []


async def test_each_queued_self_alert_is_logged_once_with_its_count(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], caplog: pytest.LogCaptureFixture
) -> None:
    cfg = _config_with_two_admins()
    rows = cfg.ops.self_alerts.outbox_backlog.max_rows + 1
    await _queue_pending(db_pool, rows)
    caplog.set_level(logging.INFO, logger="invoicebot.ops.selfcheck")

    for _ in range(2):  # the second run is rate limited: nothing queued, nothing logged
        await check(db_pool, cfg.profiles, cfg.ops.self_alerts, DATA_DIR, lambda _: 99.0)

    logged = {record.__dict__["rule_id"]: record.__dict__ for record in caplog.records}
    assert len(caplog.records) == 2
    assert logged[RULE_OUTBOX_BACKLOG]["count"] == rows
    assert logged[RULE_DISK]["disk_pct"] == 99
    assert "51977777777" not in str([record.__dict__ for record in caplog.records])


async def test_a_queued_overdue_jobs_alert_is_logged_with_its_count(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], caplog: pytest.LogCaptureFixture
) -> None:
    for _ in range(3):
        await _queue_job(db_pool, -timedelta(minutes=20))
    cfg = _config_with_two_admins()
    caplog.set_level(logging.INFO, logger="invoicebot.ops.selfcheck")

    await check(db_pool, cfg.profiles, cfg.ops.self_alerts, DATA_DIR, lambda _: 0.0)

    logged = [(record.__dict__["rule_id"], record.__dict__["count"]) for record in caplog.records]
    assert logged == [(RULE_JOBS_OVERDUE, 3)]


@pytest.mark.parametrize(
    ("hours", "started", "expected"),
    [
        (31, 29, ["🗄️ Falló la copia de seguridad de anoche (no llegó a terminar)."]),
        (31, 32, []),  # the host was off: no run since the last upload
        (31, 1, []),  # the run is still going
        (1, None, []),
        (None, 29, []),
    ],
)
async def test_a_backup_that_stopped_uploading_is_told(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
    monkeypatch: pytest.MonkeyPatch,
    hours: int | None,
    started: int | None,
    expected: list[str],
) -> None:
    """BR-O04, D238: a killed backup alerts after 30 h; downtime, a running run or a new install is quiet."""
    async with db_pool.connection() as conn:
        for key, age in ((BACKUP_OK_KEY, hours), ("backup", started)):
            await conn.execute("DELETE FROM ops_state WHERE key = %s", (key,))
            if age is not None:
                await ops_state.stamp(conn, key)
                await conn.execute(
                    "UPDATE ops_state SET last_at = now() - %s WHERE key = %s", (timedelta(hours=age), key)
                )
    # Only the backup alert is under test: BR-O09 for the unclaimed key is a separate rule.
    monkeypatch.setattr("invoicebot.ops.selfcheck._daily_stopped", AsyncMock(return_value=[]))
    cfg = load_config(EXAMPLE)

    await check(db_pool, cfg.profiles, cfg.ops.self_alerts, DATA_DIR, lambda _: 1.0, Watch(("backup",)))

    assert await _alert_texts(db_pool, "BR-O04") == expected


@pytest.mark.parametrize("reason", [None, "upload"])
async def test_only_an_uploaded_backup_is_stamped(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
    monkeypatch: pytest.MonkeyPatch,
    reason: str | None,
) -> None:
    """BR-O04, D238: the stamp the self-check reads is written by a backup that uploaded."""
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM ops_state WHERE key = %s", (BACKUP_OK_KEY,))
    failure = None if reason is None else BackupError("upload")
    run = AsyncMock(return_value=BackupSizes(1, 1), side_effect=failure)
    monkeypatch.setattr(app_module, "run_backup", run)
    monkeypatch.setattr(app_module, "_backup_job", lambda *_: None)

    await app_module._run_backup(None, load_config(EXAMPLE), db_pool, None)  # type: ignore[arg-type]  # both are unused: stubbed

    async with db_pool.connection() as conn:
        assert (await ops_state.last(conn, BACKUP_OK_KEY) is None) == (reason is not None)


@pytest.mark.parametrize("told", ["BR-O04", "BR-O06:backup"])
async def test_a_failure_told_lately_keeps_the_stopped_backup_alert_quiet(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], monkeypatch: pytest.MonkeyPatch, told: str
) -> None:
    """BR-O04, D238: the failure alert says why, so the stale one neither repeats nor holds it back."""
    async with db_pool.connection() as conn:
        for key, age in ((BACKUP_OK_KEY, 31), ("backup", 29), (told, 0)):
            await ops_state.stamp(conn, key)
            await conn.execute(
                "UPDATE ops_state SET last_at = now() - %s WHERE key = %s", (timedelta(hours=age), key)
            )
    monkeypatch.setattr("invoicebot.ops.selfcheck._daily_stopped", AsyncMock(return_value=[]))
    cfg = load_config(EXAMPLE)

    await check(db_pool, cfg.profiles, cfg.ops.self_alerts, DATA_DIR, lambda _: 1.0, Watch(("backup",)))

    assert await _alert_texts(db_pool, "BR-O04") == []


@pytest.mark.parametrize(
    ("last_error", "attempts", "given_up_ago", "alerts"),
    [
        ("PermanentSendError", 1, timedelta(), 1),
        (AREA_LOST, 1, timedelta(), 0),
        (OVERFLOWED, 0, timedelta(), 0),
        ("PermanentSendError", 1, timedelta(days=2), 0),
    ],
    ids=["given-up", "area-lost", "never-tried", "long-ago"],
)
async def test_a_message_given_up_after_failed_sends_alerts(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
    last_error: str,
    attempts: int,
    given_up_ago: timedelta,
    alerts: int,
) -> None:
    """BR-O01: one dead row raises the alert; a row never meant to go does not."""
    cfg = load_config(EXAMPLE)
    await _queue_pending(db_pool, rows=1)
    async with db_pool.connection() as conn:
        await conn.execute(
            "UPDATE outbox SET state = 'dead', last_error = %s, attempts = %s, run_after = now() - %s",
            (last_error, attempts, given_up_ago),
        )

    await check(db_pool, cfg.profiles, cfg.ops.self_alerts, DATA_DIR, lambda _: 0.0)

    texts = await _alert_texts(db_pool, RULE_OUTBOX_BACKLOG)
    assert len(texts) == alerts
    assert all("Hay 1 mensajes sin enviar" in text for text in texts)


async def test_a_row_the_sender_gives_up_is_told_once(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-O01: an old row that fails for good now is new; after the alert it is not told again."""
    cfg = load_config(EXAMPLE)
    await _queue_pending(db_pool, rows=1, age=timedelta(days=3))
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE outbox SET run_after = now() - interval '3 days'")

    async def refused(_row: OutboxRow) -> str | None:
        raise outbox.PermanentSendError

    await OutboxSender(db_pool, {"whatsapp": refused}).send_pending()
    every = timedelta(hours=cfg.ops.self_alerts.realert_hours)

    await check(db_pool, cfg.profiles, cfg.ops.self_alerts, DATA_DIR, lambda _: 0.0)
    assert len(await _alert_texts(db_pool, RULE_OUTBOX_BACKLOG)) == 1
    async with db_pool.connection() as conn:  # the window has passed, and the alert itself was sent
        await conn.execute("UPDATE outbox SET state = 'sent' WHERE state = 'pending'")
        await conn.execute("UPDATE ops_state SET last_at = now() - %s", (every,))
        await conn.execute("UPDATE outbox SET run_after = now() - %s WHERE state = 'dead'", (every * 2,))
    await check(db_pool, cfg.profiles, cfg.ops.self_alerts, DATA_DIR, lambda _: 0.0)

    assert len(await _alert_texts(db_pool, RULE_OUTBOX_BACKLOG)) == 1
