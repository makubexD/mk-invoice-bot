"""R-S7, R-S5: recording credits never delays or drops a paid download."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any, cast

import psycopg_pool
import pytest

from invoicebot.config.models import MediaMaxBytes
from invoicebot.fetchers.base import FetchInvoice, FetchReason
from invoicebot.fetchers.perunio import PAID_DIRECTORY, PerunioFetcher
from invoicebot.store.db import Pool
from invoicebot.sunat import credits as credits_module
from invoicebot.sunat.credits import RecordingPort
from invoicebot.sunat.fake import FakeSunat
from invoicebot.sunat.port import DocKey

FIXTURE = Path(__file__).parent.parent / "fixtures" / "sunat_fake.yaml"
KEY = DocKey("20000000001", "01", "E001", 40, "recibido")
PDF = frozenset({"pdf"})
MAX_BYTES = MediaMaxBytes(image=1024, pdf=1024 * 1024, xml=4096, zip=1024)


class _ExhaustedPool:
    """A pool with no free connection: ``connection`` times out at once and records its ``timeout``."""

    def __init__(self) -> None:
        self.timeouts: list[float | None] = []

    def connection(self, timeout: float | None = None) -> Any:
        self.timeouts.append(timeout)
        raise psycopg_pool.PoolTimeout("pool exhausted")


def _port(pool: _ExhaustedPool) -> RecordingPort:
    return RecordingPort(FakeSunat.from_yaml(FIXTURE), cast("Pool", pool))


async def test_exhausted_pool_still_returns_the_files() -> None:
    """R-S5: with no free connection, fetch_document returns the paid files before any record finishes."""
    pool = _ExhaustedPool()
    port = _port(pool)

    fetched = await port.fetch_document(KEY, PDF)

    assert [file.kind for file in fetched.files] == ["pdf"]
    await port.settle()


async def test_record_timeout_is_short_and_does_not_raise() -> None:
    """R-S7: a record that times out only logs its type, and the wait for the pool is capped."""
    pool = _ExhaustedPool()
    port = _port(pool)

    await port.fetch_document(KEY, PDF)
    await port.settle()

    assert pool.timeouts == [5]


async def test_fetcher_keeps_the_files_even_when_the_record_cannot_run(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """R-S5: the fetcher keeps the paid files and the record's timeout is logged with its type only."""
    pool = _ExhaustedPool()
    port = _port(pool)
    out_dir = tmp_path / "7" / "1-ab"
    out_dir.mkdir(parents=True)
    invoice = FetchInvoice("20000000001", "01", "E001", "40", date(2026, 11, 5), Decimal("118.00"))

    result = await PerunioFetcher(port, frozenset({"pdf"}), MAX_BYTES).fetch(invoice, out_dir)
    await port.settle()

    assert result.reason is FetchReason.OK
    assert (tmp_path / "7" / PAID_DIRECTORY / "20000000001-01-E001-40" / "pdf").is_file()
    assert "PoolTimeout" in caplog.text
    assert "20000000001" not in caplog.text


async def test_record_waiting_for_the_pool_does_not_delay_the_files() -> None:
    """R-S5: fetch_document returns while the record still waits for a connection."""
    release = asyncio.Event()

    class _Waiting:
        def connection(self, timeout: float | None = None) -> Any:
            return _WaitingContext()

    class _WaitingContext:
        async def __aenter__(self) -> Any:
            await release.wait()
            raise psycopg_pool.PoolTimeout("pool exhausted")

        async def __aexit__(self, *exc: object) -> None:
            return None

    port = RecordingPort(FakeSunat.from_yaml(FIXTURE), cast("Pool", _Waiting()))

    fetched = await asyncio.wait_for(port.fetch_document(KEY, PDF), timeout=1)

    assert [file.kind for file in fetched.files] == ["pdf"]
    release.set()
    await port.settle()


async def test_settle_without_a_record_returns() -> None:
    """R-S7: settle with nothing pending is a no-op."""
    await asyncio.wait_for(_port(_ExhaustedPool()).settle(), timeout=1)


class _Conn:
    """A connection whose transaction does nothing: the record itself is patched out."""

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[None]:
        yield None


@asynccontextmanager
async def _lend() -> AsyncIterator[_Conn]:
    yield _Conn()


class _OpenPool:
    """A pool that always lends a ``_Conn``."""

    def connection(self, timeout: float | None = None) -> Any:
        return _lend()


async def test_records_started_together_are_written_in_start_order(monkeypatch: pytest.MonkeyPatch) -> None:
    """R-S7: a slow first record cannot land after the second, so the stored count is the later reading."""
    written: list[int] = []
    started: list[int] = []

    async def slow_first(conn: object, remaining: int) -> None:
        started.append(remaining)
        if len(started) == 1:
            await asyncio.sleep(0.05)
        written.append(remaining)

    monkeypatch.setattr(credits_module, "record_credits", slow_first)
    port = RecordingPort(FakeSunat.from_yaml(FIXTURE), cast("Pool", _OpenPool()))

    first = await port.fetch_document(KEY, PDF)
    second = await port.fetch_document(KEY, PDF)
    await port.settle()

    assert first.credits_left is not None
    assert second.credits_left is not None
    assert first.credits_left > second.credits_left
    assert written == [first.credits_left, second.credits_left]


async def test_record_failing_with_any_exception_is_logged_by_type_and_never_raised(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """R-S5: a non-psycopg error in a record does not escape settle, and its message is not logged."""

    async def broken(conn: object, remaining: int) -> None:
        raise RuntimeError("boom 20000000001")

    monkeypatch.setattr(credits_module, "record_credits", broken)
    port = RecordingPort(FakeSunat.from_yaml(FIXTURE), cast("Pool", _OpenPool()))

    await port.fetch_document(KEY, PDF)
    await port.settle()

    assert "RuntimeError" in caplog.text
    assert "20000000001" not in caplog.text
