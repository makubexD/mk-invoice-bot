"""Fetch by key end to end on both channels: webhook payload, intake, the queue and the fake SUNAT (R-S15)."""

from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
import pytest_asyncio
import yaml
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from invoicebot.channels.base import InboundMessage
from invoicebot.channels.profiles import ProfileIndex
from invoicebot.channels.telegram.parse import parse_update
from invoicebot.channels.whatsapp.parse import parse_webhook
from invoicebot.config.models import MediaMaxBytes, Profile
from invoicebot.pipeline.fetch_key import KEY_DATA, KeyFetchSetup, KeyRetry, make_fetch_key_handler
from invoicebot.pipeline.handlers import MEGABYTE
from invoicebot.pipeline.intake import handle_inbound
from invoicebot.pipeline.steps import EXTRACT_STEP, FETCH_KEY_STEP
from invoicebot.queue.jobs import Job, claim, complete
from invoicebot.rules.messages_es import KEY_GAVE_UP_LINE
from invoicebot.store.flow_b import load_flow_data, merge_flow_data
from invoicebot.sunat.credits import RecordingPort, credits_left
from invoicebot.sunat.fake import FakeSunat
from invoicebot.sunat.port import SunatNotFound, SunatUnavailable

pytestmark = pytest.mark.asyncio(loop_scope="session")

PROFILE = "key-flow-owner"
PHONE = "51900000009"
TELEGRAM_ID = 7009
TIMEZONE = "America/Lima"
MAX_QUEUED = 10
MEDIA_MAX_BYTES = MediaMaxBytes(image=MEGABYTE, pdf=MEGABYTE, xml=MEGABYTE, zip=MEGABYTE)
KEY_MESSAGE = "20000000001 E001 40"
KEY_TEXT = "20000000001-01-E001-40"
PDF = (
    "%PDF-1.4\n1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n"
    "2 0 obj << /Type /Pages /Kids [3 0 R] /Count 1 >> endobj\n"
    "3 0 obj << /Type /Page /Parent 2 0 R /Contents 4 0 R >> endobj\n"
    "4 0 obj << /Length 44 >> stream\nBT /F1 12 Tf 20 20 Td (FACTURA E001-40) Tj ET\nendstream endobj\n"
    "trailer << /Root 1 0 R >>\n%%EOF\n"
)
PROFILES = {
    PROFILE: Profile(name="Owner", legal_name="Owner", whatsapp=PHONE, telegram_user_id=TELEGRAM_ID, flows=[])
}


def _whatsapp_text(text: str) -> InboundMessage:
    """Return the canonical message of a WhatsApp text webhook."""
    raw = {
        "id": f"wamid.{uuid4().hex}",
        "from": PHONE,
        "type": "text",
        "timestamp": str(int(datetime.now(UTC).timestamp())),
        "text": {"body": text},
    }
    payload = {"entry": [{"changes": [{"field": "messages", "value": {"messages": [raw]}}]}]}
    [message] = parse_webhook(
        payload,
        ProfileIndex(PROFILES),
        owner_profile=PROFILE,
        admin_profiles=frozenset(),
        sender_hash_key="test-key",
    ).messages
    return message


def _telegram_text(text: str) -> InboundMessage:
    """Return the canonical message of a Telegram text update."""
    number = uuid4().int % 1_000_000_000
    payload = {
        "update_id": number,
        "message": {
            "message_id": number,
            "from": {"id": TELEGRAM_ID},
            "chat": {"id": TELEGRAM_ID, "type": "private"},
            "date": int(datetime.now(UTC).timestamp()),
            "text": text,
        },
    }
    [message] = parse_update(
        payload,
        ProfileIndex(PROFILES),
        owner_profile=PROFILE,
        admin_profiles=frozenset(),
        sender_hash_key="test-key",
        now=datetime.now(UTC),
    ).messages
    return message


@dataclass(frozen=True)
class Flow:
    """One channel's way into the bot, with the fake SUNAT and the queue behind it."""

    pool: AsyncConnectionPool[AsyncConnection[Any]]
    channel: str
    parse: Callable[[str], InboundMessage]
    fake: FakeSunat
    port: RecordingPort
    data_dir: Path

    async def send_key(self) -> None:
        """Send the typed key through the channel's parser and intake."""
        async with self.pool.connection() as conn, conn.transaction():
            await handle_inbound(
                conn,
                self.parse(KEY_MESSAGE),
                max_queued_per_sender=MAX_QUEUED,
                media_max_bytes=MEDIA_MAX_BYTES,
                timezone=TIMEZONE,
            )

    async def run_fetch_job(self) -> None:
        """Claim the ``fetch_key`` job as the worker does, run it and complete it."""
        setup = KeyFetchSetup(self.port, self.data_dir, MEDIA_MAX_BYTES, KeyRetry(), TIMEZONE)
        async with self.pool.connection() as conn:
            job = await claim(conn, "test-worker", 60, on_dead=_never_dead)
        assert job is not None
        assert job.step == FETCH_KEY_STEP
        await make_fetch_key_handler(self.pool, setup)(job)
        await self.port.settle()
        await self._complete(job)

    async def _complete(self, job: Job) -> None:
        async with self.pool.connection() as conn:
            assert await complete(conn, job)

    async def replies(self) -> list[tuple[str, str]]:
        """Return ``(rule id, text)`` of the answers sent back on this channel, oldest first."""
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "SELECT payload_json->>'rule_id', payload_json->>'text' FROM outbox "
                'WHERE "to" = %s AND channel = %s ORDER BY id',
                (PROFILE, self.channel),
            )
            return [(str(rule), str(text)) for rule, text in await cur.fetchall()]

    async def column(self, query: str) -> list[Any]:
        """Return the first column of every row of ``query``."""
        async with self.pool.connection() as conn:
            cur = await conn.execute(query)
            return [row[0] for row in await cur.fetchall()]

    async def credits(self) -> int | None:
        """Return the recorded Perunio credits, or None when no download was recorded."""
        async with self.pool.connection() as conn:
            stored = await credits_left(conn)
        return None if stored is None else stored[0]


async def _never_dead(conn: AsyncConnection[Any], invoice_id: int, step: str) -> None:
    raise AssertionError(f"job {step} of invoice {invoice_id} was parked")


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def clean_tables(db_pool: AsyncConnectionPool[AsyncConnection[Any]]) -> AsyncIterator[None]:
    """Start each test with no invoices, jobs, messages or Perunio state."""
    async with db_pool.connection() as conn:
        for table in ("jobs", "outbox", "messages", "files", "invoice_gaps", "invoices"):
            await conn.execute(f"DELETE FROM {table}")  # noqa: S608 - fixed names from this file
        await conn.execute("DELETE FROM kv WHERE key LIKE 'perunio.%'")
    yield


@pytest.fixture(params=[("whatsapp", _whatsapp_text), ("telegram", _telegram_text)], ids=lambda p: p[0])
def flow(
    request: pytest.FixtureRequest,
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
    tmp_path: Path,
) -> Flow:
    """Build the flow of one channel over a fake SUNAT loaded from YAML."""
    channel, parse = request.param
    fixture = tmp_path / "sunat.yaml"
    fixture.write_text(
        yaml.safe_dump({"credits": 100, "documents": [{"key": KEY_TEXT, "pdf": PDF}]}), encoding="utf-8"
    )
    fake = FakeSunat.from_yaml(fixture)
    return Flow(db_pool, channel, parse, fake, RecordingPort(fake, db_pool), tmp_path / "data")


async def test_a_found_document_is_stored_and_read(flow: Flow) -> None:
    """R-S15, R-S11: BR-K01, the PDF filed, an extract job and one credit recorded."""
    await flow.send_key()
    await flow.run_fetch_job()

    assert [rule for rule, _ in await flow.replies()] == ["BR-K01"]
    assert await flow.column("SELECT kind FROM files") == ["pdf"]
    assert await flow.column("SELECT step FROM jobs") == [EXTRACT_STEP]
    assert await flow.credits() == 99


async def test_a_document_sunat_does_not_have_asks_about_the_key(flow: Flow) -> None:
    """R-S15, BR-K03: BR-K01 then BR-K03, no file and no further job."""
    flow.fake.fail(KEY_TEXT, SunatNotFound())

    await flow.send_key()
    await flow.run_fetch_job()

    assert [rule for rule, _ in await flow.replies()] == ["BR-K01", "BR-K03"]
    assert await flow.column("SELECT kind FROM files") == []
    assert await flow.column("SELECT step FROM jobs") == []
    assert await flow.credits() is None


async def test_an_unavailable_provider_is_asked_again_and_then_delivers(flow: Flow) -> None:
    """R-S15, BR-K04: told once, and the retry files the PDF for one credit."""
    flow.fake.fail(KEY_TEXT, SunatUnavailable(None))
    await flow.send_key()
    await flow.run_fetch_job()
    await _make_due(flow)
    await flow.run_fetch_job()
    flow.fake.clear(KEY_TEXT)
    await _make_due(flow)

    await flow.run_fetch_job()

    assert [rule for rule, _ in await flow.replies()] == ["BR-K01", "BR-K04"]
    assert await flow.column("SELECT kind FROM files") == ["pdf"]
    assert await flow.column("SELECT step FROM jobs") == [EXTRACT_STEP]
    assert await flow.credits() == 99


async def test_an_unavailable_provider_past_the_deadline_gives_up(flow: Flow) -> None:
    """R-S15, BR-K05: BR-K04 then BR-K05 with the gave-up line, and no further job."""
    flow.fake.fail(KEY_TEXT, SunatUnavailable(None))
    await flow.send_key()
    await flow.run_fetch_job()
    async with flow.pool.connection() as conn:
        [(invoice_id,)] = await (await conn.execute("SELECT id FROM invoices")).fetchall()
        entry = (await load_flow_data(conn, invoice_id))[KEY_DATA]
        past = "2000-01-01T18:00:00-05:00"
        await merge_flow_data(conn, invoice_id, {KEY_DATA: {**entry, "retry_until": past}})
    await _make_due(flow)

    await flow.run_fetch_job()

    replies = await flow.replies()
    assert [rule for rule, _ in replies] == ["BR-K01", "BR-K04", "BR-K05"]
    assert KEY_GAVE_UP_LINE.split("{")[0] in replies[-1][1]
    assert await flow.column("SELECT step FROM jobs") == []


async def test_the_same_key_twice_is_a_duplicate(flow: Flow) -> None:
    """R-S15, BR-E04: the second message names the first invoice and creates nothing."""
    await flow.send_key()
    await flow.send_key()

    assert [rule for rule, _ in await flow.replies()] == ["BR-K01", "BR-E04"]
    assert len(await flow.column("SELECT id FROM invoices")) == 1
    assert await flow.column("SELECT step FROM jobs") == [FETCH_KEY_STEP]


async def _make_due(flow: Flow) -> None:
    """Move the clock to the queued retry by making its job runnable now."""
    async with flow.pool.connection() as conn:
        await conn.execute("UPDATE jobs SET run_after = now() WHERE step = %s", (FETCH_KEY_STEP,))
