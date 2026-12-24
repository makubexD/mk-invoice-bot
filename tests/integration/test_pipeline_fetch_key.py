"""Integration tests for starting an invoice from a typed key (R-S10, BR-K01, BR-E04, BR-S01)."""

import asyncio
import hashlib
import logging
import stat
import threading
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from psycopg import AsyncConnection, OperationalError
from psycopg_pool import AsyncConnectionPool

from invoicebot.channels.base import Attachment, InboundMessage
from invoicebot.channels.buttons import parse_button_id
from invoicebot.config.models import MediaMaxBytes
from invoicebot.extract.fields import Field, Reading
from invoicebot.fetchers.perunio import paid_dir
from invoicebot.pipeline import fetch_key
from invoicebot.pipeline.fetch_key import (
    KeyFetchSetup,
    KeyRetry,
    KeyStart,
    correct_key,
    handle_key_press,
    key_button_id,
    key_of,
    make_fetch_key_handler,
    retry_key_fetch,
    start_key_fetch,
)
from invoicebot.pipeline.intake import handle_inbound
from invoicebot.pipeline.outgoing import Addressee, queue_message
from invoicebot.pipeline.route import natural_key
from invoicebot.pipeline.steps import EXTRACT_STEP, FETCH_KEY_STEP
from invoicebot.queue.jobs import Job, enqueue
from invoicebot.rules.messages_es import (
    KEY_BAD_PDF_LINE,
    KEY_BLOCKED_LINE,
    KEY_DOWNLOADS_OFF_LINE,
    KEY_GAVE_UP_LINE,
    KEY_MAY_HAVE_BILLED_LINE,
    KEY_NOT_DOWNLOADABLE_LINE,
    MESSAGES,
    REPROCESS_STARTED,
)
from invoicebot.states import FAILED
from invoicebot.store.invoices import (
    CANCELLED,
    claim_natural_key,
    create_invoice,
    load_reading,
    save_reading,
    set_pending_row,
    set_state,
)
from invoicebot.store.messages import store_inbound
from invoicebot.sunat.fake import FakeSunat
from invoicebot.sunat.key_text import KeyText
from invoicebot.sunat.port import (
    DocFile,
    DocKey,
    Fetched,
    SunatBlocked,
    SunatDownloadsOff,
    SunatInvalid,
    SunatNotDownloadable,
    SunatNotFound,
    SunatPortError,
    SunatUnavailable,
)

pytestmark = pytest.mark.asyncio(loop_scope="session")

PROFILE = "key-owner"
TIMEZONE = "America/Lima"
KEY = KeyText("20000000001", "01", "E001", "40")
MAX_QUEUED = 10


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def clean_tables(db_pool: AsyncConnectionPool[AsyncConnection[Any]]) -> AsyncIterator[None]:
    """Start each test with no invoices, jobs or outbox rows."""
    async with db_pool.connection() as conn:
        await conn.execute("TRUNCATE jobs, outbox, messages, invoices CASCADE")
    yield


def _message(external_id: str, profile_id: str = PROFILE) -> InboundMessage:
    return InboundMessage(
        channel="whatsapp",
        external_id=external_id,
        profile_id=profile_id,
        sender_role="owner",
        text="20000000001 E001 40",
        received_at=datetime.now(UTC),
    )


async def _start(
    conn: AsyncConnection[Any], external_id: str, key: KeyText = KEY, max_queued: int = MAX_QUEUED
) -> KeyStart:
    msg = _message(external_id)
    assert await store_inbound(conn, msg)
    return await start_key_fetch(conn, msg, key, max_queued, TIMEZONE)


async def _count(conn: AsyncConnection[Any], table: str) -> int:
    cur = await conn.execute(f"SELECT count(*) FROM {table}")  # noqa: S608 - fixed names from this file
    row = await cur.fetchone()
    assert row is not None
    return int(row[0])


async def _replies(conn: AsyncConnection[Any]) -> list[tuple[str, str]]:
    cur = await conn.execute(
        "SELECT payload_json->>'rule_id', payload_json->>'text' FROM outbox WHERE \"to\" = %s ORDER BY id",
        (PROFILE,),
    )
    return [(str(rule), str(text)) for rule, text in await cur.fetchall()]


async def test_a_new_key_creates_an_invoice_with_a_clave_reading_and_a_job(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-S10, BR-K01: one RECEIVED invoice, four clave fields, one fetch_key job, the BR-K01 reply."""
    async with db_pool.connection() as conn:
        started = await _start(conn, "k1")

        assert started.status == "queued"
        assert started.invoice_id is not None
        cur = await conn.execute("SELECT state FROM invoices")
        assert await cur.fetchall() == [("RECEIVED",)]
        reading = await load_reading(conn, started.invoice_id)
        assert reading is not None
        assert {name: field.source for name, field in reading.fields.items()} == dict.fromkeys(
            ("ruc_emisor", "tipo", "serie", "numero"), "clave"
        )
        cur = await conn.execute("SELECT step FROM jobs WHERE invoice_id = %s", (started.invoice_id,))
        assert await cur.fetchall() == [(FETCH_KEY_STEP,)]
        assert await key_of(conn, started.invoice_id) == KEY
        [(rule, text)] = await _replies(conn)
        assert rule == "BR-K01"
        assert f"la factura E001-40 de RUC 20000000001 (#{started.invoice_id})" in text


async def test_the_same_key_again_is_a_duplicate_and_creates_nothing(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-E04: a live holder answers with the first invoice; no second invoice, no second job."""
    async with db_pool.connection() as conn:
        first = await _start(conn, "k1")
        second = await _start(conn, "k2")

        assert second == KeyStart("duplicate", first.invoice_id)
        assert await _count(conn, "invoices") == 1
        assert await _count(conn, "jobs") == 1
        rule, text = (await _replies(conn))[-1]
        assert rule == "BR-E04"
        assert f"(#{first.invoice_id})" in text


async def test_a_cancelled_holder_gives_the_key_up(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-E04: the key of a CANCELLED invoice is taken by the new one."""
    async with db_pool.connection() as conn:
        first = await _start(conn, "k1")
        assert first.invoice_id is not None
        await set_state(conn, first.invoice_id, CANCELLED, rule_id="BR-E04", expected="RECEIVED")

        second = await _start(conn, "k2")

        assert second.status == "queued"
        assert second.invoice_id != first.invoice_id


async def test_a_full_queue_answers_back_pressure_and_creates_nothing(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-S01: with max_queued invoices due nothing is created."""
    async with db_pool.connection() as conn:
        await _start(conn, "k1")

        started = await _start(conn, "k2", KeyText("20000000001", "01", "E001", "41"), max_queued=1)

        assert started == KeyStart("back_pressure", None)
        assert await _count(conn, "invoices") == 1
        assert (await _replies(conn))[-1][0] == "BR-S01"


@pytest.mark.parametrize("typed_numero", ["00000040", "40"])
async def test_the_natural_key_equals_an_extracted_readings(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], typed_numero: str
) -> None:
    """R-S10: an extracted reading of the same document claims the same natural key."""
    async with db_pool.connection() as conn:
        started = await _start(conn, "k1", KeyText("20000000001", "01", "E001", typed_numero))
        assert started.invoice_id is not None
        stored = await load_reading(conn, started.invoice_id)
        assert stored is not None
        extracted = Reading(
            {
                "ruc_emisor": Field("20000000001", "qr", 0.9),
                "tipo": Field("01", "qr", 0.9),
                "serie": Field("E001", "qr", 0.9),
                "numero": Field("40", "qr", 0.9),
            },
            None,
        )
        assert natural_key(PROFILE, stored) == natural_key(PROFILE, extracted)
        cur = await conn.execute("SELECT natural_key FROM invoices WHERE id = %s", (started.invoice_id,))
        assert await cur.fetchone() == (natural_key(PROFILE, extracted),)


async def test_the_saved_reading_loads_back_with_its_clave_sources(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-S10: clave round-trips through the reading's JSON; an unknown source is still refused."""
    async with db_pool.connection() as conn:
        invoice_id = await create_invoice(conn, PROFILE, "whatsapp")
        await save_reading(conn, invoice_id, Reading({"serie": Field("E001", "clave", 1.0)}, None))
        loaded = await load_reading(conn, invoice_id)
        assert loaded is not None
        assert loaded.fields["serie"].source == "clave"
        await conn.execute(
            "UPDATE invoices SET fields_json = jsonb_set(fields_json, '{fields,serie,source}', '\"bogus\"')"
            " WHERE id = %s",
            (invoice_id,),
        )
        with pytest.raises(ValueError, match="source"):
            await load_reading(conn, invoice_id)


PDF = b"%PDF-1.4\n% a paid invoice\n"
KEY_TEXT = "20000000001-01-E001-40"
PDF_CAP = 1000


def _setup(port: FakeSunat, data_dir: Path, max_pdf: int = PDF_CAP) -> KeyFetchSetup:
    return KeyFetchSetup(
        port=port,
        data_dir=data_dir,
        max_bytes=MediaMaxBytes(image=1, pdf=max_pdf, xml=1, zip=1),
        retry=KeyRetry(),
        timezone=TIMEZONE,
    )


def _port(content: bytes = PDF) -> FakeSunat:
    return FakeSunat({}, {KEY_TEXT: {"pdf": content}}, credits=None)


async def _job_of(conn: AsyncConnection[Any], invoice_id: int) -> Job:
    cur = await conn.execute(
        "SELECT id FROM jobs WHERE invoice_id = %s AND step = %s ORDER BY id DESC LIMIT 1",
        (invoice_id, FETCH_KEY_STEP),
    )
    row = await cur.fetchone()
    assert row is not None
    return Job(
        id=int(row[0]),
        invoice_id=invoice_id,
        step=FETCH_KEY_STEP,
        attempts=0,
        crashes=0,
        lease_until=datetime.now(UTC),
    )


async def _queued(db_pool: AsyncConnectionPool[AsyncConnection[Any]]) -> tuple[int, Job]:
    async with db_pool.connection() as conn:
        started = await _start(conn, "k1")
        assert started.invoice_id is not None
        return started.invoice_id, await _job_of(conn, started.invoice_id)


async def _files(conn: AsyncConnection[Any]) -> list[tuple[str, str | None, str, int]]:
    cur = await conn.execute("SELECT kind, remote_ref, sha256, size FROM files ORDER BY id")
    return [(str(k), r, str(h), int(n)) for k, r, h, n in await cur.fetchall()]


async def _extract_jobs(conn: AsyncConnection[Any]) -> int:
    cur = await conn.execute("SELECT count(*) FROM jobs WHERE step = %s", (EXTRACT_STEP,))
    row = await cur.fetchone()
    assert row is not None
    return int(row[0])


def _content_and_mode(path: Path) -> tuple[bytes, int]:
    return path.read_bytes(), stat.S_IMODE(path.stat().st_mode)


def _kept_pdf(data_dir: Path, invoice_id: int) -> Path:
    return paid_dir(data_dir / "tmp" / str(invoice_id), KEY.doc_key()) / "pdf"


async def test_fetch_key_found_files_the_pdf_keeps_it_and_queues_extract(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-S11, E-D055: one file row, one extract job, the pdf kept, the port called once."""
    invoice_id, job = await _queued(db_pool)
    port = _port()

    await make_fetch_key_handler(db_pool, _setup(port, tmp_path))(job)

    async with db_pool.connection() as conn:
        assert await _files(conn) == [
            ("pdf", f"perunio:{KEY_TEXT}", hashlib.sha256(PDF).hexdigest(), len(PDF))
        ]
        assert await _extract_jobs(conn) == 1
        cur = await conn.execute("SELECT local_path FROM files")
        row = await cur.fetchone()
    assert row is not None
    stored = Path(row[0])
    assert stored == tmp_path / "tmp" / str(invoice_id) / "clave" / f"{KEY_TEXT}.pdf"
    assert _content_and_mode(stored) == (PDF, 0o600)
    assert _kept_pdf(tmp_path, invoice_id).read_bytes() == PDF
    assert port.calls == [("fetch", KEY_TEXT)]


async def test_fetch_key_run_twice_stores_one_file_and_calls_the_port_once(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-S11: a retried job does nothing twice."""
    _, job = await _queued(db_pool)
    port = _port()
    handler = make_fetch_key_handler(db_pool, _setup(port, tmp_path))

    await handler(job)
    await handler(job)

    async with db_pool.connection() as conn:
        assert len(await _files(conn)) == 1
        assert await _extract_jobs(conn) == 1
    assert len(port.calls) == 1


async def test_fetch_key_a_pdf_kept_by_an_earlier_run_needs_no_port_call(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """E-D055: a kept paid pdf is stored without asking the port again."""
    invoice_id, job = await _queued(db_pool)
    kept = _kept_pdf(tmp_path, invoice_id)
    kept.parent.mkdir(parents=True)
    kept.write_bytes(PDF)
    port = _port()

    await make_fetch_key_handler(db_pool, _setup(port, tmp_path))(job)

    async with db_pool.connection() as conn:
        assert len(await _files(conn)) == 1
        assert await _extract_jobs(conn) == 1
    assert port.calls == []


async def test_fetch_key_a_superseded_job_does_nothing(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-S11: a newer fetch_key job for the invoice makes this one stale."""
    invoice_id, job = await _queued(db_pool)
    async with db_pool.connection() as conn:
        await enqueue(conn, invoice_id, FETCH_KEY_STEP)
    port = _port()

    await make_fetch_key_handler(db_pool, _setup(port, tmp_path))(job)

    async with db_pool.connection() as conn:
        assert await _files(conn) == []
    assert port.calls == []


async def test_fetch_key_a_cancelled_invoice_does_nothing(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-S11: only a RECEIVED invoice is fetched."""
    invoice_id, job = await _queued(db_pool)
    async with db_pool.connection() as conn:
        await set_state(conn, invoice_id, CANCELLED, rule_id="BR-E04", expected="RECEIVED")
    port = _port()

    await make_fetch_key_handler(db_pool, _setup(port, tmp_path))(job)

    async with db_pool.connection() as conn:
        assert await _files(conn) == []
    assert port.calls == []


async def test_fetch_key_a_commit_that_fails_after_a_kept_download_is_stored_by_the_rerun(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-S5, E-D055: the failed commit raises for the queue's retry, which pays nothing more."""
    _, job = await _queued(db_pool)
    port = _port()
    handler = make_fetch_key_handler(db_pool, _setup(port, tmp_path))
    real_add_file = fetch_key.add_file
    failures = [OperationalError("commit lost")]

    async def flaky(*args: Any, **kwargs: Any) -> int:
        if failures:
            raise failures.pop()
        return await real_add_file(*args, **kwargs)

    monkeypatch.setattr(fetch_key, "add_file", flaky)

    with pytest.raises(OperationalError, match="commit lost"):
        await handler(job)
    async with db_pool.connection() as conn:
        assert await _files(conn) == []
    await handler(job)

    async with db_pool.connection() as conn:
        assert len(await _files(conn)) == 1
        assert await _extract_jobs(conn) == 1
    assert len(port.calls) == 1


async def test_fetch_key_a_failed_commit_with_a_pdf_that_was_not_kept_ends_with_br_k05(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """R-S5, BR-K05: nothing kept and the store failed: one error log, BR-K05, no raise, no second payment."""
    invoice_id, job = await _queued(db_pool)
    port = _port()

    async def broken(*_args: Any, **_kwargs: Any) -> int:
        raise OperationalError("commit lost")

    monkeypatch.setattr("invoicebot.fetchers.perunio.keep_paid", lambda *_args, **_kwargs: False)
    monkeypatch.setattr(fetch_key, "add_file", broken)

    with caplog.at_level(logging.ERROR, logger="invoicebot.pipeline.fetch_key"):
        await make_fetch_key_handler(db_pool, _setup(port, tmp_path))(job)

    async with db_pool.connection() as conn:
        assert await _files(conn) == []
        assert (await _replies(conn))[-1][0] == "BR-K05"
        cur = await conn.execute("SELECT state FROM invoices WHERE id = %s", (invoice_id,))
        assert await cur.fetchone() == ("MANUAL_REQUIRED",)
    errors = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert len(errors) == 1
    assert str(invoice_id) in errors[0].getMessage()
    assert str(job.id) in errors[0].getMessage()
    assert len(port.calls) == 1


@pytest.mark.parametrize(
    "content", [b"<html>not a pdf</html>", PDF + b"x" * PDF_CAP], ids=["not-pdf", "over-cap"]
)
async def test_fetch_key_a_pdf_that_is_not_usable_ends_with_br_k05(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path, content: bytes
) -> None:
    """BR-K05: a paid pdf that is not a PDF or is over the cap gives no file row and no raise."""
    invoice_id, job = await _queued(db_pool)

    await make_fetch_key_handler(db_pool, _setup(_port(content), tmp_path))(job)

    async with db_pool.connection() as conn:
        assert await _files(conn) == []
        assert await _extract_jobs(conn) == 0
        rule, text = (await _replies(conn))[-1]
        cur = await conn.execute("SELECT state FROM invoices WHERE id = %s", (invoice_id,))
        assert await cur.fetchone() == ("MANUAL_REQUIRED",)
    assert rule == "BR-K05"
    assert KEY_BAD_PDF_LINE in text


async def test_fetch_key_an_error_that_carries_a_paid_pdf_is_used_as_found(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """R-S5: the paid pdf of a failed call is used, kept, and one warning names the error type."""
    invoice_id, job = await _queued(db_pool)
    port = _port()
    paid = DocFile("pdf", "x.pdf", PDF, hashlib.sha256(PDF).hexdigest())
    port.fail(KEY_TEXT, SunatNotFound("late", may_have_billed=True, paid_files=(paid,)))

    with caplog.at_level(logging.WARNING, logger="invoicebot.pipeline.fetch_key"):
        await make_fetch_key_handler(db_pool, _setup(port, tmp_path))(job)

    async with db_pool.connection() as conn:
        assert len(await _files(conn)) == 1
        assert await _extract_jobs(conn) == 1
    assert _kept_pdf(tmp_path, invoice_id).read_bytes() == PDF
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert "SunatNotFound" in warnings[0]


async def test_fetch_key_a_block_that_carries_a_paid_pdf_names_its_kind(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """R-S2: the one warning for a paid pdf delivered despite a block names the block's kind."""
    _, job = await _queued(db_pool)
    port = _port()
    paid = DocFile("pdf", "x.pdf", PDF, hashlib.sha256(PDF).hexdigest())
    port.fail(KEY_TEXT, SunatBlocked("changed", may_have_billed=True, paid_files=(paid,)))

    with caplog.at_level(logging.WARNING, logger="invoicebot.pipeline.fetch_key"):
        await make_fetch_key_handler(db_pool, _setup(port, tmp_path))(job)

    async with db_pool.connection() as conn:
        assert len(await _files(conn)) == 1
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert "SunatBlocked (changed)" in warnings[0]


async def _last_reply(conn: AsyncConnection[Any]) -> tuple[str, list[str]]:
    """Return the rule and the button ids of the newest reply."""
    cur = await conn.execute(
        "SELECT payload_json->>'rule_id', payload_json->'buttons' FROM outbox WHERE \"to\" = %s"
        " ORDER BY id DESC LIMIT 1",
        (PROFILE,),
    )
    row = await cur.fetchone()
    assert row is not None
    return str(row[0]), [str(button["id"]) for button in row[1] or []]


async def _state(conn: AsyncConnection[Any], invoice_id: int) -> str:
    cur = await conn.execute("SELECT state FROM invoices WHERE id = %s", (invoice_id,))
    row = await cur.fetchone()
    assert row is not None
    return str(row[0])


async def test_fetch_key_not_found_asks_whether_the_key_is_right(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-S12, BR-K03: SUNAT has no such document: MANUAL_REQUIRED with fix, pdf and cancel buttons."""
    invoice_id, job = await _queued(db_pool)
    port = _port()
    port.fail(KEY_TEXT, SunatNotFound("unknown"))

    await make_fetch_key_handler(db_pool, _setup(port, tmp_path))(job)

    async with db_pool.connection() as conn:
        assert await _state(conn, invoice_id) == "MANUAL_REQUIRED"
        assert await _last_reply(conn) == (
            "BR-K03",
            [f"k{invoice_id}:fix", f"k{invoice_id}:pdf", f"/cancelar {invoice_id}"],
        )
        assert await _files(conn) == []


async def test_fetch_key_a_key_the_library_refuses_is_treated_as_not_found(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-S12, BR-K03: SunatInvalid from the port gives the same question as not found."""
    invoice_id, job = await _queued(db_pool)
    port = _port()
    port.fail(KEY_TEXT, SunatInvalid("bad key"))

    await make_fetch_key_handler(db_pool, _setup(port, tmp_path))(job)

    async with db_pool.connection() as conn:
        assert (await _last_reply(conn))[0] == "BR-K03"
        assert await _state(conn, invoice_id) == "MANUAL_REQUIRED"


async def test_fetch_key_not_downloadable_ends_with_br_k05_without_a_fix_button(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-S12, BR-K05, E-D057: a document that cannot be downloaded never asks to correct the key."""
    invoice_id, job = await _queued(db_pool)
    port = _port()
    port.fail(KEY_TEXT, SunatNotDownloadable("guia"))

    await make_fetch_key_handler(db_pool, _setup(port, tmp_path))(job)

    async with db_pool.connection() as conn:
        rule, buttons = await _last_reply(conn)
        text = (await _replies(conn))[-1][1]
        assert await _state(conn, invoice_id) == "MANUAL_REQUIRED"
    assert rule == "BR-K05"
    assert KEY_NOT_DOWNLOADABLE_LINE in text
    assert buttons == [f"k{invoice_id}:retry", f"k{invoice_id}:pdf", f"/cancelar {invoice_id}"]


async def test_fetch_key_without_a_provider_key_says_downloads_are_off(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """BR-K05, E-D660: a job queued before the key was missing ends at once and says why."""
    invoice_id, job = await _queued(db_pool)
    port = _port()
    port.fail(KEY_TEXT, SunatDownloadsOff("no Perunio key"))

    await make_fetch_key_handler(db_pool, _setup(port, tmp_path))(job)

    async with db_pool.connection() as conn:
        text = (await _replies(conn))[-1][1]
        assert await _state(conn, invoice_id) == "MANUAL_REQUIRED"
    assert KEY_DOWNLOADS_OFF_LINE in text


async def test_fetch_key_blocked_records_the_kind_and_ends_with_br_k05(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-S12, BR-K05: a blocked provider is final; the kind goes into the flow data."""
    invoice_id, job = await _queued(db_pool)
    port = _port()
    port.fail(KEY_TEXT, SunatBlocked("quota"))

    await make_fetch_key_handler(db_pool, _setup(port, tmp_path))(job)

    async with db_pool.connection() as conn:
        rule, _ = await _last_reply(conn)
        text = (await _replies(conn))[-1][1]
        cur = await conn.execute(
            "SELECT flow_data_json->'clave'->>'blocked' FROM invoices WHERE id = %s", (invoice_id,)
        )
        assert await cur.fetchone() == ("quota",)
    assert rule == "BR-K05"
    assert KEY_BLOCKED_LINE in text


async def test_fetch_key_unavailable_after_billing_ends_at_once_with_no_new_job(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-S12, BR-K05: a retry could pay again, so a billed failure is final."""
    invoice_id, job = await _queued(db_pool)
    port = _port()
    port.fail(KEY_TEXT, SunatUnavailable(may_have_billed=True))

    await make_fetch_key_handler(db_pool, _setup(port, tmp_path))(job)

    async with db_pool.connection() as conn:
        rule, _ = await _last_reply(conn)
        text = (await _replies(conn))[-1][1]
        assert await _state(conn, invoice_id) == "MANUAL_REQUIRED"
        cur = await conn.execute("SELECT count(*) FROM jobs WHERE step = %s", (FETCH_KEY_STEP,))
        assert await cur.fetchone() == (1,)
    assert rule == "BR-K05"
    assert KEY_MAY_HAVE_BILLED_LINE in text


async def test_fetch_key_a_blocked_error_that_carries_a_paid_pdf_is_not_a_failure(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-S12, R-S5: the paid pdf is used as found, so there is no BR-K05."""
    invoice_id, job = await _queued(db_pool)
    port = _port()
    paid = DocFile("pdf", "x.pdf", PDF, hashlib.sha256(PDF).hexdigest())
    port.fail(KEY_TEXT, SunatBlocked("quota", may_have_billed=True, paid_files=(paid,)))

    await make_fetch_key_handler(db_pool, _setup(port, tmp_path))(job)

    async with db_pool.connection() as conn:
        assert len(await _files(conn)) == 1
        assert await _state(conn, invoice_id) == "RECEIVED"
        assert all(rule != "BR-K05" for rule, _ in await _replies(conn))


class _CancellingPort:
    """A port that cancels the invoice while the document is being fetched, then finds nothing."""

    def __init__(self, pool: AsyncConnectionPool[AsyncConnection[Any]], invoice_id: int) -> None:
        self._pool = pool
        self._invoice_id = invoice_id

    async def fetch_document(self, key: DocKey, kinds: frozenset[str]) -> Fetched:  # port signature
        async with self._pool.connection() as conn:
            await set_state(conn, self._invoice_id, CANCELLED, rule_id="BR-E04", expected="RECEIVED")
        raise SunatNotFound("gone")


async def test_fetch_key_an_invoice_that_moved_on_is_left_alone(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-S12, D95: an outcome for an invoice no longer RECEIVED completes the job and says nothing."""
    invoice_id, job = await _queued(db_pool)
    port = _CancellingPort(db_pool, invoice_id)
    setup = KeyFetchSetup(
        port=port,  # type: ignore[arg-type]  # a one-method stand-in for the port, as the fake channel is
        data_dir=tmp_path,
        max_bytes=MediaMaxBytes(image=1, pdf=PDF_CAP, xml=1, zip=1),
        retry=KeyRetry(),
        timezone=TIMEZONE,
    )

    await make_fetch_key_handler(db_pool, setup)(job)

    async with db_pool.connection() as conn:
        assert await _state(conn, invoice_id) == "CANCELLED"
        assert [rule for rule, _ in await _replies(conn)] == ["BR-K01"]


async def test_the_key_button_ids_are_not_read_as_any_other_buttons_id() -> None:
    """R-S12: ``k<id>:<action>`` is neither a reply button id, a command, nor an ERP ``k_`` id."""
    button = fetch_key.key_button_id(12, "fix")
    assert button == "k12:fix"
    assert parse_button_id(button) is None
    assert not button.startswith(("k_", "/"))


async def _minutes_ahead(conn: AsyncConnection[Any], invoice_id: int) -> float:
    """Return how many minutes after the database clock the newest fetch_key job is due."""
    cur = await conn.execute(
        "SELECT extract(epoch FROM run_after - now()) / 60 FROM jobs WHERE invoice_id = %s AND step = %s"
        " ORDER BY id DESC LIMIT 1",
        (invoice_id, FETCH_KEY_STEP),
    )
    row = await cur.fetchone()
    assert row is not None
    return float(row[0])


async def _retry_until(conn: AsyncConnection[Any], invoice_id: int) -> str | None:
    cur = await conn.execute(
        "SELECT flow_data_json->'clave'->>'retry_until' FROM invoices WHERE id = %s", (invoice_id,)
    )
    row = await cur.fetchone()
    assert row is not None
    return row[0]


async def test_fetch_key_the_first_unavailable_answers_br_k04_and_queues_a_delayed_job(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-S12, BR-K04: tell the sender once, store the deadline, ask again in retry.minutes."""
    invoice_id, job = await _queued(db_pool)
    port = _port()
    port.fail(KEY_TEXT, SunatUnavailable())

    await make_fetch_key_handler(db_pool, _setup(port, tmp_path))(job)

    async with db_pool.connection() as conn:
        rule, text = (await _replies(conn))[-1]
        assert rule == "BR-K04"
        assert "cada 30 min hasta mañana a las 18:00" in text
        assert 29 < await _minutes_ahead(conn, invoice_id) < 31
        assert await _state(conn, invoice_id) == "RECEIVED"
        deadline = await _retry_until(conn, invoice_id)
    assert deadline is not None
    assert deadline.endswith("-05:00")
    assert "T18:00:00" in deadline


async def test_fetch_key_the_second_unavailable_is_silent_and_queues_another_job(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-S12: BR-K04 goes out once; every later failure only queues the next try."""
    invoice_id, job = await _queued(db_pool)
    port = _port()
    port.fail(KEY_TEXT, SunatUnavailable())
    handler = make_fetch_key_handler(db_pool, _setup(port, tmp_path))
    await handler(job)
    async with db_pool.connection() as conn:
        again = await _job_of(conn, invoice_id)

    await handler(again)

    async with db_pool.connection() as conn:
        assert [rule for rule, _ in await _replies(conn)].count("BR-K04") == 1
        cur = await conn.execute("SELECT count(*) FROM jobs WHERE step = %s", (FETCH_KEY_STEP,))
        assert await cur.fetchone() == (3,)
        assert 29 < await _minutes_ahead(conn, invoice_id) < 31


async def test_fetch_key_retry_after_longer_than_the_wait_sets_the_delay(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-S12: the larger of retry.minutes and the error's retry_after is the delay."""
    invoice_id, job = await _queued(db_pool)
    port = _port()
    port.fail(KEY_TEXT, SunatUnavailable(retry_after=3600))

    await make_fetch_key_handler(db_pool, _setup(port, tmp_path))(job)

    async with db_pool.connection() as conn:
        assert 59 < await _minutes_ahead(conn, invoice_id) < 61


async def test_fetch_key_unavailable_past_the_deadline_gives_up_with_br_k05(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-S12, BR-K05: at or past retry_until the fetch ends and no job is queued."""
    invoice_id, job = await _queued(db_pool)
    async with db_pool.connection() as conn:
        await conn.execute(
            "UPDATE invoices SET flow_data_json = jsonb_set(flow_data_json, '{clave,retry_until}',"
            " '\"2020-01-01T18:00:00-05:00\"') WHERE id = %s",
            (invoice_id,),
        )
    port = _port()
    port.fail(KEY_TEXT, SunatUnavailable())

    await make_fetch_key_handler(db_pool, _setup(port, tmp_path))(job)

    async with db_pool.connection() as conn:
        rule, text = (await _replies(conn))[-1]
        assert await _state(conn, invoice_id) == "MANUAL_REQUIRED"
        cur = await conn.execute("SELECT count(*) FROM jobs WHERE step = %s", (FETCH_KEY_STEP,))
        assert await cur.fetchone() == (1,)
    assert rule == "BR-K05"
    assert KEY_GAVE_UP_LINE.split("{")[0] in text
    assert "18:00" in text


async def test_fetch_key_found_after_unavailable_stores_the_file_without_br_k05(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-S12: the delayed job finds the document and carries on as a first-time find."""
    invoice_id, job = await _queued(db_pool)
    port = _port()
    port.fail(KEY_TEXT, SunatUnavailable())
    handler = make_fetch_key_handler(db_pool, _setup(port, tmp_path))
    await handler(job)
    port.clear(KEY_TEXT)
    async with db_pool.connection() as conn:
        again = await _job_of(conn, invoice_id)

    await handler(again)

    async with db_pool.connection() as conn:
        assert len(await _files(conn)) == 1
        assert await _extract_jobs(conn) == 1
        assert all(rule != "BR-K05" for rule, _ in await _replies(conn))


async def test_fetch_key_the_delayed_job_of_a_cancelled_invoice_does_nothing(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-S12: cancelling while waiting ends the retries."""
    invoice_id, job = await _queued(db_pool)
    port = _port()
    port.fail(KEY_TEXT, SunatUnavailable())
    handler = make_fetch_key_handler(db_pool, _setup(port, tmp_path))
    await handler(job)
    async with db_pool.connection() as conn:
        again = await _job_of(conn, invoice_id)
        await set_state(conn, invoice_id, CANCELLED, rule_id="BR-E04", expected="RECEIVED")
    calls = len(port.calls)

    await handler(again)

    assert len(port.calls) == calls


async def _inbound(
    pool: AsyncConnectionPool[AsyncConnection[Any]],
    external_id: str,
    *,
    text: str = "",
    button: str | None = None,
    profile_id: str = PROFILE,
) -> None:
    """Hand one message or button press to intake, as the channel adapter does."""
    msg = InboundMessage(
        channel="whatsapp",
        external_id=external_id,
        profile_id=profile_id,
        sender_role="owner",
        text=text,
        button_id=button,
        received_at=datetime.now(UTC),
    )
    async with pool.connection() as conn:
        await handle_inbound(
            conn,
            msg,
            max_queued_per_sender=MAX_QUEUED,
            media_max_bytes=MediaMaxBytes(image=1, pdf=PDF_CAP, xml=1, zip=1),
            timezone=TIMEZONE,
        )


async def _park(
    pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path, error: Exception, external_id: str = "k1"
) -> int:
    """Start a key invoice and run its fetch against a port that fails with ``error``; return its id."""
    async with pool.connection() as conn:
        started = await _start(conn, external_id)
        assert started.invoice_id is not None
        job = await _job_of(conn, started.invoice_id)
    port = _port()
    port.fail(KEY_TEXT, error)  # type: ignore[arg-type]  # every failure here is a SunatPortError
    await make_fetch_key_handler(pool, _setup(port, tmp_path))(job)
    return started.invoice_id


async def _fetch_jobs(conn: AsyncConnection[Any]) -> int:
    cur = await conn.execute("SELECT count(*) FROM jobs WHERE step = %s", (FETCH_KEY_STEP,))
    row = await cur.fetchone()
    assert row is not None
    return int(row[0])


async def test_a_corrected_key_replaces_the_key_of_the_same_invoice(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-S12, BR-K06: Corregir asks for the key; the next key text corrects the same invoice."""
    invoice_id = await _park(db_pool, tmp_path, SunatNotFound("unknown"))

    await _inbound(db_pool, "p1", button=f"k{invoice_id}:fix")
    async with db_pool.connection() as conn:
        assert (await _last_reply(conn))[0] == "BR-K06"
    await _inbound(db_pool, "t1", text="20000000001 E001-41")

    async with db_pool.connection() as conn:
        assert await _state(conn, invoice_id) == "RECEIVED"
        assert await key_of(conn, invoice_id) == KeyText("20000000001", "01", "E001", "41")
        assert await _count(conn, "invoices") == 1
        assert await _fetch_jobs(conn) == 2
        reading = await load_reading(conn, invoice_id)
        assert reading is not None
        assert reading.value("numero") == "41"
        cur = await conn.execute("SELECT flow_data_json->'clave'->>'fixing' FROM invoices")
        assert await cur.fetchone() == ("false",)


async def test_a_corrected_key_held_by_another_live_invoice_cancels_this_one(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-S12, BR-E04: the corrected key is a duplicate of a live invoice: this one is cancelled."""
    async with db_pool.connection() as conn:
        holder = await _start(conn, "k0", KeyText("20000000001", "01", "E001", "41"))
    invoice_id = await _park(db_pool, tmp_path, SunatNotFound("unknown"))
    await _inbound(db_pool, "p1", button=f"k{invoice_id}:fix")

    await _inbound(db_pool, "t1", text="20000000001 E001-41")

    async with db_pool.connection() as conn:
        assert await _state(conn, invoice_id) == "CANCELLED"
        rule, text = (await _replies(conn))[-1]
        assert await _fetch_jobs(conn) == 2  # the holder's and this invoice's first; no new one
    assert rule == "BR-E04"
    assert f"(#{holder.invoice_id})" in text


async def test_retry_after_a_final_failure_fetches_again(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-S12: Reintentar on BR-K05 puts the invoice back to RECEIVED with a new job."""
    invoice_id = await _park(db_pool, tmp_path, SunatNotDownloadable("guia"))

    await _inbound(db_pool, "p1", button=f"k{invoice_id}:retry")

    async with db_pool.connection() as conn:
        assert await _state(conn, invoice_id) == "RECEIVED"
        assert await _fetch_jobs(conn) == 2
        assert (await _replies(conn))[-1][1] == f"Vuelvo a intentar el comprobante #{invoice_id}."


async def test_retry_on_an_invoice_that_is_not_waiting_is_stale(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-S12, BR-S02: a press on a RECEIVED invoice answers that the button no longer applies."""
    async with db_pool.connection() as conn:
        started = await _start(conn, "k1")
    assert started.invoice_id is not None

    await _inbound(db_pool, "p1", button=f"k{started.invoice_id}:retry")

    async with db_pool.connection() as conn:
        assert (await _replies(conn))[-1][0] == "BR-S02"
        assert await _fetch_jobs(conn) == 1


async def test_a_key_button_from_another_profile_is_ignored(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """R-S12: a press for someone else's invoice changes nothing, says nothing and is logged."""
    invoice_id = await _park(db_pool, tmp_path, SunatNotDownloadable("guia"))
    async with db_pool.connection() as conn:
        before = await _count(conn, "outbox")

    with caplog.at_level(logging.INFO, logger="invoicebot.pipeline.fetch_key"):
        await _inbound(db_pool, "p1", button=f"k{invoice_id}:retry", profile_id="someone-else")

    async with db_pool.connection() as conn:
        assert await _state(conn, invoice_id) == "MANUAL_REQUIRED"
        assert await _count(conn, "outbox") == before
    assert any("ignored key button" in record.getMessage() for record in caplog.records)


async def test_the_pdf_button_asks_for_the_pdf_and_keeps_the_state(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-S12, BR-F13: Te envío el PDF answers with the upload text and moves nothing."""
    invoice_id = await _park(db_pool, tmp_path, SunatNotDownloadable("guia"))

    await _inbound(db_pool, "p1", button=f"k{invoice_id}:pdf")

    async with db_pool.connection() as conn:
        assert (await _replies(conn))[-1][1] == MESSAGES["BR-F13_upload"]
        assert await _state(conn, invoice_id) == "MANUAL_REQUIRED"


async def _owner_sends_a_pdf(
    pool: AsyncConnectionPool[AsyncConnection[Any]], external_id: str = "owner-pdf"
) -> None:
    """Run intake for a PDF from the key's sender."""
    msg = InboundMessage(
        channel="whatsapp",
        external_id=external_id,
        profile_id=PROFILE,
        sender_role="owner",
        attachments=[Attachment(kind="pdf", media_ref="ref-owner", mime="application/pdf", size=10)],
        received_at=datetime.now(UTC),
    )
    async with pool.connection() as conn:
        await handle_inbound(
            conn,
            msg,
            max_queued_per_sender=MAX_QUEUED,
            media_max_bytes=MediaMaxBytes(image=1, pdf=PDF_CAP, xml=1, zip=1),
            timezone=TIMEZONE,
        )


@pytest.mark.parametrize(
    ("after_press", "taken"),
    [("nothing", True), ("another_ask", False), ("dont_know", False), ("cancelled", False)],
)
async def test_an_unquoted_pdf_after_the_pdf_button_goes_to_that_invoice(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path, after_press: str, taken: bool
) -> None:
    """R-S12: with a second invoice open the pressed one takes the PDF, until BR-F13 asks about another."""
    invoice_id = await _park(db_pool, tmp_path, SunatNotDownloadable("guia"))
    async with db_pool.connection() as conn:
        others = [await create_invoice(conn, PROFILE, "whatsapp") for _ in range(2)]
        await conn.execute("UPDATE invoices SET state = 'MANUAL_REQUIRED' WHERE id = ANY(%s)", (others,))
    await _inbound(db_pool, "p1", button=f"k{invoice_id}:pdf")
    async with db_pool.connection() as conn:
        if after_press == "another_ask":
            addressee = Addressee("whatsapp", PROFILE)
            await queue_message(conn, addressee, "PDF", invoice_id=others[0], rule_id="BR-F13")
        if after_press == "dont_know":
            addressee = Addressee("whatsapp", PROFILE)
            await queue_message(conn, addressee, "PDF", invoice_id=others[0], rule_id="BR-F02_dont_know")
        if after_press == "cancelled":
            await conn.execute("UPDATE invoices SET state = %s WHERE id = %s", (CANCELLED, invoice_id))

    await _owner_sends_a_pdf(db_pool)

    async with db_pool.connection() as conn:
        assert (await _replies(conn))[-1][0] == ("BR-S09" if taken else "BR-D14")
        states = {"nothing": "RECEIVED", "cancelled": CANCELLED}
        assert await _state(conn, invoice_id) == states.get(after_press, "MANUAL_REQUIRED")


async def test_a_second_unquoted_pdf_is_not_given_to_the_invoice_that_took_one(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-S12: once the pressed invoice has its PDF, the next one asks which invoice (BR-D14)."""
    invoice_id = await _park(db_pool, tmp_path, SunatNotDownloadable("guia"))
    async with db_pool.connection() as conn:
        others = [await create_invoice(conn, PROFILE, "whatsapp") for _ in range(2)]
        await conn.execute("UPDATE invoices SET state = 'MANUAL_REQUIRED' WHERE id = ANY(%s)", (others,))
    await _inbound(db_pool, "p1", button=f"k{invoice_id}:pdf")

    await _owner_sends_a_pdf(db_pool, "first-pdf")
    await _owner_sends_a_pdf(db_pool, "second-pdf")

    async with db_pool.connection() as conn:
        assert [rule for rule, _ in await _replies(conn)][-2:] == ["BR-S09", "BR-D14"]


async def _retrying(pool: AsyncConnectionPool[AsyncConnection[Any]], data_dir: Path) -> tuple[int, Job]:
    """Return a key invoice whose provider did not answer once, and its queued retry."""
    invoice_id, job = await _queued(pool)
    port = _port()
    port.fail(KEY_TEXT, SunatUnavailable())
    await make_fetch_key_handler(pool, _setup(port, data_dir))(job)
    async with pool.connection() as conn:
        return invoice_id, await _job_of(conn, invoice_id)


async def _untouched_by_the_fetch(pool: AsyncConnectionPool[AsyncConnection[Any]]) -> None:
    """Assert the owner's PDF still decides: no provider file, no extract, no new job or reply."""
    async with pool.connection() as conn:
        assert await _files(conn) == []
        assert await _extract_jobs(conn) == 0
        cur = await conn.execute("SELECT state FROM invoices")
        assert await cur.fetchall() == [("RECEIVED",)]
        assert [rule for rule, _text in await _replies(conn)] == ["BR-K01", "BR-K04", "BR-S09"]


async def test_fetch_key_a_retry_queued_before_the_owners_pdf_never_calls_the_port(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-S12: once the owner's PDF is taken, the queued retry neither pays nor files."""
    _, retry = await _retrying(db_pool, tmp_path)
    await _owner_sends_a_pdf(db_pool)
    port = _port()

    await make_fetch_key_handler(db_pool, _setup(port, tmp_path))(retry)

    assert port.calls == []
    await _untouched_by_the_fetch(db_pool)


class _PdfArrivesMeanwhile(FakeSunat):
    """A port during whose purchase the owner sends the PDF."""

    def __init__(self, pool: AsyncConnectionPool[AsyncConnection[Any]], content: bytes = PDF) -> None:
        super().__init__({}, {KEY_TEXT: {"pdf": content}}, credits=None)
        self._pool = pool

    async def fetch_document(self, key: DocKey, kinds: frozenset[str]) -> Fetched:
        await _owner_sends_a_pdf(self._pool)
        return await super().fetch_document(key, kinds)


async def test_fetch_key_a_purchase_in_flight_keeps_its_pdf_but_does_not_attach_it(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-S12, E-D055: the PDF already paid for stays kept; the owner's PDF is the invoice's file."""
    invoice_id, retry = await _retrying(db_pool, tmp_path)

    await make_fetch_key_handler(db_pool, _setup(_PdfArrivesMeanwhile(db_pool), tmp_path))(retry)

    assert _kept_pdf(tmp_path, invoice_id).read_bytes() == PDF
    await _untouched_by_the_fetch(db_pool)


@pytest.mark.parametrize(
    "outcome",
    [SunatNotFound(), SunatUnavailable(), SunatUnavailable(may_have_billed=True), SunatBlocked("quota")],
)
async def test_fetch_key_a_failure_in_flight_does_not_move_a_taken_invoice(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path, outcome: SunatPortError
) -> None:
    """R-S12: a port error that arrives after the owner's PDF parks, retries and says nothing."""
    invoice_id, retry = await _retrying(db_pool, tmp_path)
    port = _PdfArrivesMeanwhile(db_pool)
    port.fail(KEY_TEXT, outcome)

    await make_fetch_key_handler(db_pool, _setup(port, tmp_path))(retry)

    await _untouched_by_the_fetch(db_pool)
    async with db_pool.connection() as conn:
        assert (await _job_of(conn, invoice_id)).id == retry.id


async def test_fetch_key_a_bad_pdf_in_flight_does_not_move_a_taken_invoice(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-S12: an unusable provider PDF is no failure once the owner's PDF was taken."""
    _, retry = await _retrying(db_pool, tmp_path)
    port = _PdfArrivesMeanwhile(db_pool, content=b"not a pdf")

    await make_fetch_key_handler(db_pool, _setup(port, tmp_path))(retry)

    await _untouched_by_the_fetch(db_pool)


@pytest.mark.parametrize("way", ["retry", "correct"])
async def test_fetching_the_key_again_clears_the_taken_pdf(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path, way: str
) -> None:
    """R-S12: "Reintentar" and a corrected key ask the provider again."""
    invoice_id, _ = await _retrying(db_pool, tmp_path)
    await _owner_sends_a_pdf(db_pool)
    corrected = KeyText(KEY.ruc, KEY.tipo, KEY.serie, "41")
    async with db_pool.connection() as conn, conn.transaction():
        await set_state(conn, invoice_id, "MANUAL_REQUIRED", rule_id="BR-K05")
        if way == "retry":
            assert await retry_key_fetch(conn, invoice_id, "MANUAL_REQUIRED")
        else:
            await correct_key(conn, _message("fix"), invoice_id, corrected, TIMEZONE)
    async with db_pool.connection() as conn:
        job = await _job_of(conn, invoice_id)
    port = _port()

    await make_fetch_key_handler(db_pool, _setup(port, tmp_path))(job)

    assert len(port.calls) == 1


@pytest.mark.parametrize("way", ["corrected_key", "retry_button"])
async def test_a_refetch_the_sender_asked_for_is_announced_once(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], way: str
) -> None:
    """R-S12: a corrected key answers as "Reintentar" does, with one REPROCESS_STARTED."""
    invoice_id, _ = await _queued(db_pool)
    corrected = KeyText(KEY.ruc, KEY.tipo, KEY.serie, "41")
    async with db_pool.connection() as conn, conn.transaction():
        await set_state(conn, invoice_id, "MANUAL_REQUIRED", rule_id="BR-K03")
        if way == "corrected_key":
            await correct_key(conn, _message("fix"), invoice_id, corrected, TIMEZONE)
        else:
            assert await handle_key_press(conn, _message("press"), key_button_id(invoice_id, "retry"))

    async with db_pool.connection() as conn:
        texts = [text for _rule, text in await _replies(conn)]
    assert texts[1:] == [REPROCESS_STARTED.format(id=invoice_id)]


OTHER_KEY = KeyText("20000000001", "01", "E001", "41")


def _two_documents() -> FakeSunat:
    return FakeSunat({}, {KEY_TEXT: {"pdf": PDF}, "20000000001-01-E001-41": {"pdf": PDF}}, credits=None)


async def _fetch_new(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
    setup: KeyFetchSetup,
    external_id: str,
    key: KeyText = KEY,
    profile_id: str = PROFILE,
) -> int:
    """Send ``key`` as a new message, run its fetch job and return the invoice id."""
    async with db_pool.connection() as conn:
        msg = _message(external_id, profile_id)
        assert await store_inbound(conn, msg)
        started = await start_key_fetch(conn, msg, key, MAX_QUEUED, TIMEZONE)
        assert started.invoice_id is not None
        job = await _job_of(conn, started.invoice_id)
    await make_fetch_key_handler(db_pool, setup)(job)
    return started.invoice_id


async def _cancel(db_pool: AsyncConnectionPool[AsyncConnection[Any]], invoice_id: int) -> None:
    async with db_pool.connection() as conn:
        await set_state(conn, invoice_id, CANCELLED, rule_id="BR-S01")


async def _files_of(db_pool: AsyncConnectionPool[AsyncConnection[Any]], invoice_id: int) -> list[str]:
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT sha256 FROM files WHERE invoice_id = %s", (invoice_id,))
        return [str(row[0]) for row in await cur.fetchall()]


async def test_fetch_key_a_retyped_key_reuses_the_pdf_a_cancelled_invoice_paid(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-S11, E-D077: send, pay, cancel, send again: one port call and the new invoice has the file."""
    port = _port()
    setup = _setup(port, tmp_path)
    await _cancel(db_pool, await _fetch_new(db_pool, setup, "k1"))

    again = await _fetch_new(db_pool, setup, "k2")

    assert len(port.calls) == 1
    assert await _files_of(db_pool, again) == [hashlib.sha256(PDF).hexdigest()]
    assert _kept_pdf(tmp_path, again).read_bytes() == PDF


class _CancelledMeanwhile(FakeSunat):
    """A port during whose first purchase the invoice is cancelled."""

    def __init__(self, pool: AsyncConnectionPool[AsyncConnection[Any]]) -> None:
        super().__init__({}, {KEY_TEXT: {"pdf": PDF}}, credits=None)
        self._pool = pool

    async def fetch_document(self, key: DocKey, kinds: frozenset[str]) -> Fetched:
        if not self.calls:
            async with self._pool.connection() as conn:
                cur = await conn.execute("SELECT max(id) FROM invoices")
                row = await cur.fetchone()
            assert row is not None
            await _cancel(self._pool, int(row[0]))
        return await super().fetch_document(key, kinds)


async def test_fetch_key_a_cancel_during_the_purchase_still_pays_once(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-S12, E-D077: the PDF paid for a cancelled invoice serves the same key sent again."""
    port = _CancelledMeanwhile(db_pool)
    setup = _setup(port, tmp_path)
    first = await _fetch_new(db_pool, setup, "k1")
    assert await _files_of(db_pool, first) == []

    again = await _fetch_new(db_pool, setup, "k2")

    assert len(port.calls) == 1
    assert await _files_of(db_pool, again) == [hashlib.sha256(PDF).hexdigest()]


@pytest.mark.parametrize(
    ("key", "profile_id"),
    [(KEY, "key-other"), (OTHER_KEY, PROFILE)],
    ids=["another-profile", "another-key"],
)
async def test_fetch_key_never_reuses_another_profiles_or_keys_pdf(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path, key: KeyText, profile_id: str
) -> None:
    """R-S11: only the same profile's PDF of the same key is reused."""
    port = _two_documents()
    setup = _setup(port, tmp_path)
    await _cancel(db_pool, await _fetch_new(db_pool, setup, "k1"))

    again = await _fetch_new(db_pool, setup, "k2", key, profile_id)

    assert len(port.calls) == 2
    assert await _files_of(db_pool, again) == [hashlib.sha256(PDF).hexdigest()]


def _delete(kept: Path) -> None:
    kept.unlink()


def _link(kept: Path) -> None:
    target = kept.with_name("target")
    kept.rename(target)
    kept.symlink_to(target)


def _spoil(kept: Path) -> None:
    kept.write_bytes(b"not a pdf")


def _oversize(kept: Path) -> None:
    kept.write_bytes(PDF + b"x" * PDF_CAP)


@pytest.mark.parametrize(
    "damage", [_delete, _link, _spoil, _oversize], ids=["missing", "symlink", "not-a-pdf", "too-big"]
)
async def test_fetch_key_a_kept_file_that_cannot_be_used_is_bought_again(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path, damage: Callable[[Path], None]
) -> None:
    """E-D055: a missing or unreadable kept PDF is paid for again."""
    port = _port()
    setup = _setup(port, tmp_path)
    first = await _fetch_new(db_pool, setup, "k1")
    await _cancel(db_pool, first)
    damage(_kept_pdf(tmp_path, first))

    again = await _fetch_new(db_pool, setup, "k2")

    assert len(port.calls) == 2
    assert await _files_of(db_pool, again) == [hashlib.sha256(PDF).hexdigest()]


async def test_fetch_key_a_retyped_key_reuses_the_pdf_a_failed_invoice_paid(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-S11, E-D075: a FAILED invoice frees its key, and its paid PDF serves the next one."""
    port = _port()
    setup = _setup(port, tmp_path)
    first = await _fetch_new(db_pool, setup, "k1")
    async with db_pool.connection() as conn:
        await set_state(conn, first, FAILED, rule_id="BR-S03")

    again = await _fetch_new(db_pool, setup, "k2")

    assert again != first
    assert len(port.calls) == 1
    assert await _files_of(db_pool, again) == [hashlib.sha256(PDF).hexdigest()]


async def test_fetch_key_never_reuses_the_pdf_of_an_invoice_still_open(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-S11: only a cancelled or failed invoice's kept PDF is reused."""
    port = _two_documents()
    setup = _setup(port, tmp_path)
    still_open = await _fetch_new(db_pool, setup, "k1", OTHER_KEY)
    planted = _kept_pdf(tmp_path, still_open)
    planted.parent.mkdir(parents=True)
    planted.write_bytes(PDF)

    await _fetch_new(db_pool, setup, "k2")

    assert len(port.calls) == 2


class _EndsInAShutdown(FakeSunat):
    """Waits to be cancelled, then carries ``paid`` as the adapter does; with ``returns`` it ends first.

    With ``returns`` every worker thread is kept busy until ``free``, so the next write only queues.
    """

    def __init__(self, paid: tuple[DocFile, ...] = (), *, returns: bool = False) -> None:
        super().__init__({}, {KEY_TEXT: {"pdf": PDF}}, credits=None)
        self.reached = asyncio.Event()
        self.free = threading.Event()
        self._paid = paid
        self._returns = returns

    async def fetch_document(self, key: DocKey, kinds: frozenset[str]) -> Fetched:
        if self._returns:
            fetched = await super().fetch_document(key, kinds)
            for _ in range(32):  # the most threads a default executor has
                asyncio.get_running_loop().run_in_executor(None, self.free.wait, 5)
            self.reached.set()
            return fetched
        self.reached.set()
        try:
            return await asyncio.Future[Fetched]()
        except asyncio.CancelledError as err:
            vars(err)["paid_files"] = self._paid
            raise


async def _shut_down(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], port: _EndsInAShutdown, data_dir: Path, job: Job
) -> None:
    """Run the job and cancel it once the port is reached, as a shutdown does."""
    run = asyncio.create_task(make_fetch_key_handler(db_pool, _setup(port, data_dir))(job))
    async with asyncio.timeout(5):
        await port.reached.wait()
    run.cancel()
    with pytest.raises(asyncio.CancelledError):
        await run
    port.free.set()  # only now: a worker freed sooner could take the queued write before it is dropped


_PAID_FILE = DocFile("pdf", "paid.pdf", PDF, hashlib.sha256(PDF).hexdigest())


@pytest.mark.parametrize("returns", [False, True], ids=["mid-download", "write-queued"])
async def test_fetch_key_shut_down_keeps_the_paid_pdf_and_the_next_run_files_it(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path, returns: bool
) -> None:
    """R-S5, E-D055: a shutdown keeps what was paid for, and the next run does not buy it again."""
    invoice_id, job = await _queued(db_pool)

    await _shut_down(db_pool, _EndsInAShutdown((_PAID_FILE,), returns=returns), tmp_path, job)

    assert _kept_pdf(tmp_path, invoice_id).read_bytes() == PDF
    next_port = _port()
    await make_fetch_key_handler(db_pool, _setup(next_port, tmp_path))(job)
    assert next_port.calls == []
    async with db_pool.connection() as conn:
        assert [row[0] for row in await _files(conn)] == ["pdf"]


async def test_fetch_key_shut_down_with_nothing_paid_keeps_no_folder(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-S5, E-D055: a cancelled call that paid for nothing writes nothing."""
    invoice_id, job = await _queued(db_pool)

    await _shut_down(db_pool, _EndsInAShutdown(), tmp_path, job)

    assert not _kept_pdf(tmp_path, invoice_id).parent.exists()


async def test_a_corrected_key_held_elsewhere_queues_the_row_check(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-D30, BR-E04: an invoice with an early row, cancelled by a corrected key, is checked."""
    corrected = KeyText(KEY.ruc, KEY.tipo, KEY.serie, "41")
    async with db_pool.connection() as conn, conn.transaction():
        holder = await create_invoice(conn, PROFILE, "whatsapp")
        await claim_natural_key(conn, holder, f"{PROFILE}|{KEY.ruc}|{KEY.tipo}|{KEY.serie}|41")
        invoice_id = await create_invoice(conn, PROFILE, "whatsapp")
        await set_state(conn, invoice_id, "MANUAL_REQUIRED", rule_id="BR-K03")
        await set_pending_row(conn, invoice_id, ("key", "flow"))

        await correct_key(conn, _message("fix-held"), invoice_id, corrected, TIMEZONE)

        cur = await conn.execute("SELECT step FROM jobs WHERE invoice_id = %s", (invoice_id,))
        assert [step for (step,) in await cur.fetchall()] == ["file_pending"]
