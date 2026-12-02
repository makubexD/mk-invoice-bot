"""Integration tests for the Perunio admin notices and their buttons (R-S13, BR-F24..BR-F28)."""

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from invoicebot.channels.base import InboundMessage
from invoicebot.config.models import MediaMaxBytes, Profile
from invoicebot.pipeline.fetch_key import KEY_DATA, start_key_fetch
from invoicebot.pipeline.intake import IntakeRoles, handle_inbound
from invoicebot.pipeline.perunio_admin import (
    ACTION_PROBE,
    ACTION_RECHARGED,
    handle_perunio_press,
    perunio_button_id,
    queue_perunio_notice,
)
from invoicebot.states import MANUAL_REQUIRED, RECEIVED
from invoicebot.store.flow_b import load_flow_data, merge_flow_data
from invoicebot.store.invoices import set_state
from invoicebot.store.messages import store_inbound
from invoicebot.sunat.credits import RecordingPort
from invoicebot.sunat.fake import FakeSunat
from invoicebot.sunat.key_text import KeyText
from invoicebot.sunat.perunio_state import PerunioEvent, PerunioNotices, skip, skipped
from invoicebot.sunat.port import DocKey, SunatBlocked, doc_key_text

pytestmark = pytest.mark.asyncio(loop_scope="session")

FIXTURE = Path(__file__).parent.parent / "fixtures" / "sunat_fake.yaml"
SENDER = "key-owner"
ADMIN = "admin-one"
OTHER_ADMIN = "admin-two"
NOBODY = "plain-user"
ADMINS = frozenset({ADMIN, OTHER_ADMIN})
PROFILES = {
    SENDER: Profile(
        name="Owner", legal_name="Owner", whatsapp="51900000001", preferred_channel="whatsapp", flows=[]
    ),
    ADMIN: Profile(
        name="A", legal_name="A", whatsapp="51900000002", preferred_channel="whatsapp", flows=[], admin=True
    ),
    OTHER_ADMIN: Profile(
        name="B", legal_name="B", telegram_user_id=7, preferred_channel="telegram", flows=[], admin=True
    ),
    NOBODY: Profile(name="C", legal_name="C", whatsapp="51900000003", flows=[]),
}
KEY = KeyText("20000000001", "01", "E001", "40")
DOC_KEY = DocKey("20000000001", "01", "E001", 40, "recibido")
MAX_QUEUED = 10
TIMEZONE = "America/Lima"


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def clean_tables(db_pool: AsyncConnectionPool[AsyncConnection[Any]]) -> AsyncIterator[None]:
    """Start each test with no invoices, jobs, outbox rows or Perunio flag."""
    async with db_pool.connection() as conn:
        for table in ("jobs", "outbox", "messages", "files", "invoice_gaps", "invoices"):
            await conn.execute(f"DELETE FROM {table}")  # noqa: S608 - fixed names from this file
        await conn.execute("DELETE FROM kv WHERE key LIKE 'perunio.%'")
    yield


def _press(button: str, profile_id: str = ADMIN, external_id: str = "p1") -> InboundMessage:
    return InboundMessage(
        channel="whatsapp",
        external_id=external_id,
        profile_id=profile_id,
        sender_role="owner",
        text="",
        received_at=datetime.now(UTC),
        button_id=button,
    )


async def _blocked_key_invoice(conn: AsyncConnection[Any], external_id: str = "k1") -> int:
    """Create a key invoice that stopped on a quota block, as the fetch leaves it."""
    msg = InboundMessage(
        channel="whatsapp",
        external_id=external_id,
        profile_id=SENDER,
        sender_role="owner",
        text="20000000001 E001 40",
        received_at=datetime.now(UTC),
    )
    assert await store_inbound(conn, msg)
    started = await start_key_fetch(conn, msg, KEY, MAX_QUEUED, TIMEZONE)
    assert started.invoice_id is not None
    await conn.execute("DELETE FROM jobs")
    await set_state(conn, started.invoice_id, MANUAL_REQUIRED, rule_id="BR-K05", expected=RECEIVED)
    entry = (await load_flow_data(conn, started.invoice_id))[KEY_DATA]
    await merge_flow_data(conn, started.invoice_id, {KEY_DATA: {**entry, "blocked": "quota"}})
    await conn.execute("DELETE FROM outbox")
    return started.invoice_id


async def _outbox(conn: AsyncConnection[Any]) -> list[tuple[str, str, str | None]]:
    """Return ``(to, rule id, first button id)`` of every queued message, oldest first."""
    cur = await conn.execute(
        "SELECT \"to\", payload_json->>'rule_id', payload_json->'buttons'->0->>'id' FROM outbox ORDER BY id"
    )
    return [(str(to), str(rule), button) for to, rule, button in await cur.fetchall()]


@pytest.mark.parametrize(
    ("event", "rule", "button", "fragment"),
    [
        (PerunioEvent("low_credits", 12, 20), "BR-F24", None, "quedan 12 créditos (aviso bajo 20)"),
        (PerunioEvent("quota"), "BR-F25", perunio_button_id(ACTION_RECHARGED), "sin créditos"),
        (PerunioEvent("auth"), "BR-F26", perunio_button_id(ACTION_PROBE), "rechazó la clave"),
        (PerunioEvent("changed"), "BR-F27", perunio_button_id(ACTION_PROBE), "respuesta de Perunio cambió"),
    ],
)
async def test_each_event_goes_to_every_admin_with_its_button(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
    event: PerunioEvent,
    rule: str,
    button: str | None,
    fragment: str,
) -> None:
    """R-S13: each event kind sends its text and button to every admin, and to no one else."""
    async with db_pool.connection() as conn:
        await queue_perunio_notice(conn, event, profiles=PROFILES)

        assert await _outbox(conn) == [(ADMIN, rule, button), (OTHER_ADMIN, rule, button)]
        cur = await conn.execute("SELECT payload_json->>'text' FROM outbox LIMIT 1")
        row = await cur.fetchone()
        assert row is not None
        assert fragment in row[0]


async def test_an_admin_probe_retries_the_newest_blocked_key_invoice(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-F28: the flag is cleared, the blocked invoice is RECEIVED with a job, and the answer names it."""
    async with db_pool.connection() as conn:
        older = await _blocked_key_invoice(conn, "k1")
        await conn.execute("UPDATE invoices SET natural_key = NULL")
        newest = await _blocked_key_invoice(conn, "k2")
        await skip(conn, "auth")

        assert await handle_perunio_press(conn, _press(perunio_button_id(ACTION_PROBE)), "s:probe", ADMINS)

        assert await skipped(conn) is None
        cur = await conn.execute("SELECT id, state FROM invoices ORDER BY id")
        assert await cur.fetchall() == [(older, MANUAL_REQUIRED), (newest, RECEIVED)]
        cur = await conn.execute("SELECT invoice_id FROM jobs")
        assert await cur.fetchall() == [(newest,)]
        cur = await conn.execute("SELECT payload_json->>'rule_id', payload_json->>'text' FROM outbox")
        [(rule, text)] = await cur.fetchall()
        assert rule == "BR-F28"
        assert f"#{newest}" in text


async def test_an_admin_probe_with_nothing_waiting_only_clears_the_flag(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-F28_none: no blocked key invoice, so the flag is cleared and the next search tests it."""
    async with db_pool.connection() as conn:
        await skip(conn, "quota")

        assert await handle_perunio_press(conn, _press("s:recharged"), "s:recharged", ADMINS)

        assert await skipped(conn) is None
        assert await _outbox(conn) == [(ADMIN, "BR-F28_none", None)]


async def test_a_non_admin_press_changes_nothing_and_gets_no_answer(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-S13: the flag stays, the invoice stays parked and nothing is queued."""
    async with db_pool.connection() as conn:
        invoice_id = await _blocked_key_invoice(conn)
        await skip(conn, "quota")

        assert not await handle_perunio_press(conn, _press("s:probe", NOBODY), "s:probe", ADMINS)

        assert await skipped(conn) == "quota"
        cur = await conn.execute("SELECT state FROM invoices WHERE id = %s", (invoice_id,))
        assert await cur.fetchall() == [(MANUAL_REQUIRED,)]
        assert await _outbox(conn) == []


async def test_intake_routes_an_s_press_to_the_admin_handler(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-S13: a stored ``s:probe`` press reaches the handler with the roles' admins."""
    async with db_pool.connection() as conn:
        await skip(conn, "auth")
        msg = _press("s:probe")

        result = await handle_inbound(
            conn,
            msg,
            max_queued_per_sender=MAX_QUEUED,
            media_max_bytes=MediaMaxBytes(image=1_000_000, pdf=1_000_000, xml=1_000_000, zip=1_000_000),
            timezone=TIMEZONE,
            roles=IntakeRoles(reprocess_min_interval_s=0, admins=ADMINS),
        )

        assert result.status == "stored"
        assert await skipped(conn) is None
        assert await _outbox(conn) == [(ADMIN, "BR-F28_none", None)]


async def test_two_blocked_calls_send_one_quota_notice_per_admin(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-S13, BR-F25: two quota blocks set the flag once, so each admin gets one notice."""

    async def notify(conn: AsyncConnection[Any], event: PerunioEvent) -> None:
        await queue_perunio_notice(conn, event, profiles=PROFILES)

    fake = FakeSunat.from_yaml(FIXTURE)
    fake.fail(doc_key_text(DOC_KEY), SunatBlocked("quota"))
    port = RecordingPort(fake, db_pool, PerunioNotices(notify))

    for _ in range(2):
        with pytest.raises(SunatBlocked):
            await port.fetch_document(DOC_KEY, frozenset({"pdf"}))
    await port.settle()

    async with db_pool.connection() as conn:
        assert await _outbox(conn) == [
            (ADMIN, "BR-F25", perunio_button_id(ACTION_RECHARGED)),
            (OTHER_ADMIN, "BR-F25", perunio_button_id(ACTION_RECHARGED)),
        ]
