"""Integration tests for the Perunio credit bookkeeping (R-S7)."""

import json
from collections.abc import AsyncIterator
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import psycopg
import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from invoicebot.config.loader import load_config
from invoicebot.secrets import SecretStore
from invoicebot.store import kv
from invoicebot.sunat.credits import CREDITS_KEY, RecordingPort, credits_left
from invoicebot.sunat.factory import build_port
from invoicebot.sunat.fake import FakeSunat
from invoicebot.sunat.perunio_state import PerunioEvent, PerunioNotices, low_notice, skip, skipped, unskip
from invoicebot.sunat.port import DocKey, Fetched, SunatBlocked, SunatDownloadsOff, SunatNotFound

pytestmark = pytest.mark.asyncio(loop_scope="session")

FIXTURE = Path(__file__).parent.parent / "fixtures" / "sunat_fake.yaml"
KEY = DocKey("20000000001", "01", "E001", 40, "recibido")
PDF = frozenset({"pdf"})
EXAMPLE_CONFIG = Path(__file__).parents[2] / "config" / "example.yaml"


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def empty_kv(db_pool: AsyncConnectionPool[AsyncConnection[Any]]) -> AsyncIterator[None]:
    """Start each test from an empty ``kv`` table."""
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM kv")
    yield


async def _stored(db_pool: AsyncConnectionPool[AsyncConnection[Any]]) -> tuple[int, datetime] | None:
    """Read the recorded credits back on a fresh connection."""
    async with db_pool.connection() as conn:
        return await credits_left(conn)


async def _db_now(db_pool: AsyncConnectionPool[AsyncConnection[Any]]) -> datetime:
    """Return the database clock's time."""
    async with db_pool.connection() as conn:
        cursor = await conn.execute("SELECT now()")
        row = await cursor.fetchone()
    assert row is not None
    stamp: datetime = row[0]
    return stamp


async def test_one_fetch_records_credits(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-S7: one download stores the credits left, with the time."""
    port = RecordingPort(FakeSunat.from_yaml(FIXTURE), db_pool)

    before = await _db_now(db_pool)

    await port.fetch_document(KEY, PDF)
    await port.settle()

    stored = await _stored(db_pool)
    assert stored is not None
    assert stored[0] == 99
    assert before <= stored[1] <= before + timedelta(minutes=1)


async def test_two_fetches_record_latest_credits(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-S7: after a second download the stored credits are the newer count."""
    port = RecordingPort(FakeSunat.from_yaml(FIXTURE), db_pool)

    await port.fetch_document(KEY, PDF)
    await port.settle()
    await port.fetch_document(KEY, PDF)
    await port.settle()

    stored = await _stored(db_pool)
    assert stored is not None
    assert stored[0] == 98


async def test_unmetered_fetch_records_nothing(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-S7: a download that reports no credits stores nothing."""
    fake = FakeSunat({}, {"20000000001-01-E001-40": {"pdf": b"x"}}, None)
    port = RecordingPort(fake, db_pool)

    await port.fetch_document(KEY, PDF)
    await port.settle()

    assert await _stored(db_pool) is None


async def test_failed_fetch_raises_and_records_nothing(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-S7: an error from the inner port passes through and stores nothing."""
    port = RecordingPort(FakeSunat.from_yaml(FIXTURE), db_pool)
    unknown = DocKey("20000000001", "01", "E001", 41, "recibido")

    with pytest.raises(SunatNotFound):
        await port.fetch_document(unknown, PDF)

    assert await _stored(db_pool) is None


async def test_lookup_ruc_passes_through_and_records_nothing(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-S7: a RUC lookup returns the taxpayer and stores no credits."""
    port = RecordingPort(FakeSunat.from_yaml(FIXTURE), db_pool)

    taxpayer = await port.lookup_ruc("20000000001")

    assert taxpayer.razon_social == "EJEMPLO SAC"
    assert await _stored(db_pool) is None


async def test_failed_credit_write_keeps_the_download(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-S7: a credit write that fails still returns the download, so a retry never pays twice."""

    async def broken(conn: AsyncConnection[Any], remaining: int) -> None:
        raise psycopg.OperationalError("down")

    monkeypatch.setattr("invoicebot.sunat.credits.record_credits", broken)
    port = RecordingPort(FakeSunat.from_yaml(FIXTURE), db_pool)

    fetched = await port.fetch_document(KEY, PDF)
    await port.settle()

    assert fetched.credits_left == 99
    assert await _stored(db_pool) is None


async def test_a_success_after_a_block_clears_the_skip_flag(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-S13: a download that succeeds lifts the flag, also when it carries no credits."""
    port = RecordingPort(FakeSunat.from_yaml(FIXTURE), db_pool)
    async with db_pool.connection() as conn:
        await skip(conn, "quota")
    async with db_pool.connection() as conn:
        assert await skipped(conn) == "quota"

    # The flag blocks the call itself; the admin's test call lifts it first, then a success keeps it lifted.
    async with db_pool.connection() as conn:
        await unskip(conn)
    await port.fetch_document(KEY, PDF)
    await port.settle()

    async with db_pool.connection() as conn:
        assert await skipped(conn) is None


async def test_a_quota_block_sets_the_flag_notifies_once_and_refuses_the_next_call(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-S13, E-D020: the first quota block sets the flag and notifies; the next call stops at the port."""
    fake = FakeSunat.from_yaml(FIXTURE)
    fake.fail("20000000001-01-E001-40", SunatBlocked("quota"))
    events: list[PerunioEvent] = []

    async def notify(conn: AsyncConnection[Any], event: PerunioEvent) -> None:
        events.append(event)

    port = RecordingPort(fake, db_pool, PerunioNotices(notify))

    with pytest.raises(SunatBlocked):
        await port.fetch_document(KEY, PDF)
    await port.settle()
    calls_after_first = len(fake.calls)
    with pytest.raises(SunatBlocked) as second:
        await port.fetch_document(KEY, PDF)
    await port.settle()

    async with db_pool.connection() as conn:
        kind = await skipped(conn)
    assert (kind, second.value.kind) == ("quota", "quota")
    assert len(fake.calls) == calls_after_first
    assert events == [PerunioEvent("quota")]


async def test_downloads_switched_off_are_said_even_with_a_skip_flag_left_over(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-S13, E-D660: an old block must not hide that downloads are now off."""
    port = build_port(load_config(EXAMPLE_CONFIG), SecretStore({}), db_pool, lookups=False)
    async with db_pool.connection() as conn:
        await skip(conn, "quota")

    with pytest.raises(SunatDownloadsOff):
        await port.fetch_document(KEY, PDF)


T0 = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)


class _Scripted:
    """An inner port that answers each fetch with the next (credits, minutes after T0) reading."""

    def __init__(self, readings: list[tuple[int, int]]) -> None:
        self._readings = iter(readings)

    async def fetch_document(self, key: DocKey, kinds: frozenset[str]) -> Fetched:
        left, minute = next(self._readings)
        return Fetched(key, (), "perunio", T0 + timedelta(minutes=minute), left)

    async def lookup_ruc(self, ruc: str, conn: object | None = None) -> Any:
        raise AssertionError("not used")

    async def exchange_rate(self, day: date) -> Decimal:
        raise AssertionError("not used")


async def _record_all(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
    readings: list[tuple[int, int]],
    notices: PerunioNotices | None,
) -> list[int]:
    """Record each reading in turn; return the stored count after each."""
    port = RecordingPort(_Scripted(readings), db_pool, notices)
    counts: list[int] = []
    for _ in readings:
        await port.fetch_document(KEY, PDF)
        await port.settle()
        stored = await _stored(db_pool)
        assert stored is not None
        counts.append(stored[0])
    return counts


async def test_low_credit_notice_once_per_dip_and_again_after_recharge(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-S13, BR-F24: one notice at the threshold, none while it stays low, a new one after a recharge."""
    sent: list[PerunioEvent] = []

    async def notify(conn: object, event: PerunioEvent) -> None:
        sent.append(event)

    notices = PerunioNotices(notify, low_credits=20)
    readings = [(30, 1), (21, 2), (20, 3), (19, 4), (18, 5), (21, 3), (150, 6), (20, 7)]

    counts = await _record_all(db_pool, readings, notices)

    assert counts == [30, 21, 20, 19, 18, 18, 150, 20]
    assert sent == [PerunioEvent("low_credits", 20, 20), PerunioEvent("low_credits", 20, 20)]


async def test_out_of_order_reading_keeps_the_marker(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-S13: an older reading above the threshold is not stored and does not clear the marker."""
    sent: list[PerunioEvent] = []

    async def notify(conn: object, event: PerunioEvent) -> None:
        sent.append(event)

    await _record_all(db_pool, [(20, 3), (21, 2)], PerunioNotices(notify, low_credits=20))

    async with db_pool.connection() as conn:
        assert await low_notice(conn) == 20
    assert len(sent) == 1


async def test_stored_e2a_value_without_fetched_at_is_replaced(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-S7: a stored count with no fetched_at counts as older."""
    async with db_pool.connection() as conn:
        await kv.put(conn, CREDITS_KEY, json.dumps({"credits": 7, "at": T0.isoformat()}), ttl=None)

    assert await _record_all(db_pool, [(50, 1)], None) == [50]


async def test_without_notices_nothing_is_sent_and_the_count_is_kept(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-S13: no notices configured; the low reading is still stored and no marker is set."""
    assert await _record_all(db_pool, [(5, 1)], None) == [5]

    async with db_pool.connection() as conn:
        assert await low_notice(conn) is None
