"""Integration tests for starting an invoice from a typed key (R-S10, BR-K01, BR-E04, BR-S01)."""

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from invoicebot.channels.base import InboundMessage
from invoicebot.extract.fields import Field, Reading
from invoicebot.pipeline.fetch_key import KeyStart, key_of, start_key_fetch
from invoicebot.pipeline.route import natural_key
from invoicebot.pipeline.steps import FETCH_KEY_STEP
from invoicebot.store.invoices import CANCELLED, create_invoice, load_reading, save_reading, set_state
from invoicebot.store.messages import store_inbound
from invoicebot.sunat.key_text import KeyText

pytestmark = pytest.mark.asyncio(loop_scope="session")

PROFILE = "key-owner"
TIMEZONE = "America/Lima"
KEY = KeyText("20000000001", "01", "E001", "40")
MAX_QUEUED = 10


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def clean_tables(db_pool: AsyncConnectionPool[AsyncConnection[Any]]) -> AsyncIterator[None]:
    """Start each test with no invoices, jobs or outbox rows."""
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM jobs")
        await conn.execute("DELETE FROM outbox")
        await conn.execute("DELETE FROM messages")
        await conn.execute("DELETE FROM invoices")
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
    """BR-S01: with max_queued active jobs nothing is created."""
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
