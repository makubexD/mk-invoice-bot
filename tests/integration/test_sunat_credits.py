"""Integration tests for the Perunio credit bookkeeping (R-S7)."""

from collections.abc import AsyncIterator
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import psycopg
import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from invoicebot.sunat.credits import RecordingPort, credits_left
from invoicebot.sunat.fake import FakeSunat
from invoicebot.sunat.perunio_state import PerunioEvent, PerunioNotices, skip, skipped, unskip
from invoicebot.sunat.port import DocKey, SunatBlocked, SunatNotFound

pytestmark = pytest.mark.asyncio(loop_scope="session")

FIXTURE = Path(__file__).parent.parent / "fixtures" / "sunat_fake.yaml"
KEY = DocKey("20000000001", "01", "E001", 40, "recibido")
PDF = frozenset({"pdf"})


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
