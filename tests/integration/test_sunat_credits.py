"""Integration tests for the Perunio credit bookkeeping (R-S7)."""

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from invoicebot.sunat.credits import RecordingPort, credits_left
from invoicebot.sunat.fake import FakeSunat
from invoicebot.sunat.port import DocKey, SunatNotFound

pytestmark = pytest.mark.asyncio(loop_scope="session")

FIXTURE = Path(__file__).parent.parent / "fixtures" / "sunat_fake.yaml"
NOW = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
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


async def test_one_fetch_records_credits(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-S7: one download stores the credits left, with the time."""
    port = RecordingPort(FakeSunat.from_yaml(FIXTURE), db_pool, lambda: NOW)

    await port.fetch_document(KEY, PDF)

    assert await _stored(db_pool) == (99, NOW)


async def test_two_fetches_record_latest_credits(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-S7: after a second download the stored credits are the newer count."""
    port = RecordingPort(FakeSunat.from_yaml(FIXTURE), db_pool, lambda: NOW)

    await port.fetch_document(KEY, PDF)
    await port.fetch_document(KEY, PDF)

    assert await _stored(db_pool) == (98, NOW)


async def test_unmetered_fetch_records_nothing(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-S7: a download that reports no credits stores nothing."""
    fake = FakeSunat({}, {"20000000001-01-E001-40": {"pdf": b"x"}}, None)
    port = RecordingPort(fake, db_pool, lambda: NOW)

    await port.fetch_document(KEY, PDF)

    assert await _stored(db_pool) is None


async def test_failed_fetch_raises_and_records_nothing(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-S7: an error from the inner port passes through and stores nothing."""
    port = RecordingPort(FakeSunat.from_yaml(FIXTURE), db_pool, lambda: NOW)
    unknown = DocKey("20000000001", "01", "E001", 41, "recibido")

    with pytest.raises(SunatNotFound):
        await port.fetch_document(unknown, PDF)

    assert await _stored(db_pool) is None


async def test_lookup_ruc_passes_through_and_records_nothing(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-S7: a RUC lookup returns the taxpayer and stores no credits."""
    port = RecordingPort(FakeSunat.from_yaml(FIXTURE), db_pool, lambda: NOW)

    taxpayer = await port.lookup_ruc("20000000001")

    assert taxpayer.razon_social == "EJEMPLO SAC"
    assert await _stored(db_pool) is None
