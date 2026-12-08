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
from invoicebot.sunat.fake import FAKE_RATE, FakeSunat
from invoicebot.sunat.perunio_state import PerunioEvent, PerunioNotices
from invoicebot.sunat.port import BlockKind, DocFile, DocKey, SunatBlocked, SunatUnavailable

FIXTURE = Path(__file__).parent.parent / "fixtures" / "sunat_fake.yaml"
KEY = DocKey("20000000001", "01", "E001", 40, "recibido")
PDF = frozenset({"pdf"})
MAX_BYTES = MediaMaxBytes(image=1024, pdf=1024 * 1024, xml=4096, zip=1024)


_REAL_READ_SKIP = RecordingPort._read_skip


@pytest.fixture(autouse=True)
def no_skip_flag(monkeypatch: pytest.MonkeyPatch) -> None:
    """Read no skip flag, so the pool doubles below only serve the background records."""

    async def none(self: RecordingPort) -> None:
        return None

    monkeypatch.setattr(RecordingPort, "_read_skip", none)


@pytest.fixture
def real_skip_read(no_skip_flag: None, monkeypatch: pytest.MonkeyPatch) -> None:
    """Put the real flag read back, for the tests of that read."""
    monkeypatch.setattr(RecordingPort, "_read_skip", _REAL_READ_SKIP)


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

    async def slow_first(conn: object, remaining: int, fetched_at: object) -> bool:
        started.append(remaining)
        if len(started) == 1:
            await asyncio.sleep(0.05)
        written.append(remaining)
        return True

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

    async def broken(conn: object, remaining: int, fetched_at: object) -> bool:
        raise RuntimeError("boom 20000000001")

    monkeypatch.setattr(credits_module, "record_credits", broken)
    port = RecordingPort(FakeSunat.from_yaml(FIXTURE), cast("Pool", _OpenPool()))

    await port.fetch_document(KEY, PDF)
    await port.settle()

    assert "RuntimeError" in caplog.text
    assert "20000000001" not in caplog.text


class _BlockingInner:
    """An inner port that raises one ``SunatBlocked`` carrying a paid file, and counts its calls."""

    def __init__(self, kind: BlockKind) -> None:
        self.kind: BlockKind = kind
        self.calls = 0
        self.error = SunatBlocked(kind, paid_files=(DocFile("pdf", "a.pdf", b"x", "0" * 64),))

    async def fetch_document(self, key: DocKey, kinds: frozenset[str]) -> Any:
        self.calls += 1
        raise self.error

    async def lookup_ruc(self, ruc: str, conn: object | None = None) -> Any:
        raise AssertionError("not used")

    async def exchange_rate(self, day: date) -> Decimal:
        raise AssertionError("not used")


async def test_an_inner_block_is_raised_as_it_came_before_the_pool_is_touched() -> None:
    """R-S13, R-S5: the inner SunatBlocked, paid files intact, is raised though the pool never answers."""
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

    inner = _BlockingInner("auth")
    port = RecordingPort(inner, cast("Pool", _Waiting()))

    with pytest.raises(SunatBlocked) as raised:
        await asyncio.wait_for(port.fetch_document(KEY, PDF), timeout=1)

    assert raised.value is inner.error
    assert raised.value.paid_files == inner.error.paid_files
    release.set()
    await port.settle()


async def test_a_set_skip_flag_raises_blocked_without_calling_the_inner_port(
    real_skip_read: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-S13: while the flag is set the call is refused before the provider and no notice goes out."""

    async def flagged(conn: object) -> BlockKind:
        return "auth"

    monkeypatch.setattr(credits_module, "skipped", flagged)
    inner = _BlockingInner("quota")
    notified: list[PerunioEvent] = []

    async def notify(conn: object, event: PerunioEvent) -> None:
        notified.append(event)

    port = RecordingPort(inner, cast("Pool", _OpenPool()), PerunioNotices(notify))

    with pytest.raises(SunatBlocked) as raised:
        await port.fetch_document(KEY, PDF)
    await port.settle()

    assert raised.value.kind == "auth"
    assert (inner.calls, notified) == (0, [])


@pytest.mark.parametrize("error", [psycopg_pool.PoolTimeout("slow"), ValueError("bad"), TimeoutError()])
async def test_an_unreadable_skip_flag_is_a_safe_retry(
    real_skip_read: None, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, error: Exception
) -> None:
    """R-S13: a failed flag read raises an unbilled SunatUnavailable and the inner port is not called."""

    async def broken(conn: object) -> None:
        raise error

    monkeypatch.setattr(credits_module, "skipped", broken)
    inner = _BlockingInner("quota")
    port = RecordingPort(inner, cast("Pool", _OpenPool()))

    with pytest.raises(SunatUnavailable) as raised:
        await port.fetch_document(KEY, PDF)

    assert raised.value.may_have_billed is False
    assert inner.calls == 0
    assert type(error).__name__ in caplog.text


async def test_a_block_records_once_and_notifies_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """R-S13: two inner quota blocks raise twice, but only the call that set the flag notifies."""
    sets = iter([True, False])
    skipped_kinds: list[str] = []
    notified: list[PerunioEvent] = []

    async def fake_skip(conn: object, kind: str) -> bool:
        skipped_kinds.append(kind)
        return next(sets)

    async def notify(conn: object, event: PerunioEvent) -> None:
        notified.append(event)

    monkeypatch.setattr(credits_module, "skip", fake_skip)
    port = RecordingPort(_BlockingInner("quota"), cast("Pool", _OpenPool()), PerunioNotices(notify))

    for _ in range(2):
        with pytest.raises(SunatBlocked):
            await port.fetch_document(KEY, PDF)
    await port.settle()

    assert skipped_kinds == ["quota", "quota"]
    assert notified == [PerunioEvent("quota")]


async def test_a_failing_notify_is_logged_by_type_and_settle_returns(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """R-S13: a notice that fails is logged by type only and never raised."""

    async def fake_skip(conn: object, kind: str) -> bool:
        return True

    async def notify(conn: object, event: PerunioEvent) -> None:
        raise RuntimeError("boom 20000000001")

    monkeypatch.setattr(credits_module, "skip", fake_skip)
    port = RecordingPort(_BlockingInner("changed"), cast("Pool", _OpenPool()), PerunioNotices(notify))

    with pytest.raises(SunatBlocked):
        await port.fetch_document(KEY, PDF)
    await port.settle()

    assert "RuntimeError" in caplog.text
    assert "20000000001" not in caplog.text


async def test_the_rate_passes_straight_through() -> None:
    """R-Q15: the recorder hands the day to the inner port and returns its answer."""
    inner = FakeSunat({}, {})
    day = date(2027, 1, 4)

    assert await RecordingPort(inner, cast("Pool", None)).exchange_rate(day) == FAKE_RATE
    assert inner.calls == [("rate", "2027-01-04")]
