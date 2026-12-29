"""Integration tests for intake: storage, edits, queueing, back-pressure and rollback.

Covers R-1.1, R-1.6, R-1.8, R-1.10, R-3.5, BR-S01 and BR-E01 against real Postgres.
"""

import asyncio
import itertools
from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

import httpx
import pytest
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from invoicebot.channels.base import Attachment, AttachmentKind, ChannelName, InboundMessage
from invoicebot.channels.buttons import button_id
from invoicebot.config.loader import load_config
from invoicebot.config.models import Config, MediaMaxBytes, RoutingRule, StoreDirectory
from invoicebot.extract.fields import Field, Reading
from invoicebot.fetchers.base import FetchReason
from invoicebot.net.guard import Resolver
from invoicebot.pipeline.bare_pdf import settle_unreadable
from invoicebot.pipeline.edits import error_text, parse_field
from invoicebot.pipeline.extract import ROUTE_STEP
from invoicebot.pipeline.handlers import MEGABYTE
from invoicebot.pipeline.intake import NO_ROLES, IntakeResult, IntakeRoles, handle_inbound
from invoicebot.pipeline.outgoing import Addressee, queue_message
from invoicebot.pipeline.route import make_route_handler
from invoicebot.pipeline.steps import ATTACH_STEP, DOWNLOAD_STEP
from invoicebot.pipeline.teach import TeachSetup
from invoicebot.pipeline.validate import VALIDATE_STEP, make_validate_handler
from invoicebot.queue.jobs import Job, claim
from invoicebot.routing.router import compile_rules
from invoicebot.rules.messages_es import (
    BUTTON_CANCEL,
    BUTTON_EDIT,
    EDIT_INVALID,
    EDIT_LATE,
    MESSAGES,
    UNKNOWN_ISSUER,
    state_desc,
)
from invoicebot.states import StateMoved
from invoicebot.store import captchas, learned_links, portal_candidates, taught_links
from invoicebot.store.fetch_attempts import list_attempts, record_attempt
from invoicebot.store.flow_b import merge_flow_data
from invoicebot.store.invoices import (
    FileRecord,
    add_file,
    create_invoice,
    get_state,
    lock_invoice,
    mark_editing,
    save_reading,
    set_state,
)
from invoicebot.store.learned_links import REJECTED
from invoicebot.store.messages import link_message_to_invoice, store_inbound

pytestmark = pytest.mark.asyncio(loop_scope="session")

MAX_QUEUED = 10
MEDIA_MAX_BYTES = MediaMaxBytes(image=10 * MEGABYTE, pdf=10 * MEGABYTE, xml=MEGABYTE, zip=10 * MEGABYTE)
MEDIA_MAX_BYTES_7 = MediaMaxBytes(image=7 * MEGABYTE, pdf=7 * MEGABYTE, xml=MEGABYTE, zip=10 * MEGABYTE)
#: The owner's timezone, for the dates a command prints (S11.4).
TIMEZONE = "America/Lima"
LEASE_S = 60
EXAMPLE = Path(__file__).resolve().parents[2] / "config" / "example.yaml"
# From tests/synthetic_rucs.txt; 20000000002 fails its check digit.
OWNER_RUC = "20000000001"
BAD_RUC = "20000000002"
WORK_RUC = "51900000000"
WORK_FLOW = "work_microsoft"
DNI_BUYER = "40000001"
FULL_PROFILE = "yo"


async def _ignore_dead(conn: AsyncConnection[Any], invoice_id: int, step: str, error: str) -> None:
    """An ``on_dead`` that does nothing: no job here dies."""


#: One unique numero per reading, so no test claims another's natural key (D93).
_NEXT_NUMERO = itertools.count(40000)
#: One unique issuer RUC per taught-link test, so no test sees another's taught_links row.
_NEXT_ISSUER_RUC = itertools.count(20000000100)
#: A public address the fake resolver answers, so a taught URL passes the request guard.
PUBLIC_ADDRESS = "93.184.216.34"
#: A public https URL with no query string, so it is never parsed as an edit or override.
GOOD_URL = "https://portal.example.pe/consulta"


class FakeResolver(Resolver):
    """A ``Resolver`` that answers the public address, whatever the host is."""

    async def resolve(self, host: str) -> list[str]:
        """Return the fixed public address."""
        return [PUBLIC_ADDRESS]


class _Rollback(Exception):
    """Test-local failure that makes the caller roll its transaction back."""


def _profile() -> str:
    """Return a profile id no other test uses, so tests cannot interfere."""
    return f"profile-{uuid4().hex}"


def _external_id() -> str:
    """Return a channel message id no other test uses."""
    return f"ext-{uuid4().hex}"


def _photo() -> Attachment:
    """Return a photo attachment with a unique media reference."""
    return Attachment(kind="photo", media_ref=f"ref-{uuid4().hex}", mime="image/jpeg", size=1024)


def _message(
    profile_id: str,
    *,
    external_id: str,
    channel: ChannelName = "whatsapp",
    text: str = "",
    attachments: list[Attachment] | None = None,
    reply_to_external_id: str | None = None,
) -> InboundMessage:
    """Build a canonical inbound message for profile_id."""
    return InboundMessage(
        channel=channel,
        external_id=external_id,
        profile_id=profile_id,
        sender_role="owner",
        text=text,
        attachments=[] if attachments is None else attachments,
        reply_to_external_id=reply_to_external_id,
        received_at=datetime.now(UTC),
    )


def _upload(kind: AttachmentKind = "xml") -> Attachment:
    """Return a pdf or xml upload attachment with a unique media reference."""
    mime = "application/xml" if kind == "xml" else "application/pdf"
    return Attachment(kind=kind, media_ref=f"ref-{uuid4().hex}", mime=mime, size=2048)


def _press(invoice_id: int, action: str, profile_id: str) -> InboundMessage:
    """Build a canonical button press for the invoice."""
    return InboundMessage(
        channel="whatsapp",
        external_id=_external_id(),
        profile_id=profile_id,
        sender_role="owner",
        button_id=button_id(invoice_id, action),
        received_at=datetime.now(UTC),
    )


async def _today(pool: AsyncConnectionPool[AsyncConnection[Any]]) -> date:
    """Return today in Lima from the database clock, as the route handler sees it."""
    async with pool.connection() as conn:
        cur = await conn.execute("SELECT (now() AT TIME ZONE 'America/Lima')::date")
        row = await cur.fetchone()
    assert row is not None
    return cast(date, row[0])


def _reading(
    fecha: date, *, buyer: str = WORK_RUC, buyer_type: str = "6", issuer: str = OWNER_RUC
) -> Reading:
    """Build a complete reading for one invoice, with its own numero (D93)."""
    return Reading(
        fields={
            "ruc_emisor": Field(issuer, "qr", 1.0),
            "tipo": Field("01", "qr", 1.0),
            "serie": Field("F001", "qr", 1.0),
            "numero": Field(str(next(_NEXT_NUMERO)), "qr", 1.0),
            "igv": Field("7.61", "qr", 1.0),
            "total": Field("49.90", "qr", 1.0),
            "fecha_emision": Field(fecha.isoformat(), "qr", 1.0),
            "tipo_doc_adq": Field(buyer_type, "qr", 1.0),
            "num_doc_adq": Field(buyer, "qr", 1.0),
        },
        document_url=None,
    )


def _partial_reading(fecha: date) -> Reading:
    """Build a reading missing its date and total, as a partial OCR read leaves it (D188)."""
    reading = _reading(fecha)
    return Reading(
        fields={
            name: field for name, field in reading.fields.items() if name not in {"fecha_emision", "total"}
        },
        document_url=None,
    )


async def _invoice_in(
    pool: AsyncConnectionPool[AsyncConnection[Any]],
    profile_id: str,
    state: str,
    reading: Reading | None,
    *,
    rule_id: str | None = None,
    answers: dict[str, Any] | None = None,
) -> int:
    """Create an invoice in ``state`` with ``reading`` and stored answers."""
    async with pool.connection() as conn, conn.transaction():
        invoice_id = await create_invoice(conn, profile_id, "whatsapp")
        if reading is not None:
            await save_reading(conn, invoice_id, reading)
        if answers:
            await merge_flow_data(conn, invoice_id, {"answers": answers})
        await set_state(conn, invoice_id, state, rule_id=rule_id)
    return invoice_id


async def _park(
    pool: AsyncConnectionPool[AsyncConnection[Any]],
    invoice_id: int,
    waiting_state: str,
    waiting_rule_id: str,
) -> None:
    """Move the invoice to PENDING_USER, storing the state and rule it waited in (D94)."""
    async with pool.connection() as conn, conn.transaction():
        await set_state(conn, invoice_id, "PENDING_USER", rule_id="BR-S08")
        await conn.execute(
            "UPDATE invoices SET waiting_state = %s, waiting_rule_id = %s WHERE id = %s",
            (waiting_state, waiting_rule_id, invoice_id),
        )


async def _waiting_row(conn: AsyncConnection[Any], invoice_id: int) -> tuple[str | None, str | None]:
    """Return the invoice's ``(waiting_state, waiting_rule_id)``."""
    cur = await conn.execute(
        "SELECT waiting_state, waiting_rule_id FROM invoices WHERE id = %s",
        (invoice_id,),
    )
    row = await cur.fetchone()
    assert row is not None
    return row[0], row[1]


def _config(profile_id: str) -> Config:
    """Return the example config with ``profile_id`` as the full profile and both buyer rules."""
    cfg = load_config(EXAMPLE)
    routing = cfg.routing.model_copy(
        update={
            "rules": [
                RoutingRule(id="BR-R01", when={"num_doc_adq": [OWNER_RUC]}, flow="personal_google"),
                RoutingRule(id="BR-R02", when={"num_doc_adq": [WORK_RUC]}, flow=WORK_FLOW),
            ]
        }
    )
    return cfg.model_copy(update={"profiles": {profile_id: cfg.profiles[FULL_PROFILE]}, "routing": routing})


async def _run_route(pool: AsyncConnectionPool[AsyncConnection[Any]], cfg: Config, invoice_id: int) -> None:
    """Run the route and validate (SUNAT off) handlers on ``invoice_id``, as the queue would (D95, D124)."""
    async with pool.connection() as conn:
        cur = await conn.execute(
            "SELECT max(id) FROM jobs WHERE invoice_id = %s AND step = %s", (invoice_id, ROUTE_STEP)
        )
        row = await cur.fetchone()
    job_id = 1 if row is None or row[0] is None else int(row[0])
    job = Job(
        id=job_id,
        invoice_id=invoice_id,
        step=ROUTE_STEP,
        attempts=0,
        crashes=0,
        lease_until=datetime.now(UTC),
    )
    handler = make_route_handler(pool, cfg, StoreDirectory(stores={}, portals={}), compile_rules(cfg.routing))
    await handler(job)
    async with httpx.AsyncClient() as http:
        validate = make_validate_handler(pool, http, None, cfg)
        await validate(
            Job(
                id=job_id,
                invoice_id=invoice_id,
                step=VALIDATE_STEP,
                attempts=0,
                crashes=0,
                lease_until=datetime.now(UTC),
            )
        )


async def _state_rule(conn: AsyncConnection[Any], invoice_id: int) -> tuple[str, str | None]:
    """Return ``(state, rule_id)`` of an invoice."""
    cur = await conn.execute("SELECT state, rule_id FROM invoices WHERE id = %s", (invoice_id,))
    row = await cur.fetchone()
    assert row is not None
    return str(row[0]), None if row[1] is None else str(row[1])


async def _jobs(conn: AsyncConnection[Any], invoice_id: int) -> list[str]:
    """Return the steps of the invoice's queued jobs, in insertion order."""
    cur = await conn.execute("SELECT step FROM jobs WHERE invoice_id = %s ORDER BY id", (invoice_id,))
    return [str(step) for (step,) in await cur.fetchall()]


async def _replies(conn: AsyncConnection[Any], profile_id: str) -> list[tuple[str, str | None]]:
    """Return the outbox's ``(text, rule_id)`` rows for ``profile_id``, oldest first."""
    cur = await conn.execute(
        """
        SELECT payload_json->>'text', payload_json->>'rule_id'
        FROM outbox
        WHERE "to" = %s
        ORDER BY id
        """,
        (profile_id,),
    )
    rows = await cur.fetchall()
    return [(str(text), rule_id) for text, rule_id in rows]


async def _reply_buttons(conn: AsyncConnection[Any], profile_id: str) -> list[list[dict[str, str]]]:
    """Return the outbox rows' buttons for ``profile_id``, oldest first."""
    cur = await conn.execute(
        """
        SELECT payload_json->'buttons'
        FROM outbox
        WHERE "to" = %s
        ORDER BY id
        """,
        (profile_id,),
    )
    return [cast(list[dict[str, str]], buttons) for (buttons,) in await cur.fetchall()]


def _teach_roles(profile_id: str) -> IntakeRoles:
    """Return intake roles whose teach setup knows the sender and one admin."""
    cfg = load_config(EXAMPLE)
    profiles = {
        "yo": cfg.profiles["yo"],
        profile_id: cfg.profiles["asistente"],
    }
    return IntakeRoles(
        reprocess_min_interval_s=0,
        teach=TeachSetup(profiles=profiles, owner_profile="yo", resolver=FakeResolver()),
    )


async def _queue_br_f02(
    conn: AsyncConnection[Any], profile_id: str, invoice_id: int, ruc_emisor: str
) -> None:
    """Queue BR-F02 for the invoice's sender, as the fetch pipeline does (BR-F02)."""
    text = MESSAGES["BR-F02"].format(razon_social="Tienda Example", ruc_emisor=ruc_emisor)
    await queue_message(
        conn, Addressee("whatsapp", profile_id), text, invoice_id=invoice_id, rule_id="BR-F02"
    )


async def _queue_br_f15(conn: AsyncConnection[Any], profile_id: str, invoice_id: int) -> None:
    """Queue BR-F15 for the invoice's sender, as [✏️ Corregir] does (BR-F15, D192)."""
    text = MESSAGES["BR-F15"].format(razon_social="Tienda Example")
    await queue_message(
        conn, Addressee("whatsapp", profile_id), text, invoice_id=invoice_id, rule_id="BR-F15"
    )


def _issuer() -> str:
    """Return a synthetic issuer RUC no other test uses."""
    return str(next(_NEXT_ISSUER_RUC))


async def _fields_json(conn: AsyncConnection[Any], invoice_id: int) -> str:
    """Return the invoice's stored reading as text, for an unchanged comparison."""
    cur = await conn.execute("SELECT fields_json::text FROM invoices WHERE id = %s", (invoice_id,))
    row = await cur.fetchone()
    assert row is not None
    assert row[0] is not None
    return str(row[0])


async def _flow_data(conn: AsyncConnection[Any], invoice_id: int) -> dict[str, Any]:
    """Return the invoice's flow data."""
    cur = await conn.execute("SELECT flow_data_json FROM invoices WHERE id = %s", (invoice_id,))
    row = await cur.fetchone()
    assert row is not None
    return cast(dict[str, Any], row[0])


async def _field(conn: AsyncConnection[Any], invoice_id: int, name: str) -> tuple[str | None, str | None]:
    """Return ``(value, source)`` of one stored reading field."""
    cur = await conn.execute(
        """
        SELECT fields_json->'fields'->%s->>'value', fields_json->'fields'->%s->>'source'
        FROM invoices
        WHERE id = %s
        """,
        (name, name, invoice_id),
    )
    row = await cur.fetchone()
    assert row is not None
    return row[0], row[1]


async def _counts(conn: AsyncConnection[Any], profile_id: str) -> tuple[int, int, int, int]:
    """Return (messages, invoices, jobs, outbox rows) owned by profile_id."""
    cur = await conn.execute("SELECT count(*) FROM messages WHERE profile_id = %s", (profile_id,))
    row = await cur.fetchone()
    assert row is not None
    messages = int(row[0])
    cur = await conn.execute("SELECT count(*) FROM invoices WHERE profile_id = %s", (profile_id,))
    row = await cur.fetchone()
    assert row is not None
    invoices = int(row[0])
    cur = await conn.execute(
        """
        SELECT count(*)
        FROM jobs AS j
        JOIN invoices AS i ON i.id = j.invoice_id
        WHERE i.profile_id = %s
        """,
        (profile_id,),
    )
    row = await cur.fetchone()
    assert row is not None
    jobs = int(row[0])
    cur = await conn.execute('SELECT count(*) FROM outbox WHERE "to" = %s', (profile_id,))
    row = await cur.fetchone()
    assert row is not None
    return messages, invoices, jobs, int(row[0])


async def test_photo_creates_invoice_job_and_acknowledgement(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-1.1: a photo becomes a RECEIVED invoice, one job and one BR-S09 outbox row."""
    profile_id = _profile()
    msg = _message(profile_id, external_id=_external_id(), attachments=[_photo()])

    async with db_pool.connection() as conn:
        result = await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        assert result.status == "queued"
        invoice_id = result.invoice_id
        assert invoice_id is not None
        cur = await conn.execute(
            "SELECT profile_id, origin_channel, state FROM invoices WHERE id = %s",
            (invoice_id,),
        )
        invoice = await cur.fetchone()
        cur = await conn.execute("SELECT step FROM jobs WHERE invoice_id = %s", (invoice_id,))
        jobs = await cur.fetchall()
        cur = await conn.execute(
            "SELECT state, payload_json->>'rule_id', payload_json->>'text' FROM outbox WHERE \"to\" = %s",
            (profile_id,),
        )
        outbox_rows = await cur.fetchall()
        cur = await conn.execute(
            "SELECT invoice_id FROM messages WHERE channel = %s AND external_id = %s",
            (msg.channel, msg.external_id),
        )
        linked = await cur.fetchone()

    assert invoice == (profile_id, "whatsapp", "RECEIVED")
    assert jobs == [("download_media",)]
    assert len(outbox_rows) == 1
    state, rule_id, text = outbox_rows[0]
    assert state == "pending"
    assert rule_id == "BR-S09"
    assert str(invoice_id) in text
    assert linked == (invoice_id,)


async def test_redelivered_message_is_a_duplicate(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-1.8: the same (channel, external_id) twice stores one invoice, job and reply."""
    profile_id = _profile()
    msg = _message(profile_id, external_id=_external_id(), attachments=[_photo()])

    async with db_pool.connection() as conn:
        first = await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        second = await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        counts = await _counts(conn, profile_id)

    assert first.status == "queued"
    assert second.status == "duplicate"
    assert second.invoice_id is None
    assert counts == (1, 1, 1, 1)


async def test_text_message_is_only_stored(db_pool: AsyncConnectionPool[AsyncConnection[Any]]) -> None:
    """R-1.10: a non-photo is stored and opens the window, with no invoice, job or reply."""
    profile_id = _profile()
    msg = _message(profile_id, external_id=_external_id(), text="hola")

    async with db_pool.connection() as conn:
        result = await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        counts = await _counts(conn, profile_id)
        cur = await conn.execute(
            "SELECT last_inbound_at FROM channel_windows WHERE channel = %s AND recipient = %s",
            (msg.channel, profile_id),
        )
        window = await cur.fetchone()

    assert result.status == "stored"
    assert result.invoice_id is None
    assert counts == (1, 0, 0, 0)
    assert window is not None
    assert window[0] == msg.received_at


async def test_five_photos_are_claimed_in_arrival_order(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-1.6: five photos make five invoices whose jobs are claimed in arrival order."""
    profile_id = _profile()
    messages = [_message(profile_id, external_id=_external_id(), attachments=[_photo()]) for _ in range(5)]

    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM jobs")
        results = [
            await handle_inbound(
                conn,
                msg,
                max_queued_per_sender=MAX_QUEUED,
                media_max_bytes=MEDIA_MAX_BYTES,
                timezone=TIMEZONE,
            )
            for msg in messages
        ]
        claimed: list[Job] = []
        for _ in range(5):
            job = await claim(conn, "worker-intake", LEASE_S, on_dead=_ignore_dead)
            assert job is not None
            claimed.append(job)

    assert [result.status for result in results] == ["queued"] * 5
    assert [job.invoice_id for job in claimed] == [result.invoice_id for result in results]
    assert {job.step for job in claimed} == {"download_media"}


async def test_back_pressure_replies_and_keeps_the_message(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-S01: a third photo with two invoices due is stored but answered with BR-S01."""
    profile_id = _profile()
    messages = [_message(profile_id, external_id=_external_id(), attachments=[_photo()]) for _ in range(3)]

    async with db_pool.connection() as conn:
        results = [
            await handle_inbound(
                conn, msg, max_queued_per_sender=2, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
            )
            for msg in messages
        ]
        counts = await _counts(conn, profile_id)
        cur = await conn.execute(
            """
            SELECT payload_json->>'rule_id', payload_json->>'text'
            FROM outbox
            WHERE "to" = %s
            ORDER BY id
            """,
            (profile_id,),
        )
        outbox_rows = await cur.fetchall()

    assert [result.status for result in results] == ["queued", "queued", "back_pressure"]
    assert results[2].invoice_id is None
    assert counts == (3, 2, 2, 3)
    back_pressure = [text for rule_id, text in outbox_rows if rule_id == "BR-S01"]
    assert len(back_pressure) == 1
    assert "2" in back_pressure[0]


async def test_a_burst_of_photos_at_once_queues_no_more_than_the_cap(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-S01: 50 photos of one sender delivered at the same time leave exactly the cap queued."""
    profile_id = _profile()
    messages = [_message(profile_id, external_id=_external_id(), attachments=[_photo()]) for _ in range(50)]

    async def deliver(msg: InboundMessage) -> IntakeResult:
        async with db_pool.connection() as conn:
            return await handle_inbound(
                conn,
                msg,
                max_queued_per_sender=MAX_QUEUED,
                media_max_bytes=MEDIA_MAX_BYTES,
                timezone=TIMEZONE,
            )

    results = await asyncio.gather(*(deliver(msg) for msg in messages))

    statuses = [result.status for result in results]
    assert statuses.count("queued") == MAX_QUEUED
    assert statuses.count("back_pressure") == 50 - MAX_QUEUED
    async with db_pool.connection() as conn:
        assert (await _counts(conn, profile_id))[1] == MAX_QUEUED


async def test_back_pressure_is_per_profile(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-S01: one profile's full queue does not stop another profile's photo."""
    busy_profile = _profile()
    other_profile = _profile()

    async with db_pool.connection() as conn:
        first = await handle_inbound(
            conn,
            _message(busy_profile, external_id=_external_id(), attachments=[_photo()]),
            max_queued_per_sender=1,
            media_max_bytes=MEDIA_MAX_BYTES,
            timezone=TIMEZONE,
        )
        blocked = await handle_inbound(
            conn,
            _message(busy_profile, external_id=_external_id(), attachments=[_photo()]),
            max_queued_per_sender=1,
            media_max_bytes=MEDIA_MAX_BYTES,
            timezone=TIMEZONE,
        )
        other = await handle_inbound(
            conn,
            _message(other_profile, external_id=_external_id(), attachments=[_photo()]),
            max_queued_per_sender=1,
            media_max_bytes=MEDIA_MAX_BYTES,
            timezone=TIMEZONE,
        )
        busy_counts = await _counts(conn, busy_profile)
        other_counts = await _counts(conn, other_profile)

    assert first.status == "queued"
    assert blocked.status == "back_pressure"
    assert other.status == "queued"
    assert other.invoice_id is not None
    assert busy_counts == (2, 1, 1, 2)
    assert other_counts == (1, 1, 1, 1)


async def test_caller_rollback_leaves_nothing_behind(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-1.8: a caller failure after intake rolls back message, invoice, job and reply."""
    profile_id = _profile()
    msg = _message(profile_id, external_id=_external_id(), attachments=[_photo()])

    async with db_pool.connection() as conn:
        with pytest.raises(_Rollback):
            async with conn.transaction():
                result = await handle_inbound(
                    conn,
                    msg,
                    max_queued_per_sender=MAX_QUEUED,
                    media_max_bytes=MEDIA_MAX_BYTES,
                    timezone=TIMEZONE,
                )
                assert result.status == "queued"
                raise _Rollback
        counts = await _counts(conn, profile_id)
        cur = await conn.execute("SELECT count(*) FROM messages WHERE external_id = %s", (msg.external_id,))
        row = await cur.fetchone()

    assert row is not None
    assert row[0] == 0
    assert counts == (0, 0, 0, 0)


async def test_edit_reroutes_a_confirming_invoice(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-3.5, D97: total=10.00 is stored as the user's, drops only the cap answer and routes again."""
    profile_id = _profile()
    invoice_id = await _invoice_in(
        db_pool,
        profile_id,
        "CONFIRMING",
        _reading(await _today(db_pool)),
        rule_id="BR-R03",
        answers={"flow": WORK_FLOW, "cap_ok": True},
    )
    msg = _message(profile_id, external_id=_external_id(), text="total=10.00")

    async with db_pool.connection() as conn:
        result = await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        state_rule = await _state_rule(conn, invoice_id)
        jobs = await _jobs(conn, invoice_id)
        total = await _field(conn, invoice_id, "total")
        cur = await conn.execute(
            "SELECT total, flow_data_json->'answers' FROM invoices WHERE id = %s", (invoice_id,)
        )
        row = await cur.fetchone()

    assert result.invoice_id == invoice_id
    assert state_rule == ("ROUTING", None)
    assert jobs == ["route"]
    assert total == ("10.00", "user")
    assert row == (Decimal("10.00"), {"flow": WORK_FLOW})


async def test_edit_is_applied_while_a_captcha_ask_is_newest(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D209, D192: total=10.00 typed while a BR-F18 captcha ask is newest is an edit, not an answer."""
    profile_id = _profile()
    waiting_id = await _invoice_in(db_pool, profile_id, "WAITING_CAPTCHA", None, rule_id="BR-F18")
    invoice_id = await _invoice_in(
        db_pool,
        profile_id,
        "CONFIRMING",
        _reading(await _today(db_pool)),
        rule_id="BR-R03",
        answers={"flow": WORK_FLOW, "cap_ok": True},
    )
    async with db_pool.connection() as conn, conn.transaction():
        await queue_message(
            conn, Addressee("whatsapp", profile_id), "captcha", invoice_id=waiting_id, rule_id="BR-F18"
        )
    msg = _message(profile_id, external_id=_external_id(), text="total=10.00")

    async with db_pool.connection() as conn:
        await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        total = await _field(conn, invoice_id, "total")
        replies = await _replies(conn, profile_id)

    assert total == ("10.00", "user")
    assert all(rule != "BR-F20_shape" for _, rule in replies)


@pytest.mark.parametrize(("typed", "state"), [("total=10.00", "ROUTING"), ("total=49.90", "WAITING_CAPTCHA")])
async def test_edit_of_the_invoice_waiting_on_a_captcha(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], typed: str, state: str
) -> None:
    """D97, D209: a changed value routes again; the same value leaves the captcha answerable."""
    profile_id = _profile()
    invoice_id = await _invoice_in(
        db_pool, profile_id, "WAITING_CAPTCHA", _reading(await _today(db_pool)), rule_id="BR-F18"
    )
    async with db_pool.connection() as conn, conn.transaction():
        await captchas.put(conn, invoice_id, "portal", {}, "x.png", 300)
        await record_attempt(conn, invoice_id, "portal_registry", "portal", FetchReason.CAPTCHA_ASKED, 0)
        await queue_message(
            conn, Addressee("whatsapp", profile_id), "captcha", invoice_id=invoice_id, rule_id="BR-F18"
        )

    await _inbound(db_pool, profile_id, typed)

    async with db_pool.connection() as conn:
        assert (await _state_rule(conn, invoice_id))[0] == state
        # A changed value closes the ask: its row is gone and its try no longer counts.
        assert (await captchas.get(conn, invoice_id) is None) == (state == "ROUTING")
        assert (await list_attempts(conn, invoice_id) == []) == (state == "ROUTING")
    if state == "WAITING_CAPTCHA":
        await _inbound(db_pool, profile_id, "AB12")
        async with db_pool.connection() as conn:
            assert (await _state_rule(conn, invoice_id))[0] == "FETCHING_DOCS"


async def test_editar_pin_targets_the_pressed_invoice_then_the_newest_again(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-3.5, D90: an unquoted edit goes to the [Editar] invoice until it is stored, then to the newest."""
    profile_id = _profile()
    older = await _invoice_in(
        db_pool, profile_id, "CONFIRMING", _reading(await _today(db_pool)), rule_id="BR-R03"
    )
    newer = await _invoice_in(
        db_pool, profile_id, "CONFIRMING", _reading(await _today(db_pool)), rule_id="BR-R03"
    )

    async with db_pool.connection() as conn:
        result = await handle_inbound(
            conn,
            _press(older, "edit", profile_id),
            max_queued_per_sender=MAX_QUEUED,
            media_max_bytes=MEDIA_MAX_BYTES,
            timezone=TIMEZONE,
        )
        older_flow = await _flow_data(conn, older)
        newer_flow = await _flow_data(conn, newer)

    assert result.invoice_id == older
    assert older_flow == {"editing": True}
    assert newer_flow == {}

    first = _message(profile_id, external_id=_external_id(), text="total=45.50")
    async with db_pool.connection() as conn:
        result = await handle_inbound(
            conn, first, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        older_total = await _field(conn, older, "total")
        newer_total = await _field(conn, newer, "total")
        older_flow = await _flow_data(conn, older)

    assert result.invoice_id == older
    assert older_total == ("45.50", "user")
    assert newer_total == ("49.90", "qr")
    assert older_flow == {}

    second = _message(profile_id, external_id=_external_id(), text="total=46.00")
    async with db_pool.connection() as conn:
        result = await handle_inbound(
            conn, second, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        newer_total = await _field(conn, newer, "total")

    assert result.invoice_id == newer
    assert newer_total == ("46.00", "user")


async def test_editar_pin_is_cleared_by_another_press_on_its_invoice(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-3.5, D90: a press after [Editar] on the same invoice ends the pin."""
    profile_id = _profile()
    invoice_id = await _invoice_in(
        db_pool, profile_id, "CONFIRMING", _reading(await _today(db_pool)), rule_id="BR-R03"
    )

    async with db_pool.connection() as conn:
        await handle_inbound(
            conn,
            _press(invoice_id, "edit", profile_id),
            max_queued_per_sender=MAX_QUEUED,
            media_max_bytes=MEDIA_MAX_BYTES,
            timezone=TIMEZONE,
        )
        await handle_inbound(
            conn,
            _press(invoice_id, "cancel", profile_id),
            max_queued_per_sender=MAX_QUEUED,
            media_max_bytes=MEDIA_MAX_BYTES,
            timezone=TIMEZONE,
        )
        flow = await _flow_data(conn, invoice_id)

    assert "editing" not in flow


async def test_editar_pin_is_ignored_once_its_invoice_is_not_editable(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-3.5, D90: a pinned invoice that moved past EDITABLE no longer takes unquoted edits."""
    profile_id = _profile()
    older = await _invoice_in(
        db_pool, profile_id, "CONFIRMING", _reading(await _today(db_pool)), rule_id="BR-R03"
    )
    newer = await _invoice_in(
        db_pool, profile_id, "CONFIRMING", _reading(await _today(db_pool)), rule_id="BR-R03"
    )
    async with db_pool.connection() as conn:
        await handle_inbound(
            conn,
            _press(older, "edit", profile_id),
            max_queued_per_sender=MAX_QUEUED,
            media_max_bytes=MEDIA_MAX_BYTES,
            timezone=TIMEZONE,
        )
    async with db_pool.connection() as conn, conn.transaction():
        await conn.execute("UPDATE invoices SET state = 'DELIVERING' WHERE id = %s", (older,))

    msg = _message(profile_id, external_id=_external_id(), text="total=45.50")
    async with db_pool.connection() as conn:
        result = await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        newer_total = await _field(conn, newer, "total")

    assert result.invoice_id == newer
    assert newer_total == ("45.50", "user")


async def test_editar_pin_stays_while_br_e01_asks_for_more(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-3.5, BR-E01, D90: an incomplete edit on the pinned invoice keeps the pin for the next line."""
    profile_id = _profile()
    older = await _invoice_in(db_pool, profile_id, "EXTRACT_FAILED", None, rule_id="BR-E01")
    await _invoice_in(db_pool, profile_id, "CONFIRMING", _reading(await _today(db_pool)), rule_id="BR-R03")
    async with db_pool.connection() as conn:
        await handle_inbound(
            conn,
            _press(older, "edit", profile_id),
            max_queued_per_sender=MAX_QUEUED,
            media_max_bytes=MEDIA_MAX_BYTES,
            timezone=TIMEZONE,
        )

    first = _message(profile_id, external_id=_external_id(), text="total=10.00")
    second = _message(profile_id, external_id=_external_id(), text=f"ruc={OWNER_RUC}")
    async with db_pool.connection() as conn:
        await handle_inbound(
            conn, first, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        result = await handle_inbound(
            conn, second, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        ruc = await _field(conn, older, "ruc_emisor")

    assert result.invoice_id == older
    assert ruc == (OWNER_RUC, "user")


async def test_editar_pin_leaves_other_profiles_pins_alone(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-10.1, D90: [Editar] clears only its own profile's other pins."""
    mine = _profile()
    theirs = _profile()
    my_invoice = await _invoice_in(
        db_pool, mine, "CONFIRMING", _reading(await _today(db_pool)), rule_id="BR-R03"
    )
    their_invoice = await _invoice_in(
        db_pool, theirs, "CONFIRMING", _reading(await _today(db_pool)), rule_id="BR-R03"
    )

    async with db_pool.connection() as conn:
        await handle_inbound(
            conn,
            _press(their_invoice, "edit", theirs),
            max_queued_per_sender=MAX_QUEUED,
            media_max_bytes=MEDIA_MAX_BYTES,
            timezone=TIMEZONE,
        )
        await handle_inbound(
            conn,
            _press(my_invoice, "edit", mine),
            max_queued_per_sender=MAX_QUEUED,
            media_max_bytes=MEDIA_MAX_BYTES,
            timezone=TIMEZONE,
        )
        their_flow = await _flow_data(conn, their_invoice)

    assert their_flow == {"editing": True}


async def test_buyer_edit_drops_the_flow_and_buyer_answers(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-3.5, D92: cliente=<RUC> changes the buyer, so the flow, buyer and cap answers go."""
    profile_id = _profile()
    invoice_id = await _invoice_in(
        db_pool,
        profile_id,
        "CONFIRMING",
        _reading(await _today(db_pool)),
        rule_id="BR-R03",
        answers={"flow": WORK_FLOW, "buyer_ok": True, "cap_ok": True, "comercio": "Local Uno"},
    )
    msg = _message(profile_id, external_id=_external_id(), text="cliente=20000000001")

    async with db_pool.connection() as conn:
        await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        cur = await conn.execute(
            "SELECT flow_data_json->'answers' FROM invoices WHERE id = %s", (invoice_id,)
        )
        row = await cur.fetchone()

    assert row == ({"comercio": "Local Uno"},)


async def test_date_edit_drops_the_confirmed_answer(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D126, BR-E03: a changed value is asked about again, so [Confirmar] is forgotten."""
    profile_id = _profile()
    invoice_id = await _invoice_in(
        db_pool,
        profile_id,
        "CONFIRMING",
        _reading(await _today(db_pool)),
        rule_id="BR-R03",
        answers={"flow": WORK_FLOW, "confirmed": True},
    )
    msg = _message(profile_id, external_id=_external_id(), text="fecha=05/01/2030")

    async with db_pool.connection() as conn:
        await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        stored = (await _flow_data(conn, invoice_id)).get("answers")

    assert stored == {"flow": WORK_FLOW}


async def test_same_total_confirms_without_routing(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D215: total=<the stored value> saves source user, keeps state and answers, queues only BR-E09_ok."""
    profile_id = _profile()
    answers = {"flow": WORK_FLOW, "buyer_ok": True, "cap_ok": True}
    invoice_id = await _invoice_in(
        db_pool,
        profile_id,
        "FETCHING_DOCS",
        _reading(await _today(db_pool)),
        rule_id="BR-R03",
        answers=answers,
    )
    msg = _message(profile_id, external_id=_external_id(), text="total=49.90")

    async with db_pool.connection() as conn:
        await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        state_rule = await _state_rule(conn, invoice_id)
        jobs = await _jobs(conn, invoice_id)
        total = await _field(conn, invoice_id, "total")
        stored = (await _flow_data(conn, invoice_id)).get("answers")
        replies = await _replies(conn, profile_id)

    assert state_rule == ("FETCHING_DOCS", "BR-R03")
    assert jobs == []
    assert total == ("49.90", "user")
    assert stored == answers
    assert replies == [("✅ Listo, queda confirmado: total.", "BR-E09_ok")]


async def test_new_total_in_fetching_docs_still_reroutes(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D215: total=<a new value> is a real edit, so it drops the cap answer and routes again."""
    profile_id = _profile()
    invoice_id = await _invoice_in(
        db_pool,
        profile_id,
        "FETCHING_DOCS",
        _reading(await _today(db_pool)),
        rule_id="BR-R03",
        answers={"flow": WORK_FLOW, "cap_ok": True, "cap_total": "49.90", "cap_asked": "55.00"},
    )
    msg = _message(profile_id, external_id=_external_id(), text="total=10.00")

    async with db_pool.connection() as conn:
        await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        state_rule = await _state_rule(conn, invoice_id)
        jobs = await _jobs(conn, invoice_id)
        total = await _field(conn, invoice_id, "total")
        stored = (await _flow_data(conn, invoice_id)).get("answers")

    assert state_rule == ("ROUTING", None)
    assert jobs == ["route"]
    assert total == ("10.00", "user")
    assert stored == {"flow": WORK_FLOW}


async def test_same_buyer_ruc_keeps_buyer_ok_and_flow(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D215: cliente=<the stored RUC> confirms, so buyer_ok and flow stay."""
    profile_id = _profile()
    answers = {"flow": WORK_FLOW, "buyer_ok": True}
    invoice_id = await _invoice_in(
        db_pool,
        profile_id,
        "FETCHING_DOCS",
        _reading(await _today(db_pool)),
        rule_id="BR-R03",
        answers=answers,
    )
    msg = _message(profile_id, external_id=_external_id(), text=f"cliente={WORK_RUC}")

    async with db_pool.connection() as conn:
        await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        state_rule = await _state_rule(conn, invoice_id)
        stored = (await _flow_data(conn, invoice_id)).get("answers")
        replies = await _replies(conn, profile_id)

    assert state_rule == ("FETCHING_DOCS", "BR-R03")
    assert stored == answers
    assert [rule for _, rule in replies] == ["BR-E09_ok"]


async def test_complete_edit_reroutes_an_extract_failed_invoice(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-3.5, BR-E01: a complete typed reading on an EXTRACT_FAILED invoice goes to ROUTING."""
    profile_id = _profile()
    invoice_id = await _invoice_in(db_pool, profile_id, "EXTRACT_FAILED", None, rule_id="BR-E01")
    msg = _message(
        profile_id,
        external_id=_external_id(),
        text=f"ruc={OWNER_RUC}\nserie=F001\nnumero=4321\nfecha=01/02/2025\ntotal=45.50",
    )

    async with db_pool.connection() as conn:
        await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        state_rule = await _state_rule(conn, invoice_id)
        jobs = await _jobs(conn, invoice_id)
        cur = await conn.execute(
            "SELECT ruc_emisor, tipo, serie, numero, fecha, total FROM invoices WHERE id = %s",
            (invoice_id,),
        )
        row = await cur.fetchone()
        source = await _field(conn, invoice_id, "ruc_emisor")

    assert state_rule == ("ROUTING", None)
    assert jobs == ["route"]
    assert row == (20000000001, "01", "F001", "4321", date(2025, 2, 1), Decimal("45.50"))
    assert source == (OWNER_RUC, "user")


async def test_complete_edit_resumes_a_parked_extract_failed_invoice(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D94: a complete edit on a PENDING_USER invoice unparks EXTRACT_FAILED and routes it."""
    profile_id = _profile()
    invoice_id = await _invoice_in(db_pool, profile_id, "EXTRACT_FAILED", None, rule_id="BR-E01")
    await _park(db_pool, invoice_id, "EXTRACT_FAILED", "BR-E01")
    msg = _message(
        profile_id,
        external_id=_external_id(),
        text=f"ruc={OWNER_RUC}\nserie=F001\nnumero=4321\nfecha=01/02/2025\ntotal=45.50",
    )

    async with db_pool.connection() as conn:
        await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        state_rule = await _state_rule(conn, invoice_id)
        waiting = await _waiting_row(conn, invoice_id)
        jobs = await _jobs(conn, invoice_id)
        ruc = await _field(conn, invoice_id, "ruc_emisor")

    assert state_rule == ("ROUTING", None)
    assert waiting == (None, None)
    assert jobs == ["route"]
    assert ruc == (OWNER_RUC, "user")


async def test_incomplete_edit_on_extract_failed_asks_for_data_and_stays(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-3.5, BR-E01, D188: only total=10.00 leaves a required field missing, so BR-E01 repeats."""
    profile_id = _profile()
    invoice_id = await _invoice_in(db_pool, profile_id, "EXTRACT_FAILED", None, rule_id="BR-E01")
    msg = _message(profile_id, external_id=_external_id(), text="total=10.00")

    async with db_pool.connection() as conn:
        await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        state_rule = await _state_rule(conn, invoice_id)
        jobs = await _jobs(conn, invoice_id)
        replies = await _replies(conn, profile_id)
        buttons = await _reply_buttons(conn, profile_id)

    assert state_rule == ("EXTRACT_FAILED", "BR-E01")
    assert jobs == []
    assert len(replies) == 1
    text, rule_id = replies[0]
    assert rule_id == "BR-E01"
    assert f"Leí parte del comprobante #{invoice_id}" in text
    assert "✅ Leído: total S/ 10.00" in text
    assert "❓ Falta: RUC del emisor, tipo de comprobante, serie, número, fecha" in text
    assert buttons == [
        [
            {"id": button_id(invoice_id, "edit"), "title": BUTTON_EDIT},
            {"id": button_id(invoice_id, "cancel"), "title": BUTTON_CANCEL},
        ]
    ]


async def test_br_e01_reask_lists_only_the_field_still_missing(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D188, BR-E01: a date edit still missing the total re-asks for only the total, then routes."""
    profile_id = _profile()
    invoice_id = await _invoice_in(
        db_pool, profile_id, "EXTRACT_FAILED", _partial_reading(await _today(db_pool)), rule_id="BR-E01"
    )
    fecha = _message(profile_id, external_id=_external_id(), text="fecha=05/11/2026")

    async with db_pool.connection() as conn:
        await handle_inbound(
            conn, fecha, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        after_fecha = await _state_rule(conn, invoice_id)
        replies = await _replies(conn, profile_id)
        buttons = await _reply_buttons(conn, profile_id)

    assert after_fecha == ("EXTRACT_FAILED", "BR-E01")
    assert len(replies) == 1
    text, rule_id = replies[0]
    assert rule_id == "BR-E01"
    assert f"Leí parte del comprobante #{invoice_id}" in text
    assert "❓ Falta: total" in text
    assert "❓ Falta: fecha" not in text
    assert "total=…" in text
    assert buttons == [
        [
            {"id": button_id(invoice_id, "edit"), "title": BUTTON_EDIT},
            {"id": button_id(invoice_id, "cancel"), "title": BUTTON_CANCEL},
        ]
    ]

    total = _message(profile_id, external_id=_external_id(), text="total=30.90")
    async with db_pool.connection() as conn:
        await handle_inbound(
            conn, total, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        after_total = await _state_rule(conn, invoice_id)
        jobs = await _jobs(conn, invoice_id)

    assert after_total == ("ROUTING", None)
    assert jobs == ["route"]


async def test_edit_in_delivering_is_refused_as_late(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-3.5, D97: an edit in DELIVERING gets EDIT_LATE and changes nothing."""
    profile_id = _profile()
    invoice_id = await _invoice_in(db_pool, profile_id, "DELIVERING", _reading(await _today(db_pool)))
    msg = _message(profile_id, external_id=_external_id(), text="total=10.00")

    async with db_pool.connection() as conn:
        before = await _fields_json(conn, invoice_id)
        await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        state_rule = await _state_rule(conn, invoice_id)
        jobs = await _jobs(conn, invoice_id)
        replies = await _replies(conn, profile_id)
        after = await _fields_json(conn, invoice_id)

    expected = EDIT_LATE.format(id=invoice_id, state_desc=state_desc("DELIVERING"))
    assert state_rule == ("DELIVERING", None)
    assert jobs == []
    assert replies == [(expected, None)]
    assert after == before


async def test_bad_ruc_edit_answers_br_e02_and_changes_nothing(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-3.5, BR-E02: ruc=<bad> answers BR-E02 and leaves the invoice and its reading as they were."""
    profile_id = _profile()
    invoice_id = await _invoice_in(
        db_pool, profile_id, "CONFIRMING", _reading(await _today(db_pool)), rule_id="BR-R03"
    )
    msg = _message(profile_id, external_id=_external_id(), text=f"ruc={BAD_RUC}")

    async with db_pool.connection() as conn:
        before = await _fields_json(conn, invoice_id)
        await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        state_rule = await _state_rule(conn, invoice_id)
        jobs = await _jobs(conn, invoice_id)
        replies = await _replies(conn, profile_id)
        after = await _fields_json(conn, invoice_id)

    assert state_rule == ("CONFIRMING", "BR-R03")
    assert jobs == []
    assert replies == [(MESSAGES["BR-E02"].format(ruc=BAD_RUC), "BR-E02")]
    assert after == before


async def test_cliente_edit_reroutes_a_br_r03_invoice(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-3.5, BR-R03: cliente=<work RUC> on a BR-R03 invoice lands in the work flow."""
    profile_id = _profile()
    cfg = _config(profile_id)
    invoice_id = await _invoice_in(
        db_pool,
        profile_id,
        "ROUTING",
        _reading(await _today(db_pool), buyer=DNI_BUYER, buyer_type="1"),
    )
    await _run_route(db_pool, cfg, invoice_id)
    msg = _message(profile_id, external_id=_external_id(), text=f"cliente={WORK_RUC}")

    async with db_pool.connection() as conn:
        assert await _state_rule(conn, invoice_id) == ("CONFIRMING", "BR-R03")
        result = await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        state_rule = await _state_rule(conn, invoice_id)
        jobs = await _jobs(conn, invoice_id)
        buyer = await _field(conn, invoice_id, "num_doc_adq")

    assert result.invoice_id == invoice_id
    assert state_rule == ("ROUTING", None)
    assert jobs == ["route"]
    assert buyer == (WORK_RUC, "user")

    await _run_route(db_pool, cfg, invoice_id)
    async with db_pool.connection() as conn:
        final_state = await _state_rule(conn, invoice_id)
        cur = await conn.execute("SELECT flow_id FROM invoices WHERE id = %s", (invoice_id,))
        row = await cur.fetchone()

    assert final_state == ("FETCHING_DOCS", "BR-R02")
    assert row == (WORK_FLOW,)


async def test_press_checks_the_state_under_the_row_lock(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D95, D96, BR-S02: a [Cancelar] racing a job's move waits for it and answers as stale."""
    profile_id = _profile()
    invoice_id = await _invoice_in(
        db_pool, profile_id, "CONFIRMING", _reading(await _today(db_pool)), rule_id="BR-R03"
    )

    async def press() -> None:
        async with db_pool.connection() as conn:
            await handle_inbound(
                conn,
                _press(invoice_id, "cancel", profile_id),
                max_queued_per_sender=MAX_QUEUED,
                media_max_bytes=MEDIA_MAX_BYTES,
                timezone=TIMEZONE,
            )

    async with db_pool.connection() as job_conn:
        async with job_conn.transaction():
            await lock_invoice(job_conn, invoice_id)
            pressing = asyncio.create_task(press())
            await asyncio.sleep(0.3)
            assert not pressing.done()
            await set_state(job_conn, invoice_id, "DELIVERING", expected="CONFIRMING")
        await pressing

    async with db_pool.connection() as conn:
        state_rule = await _state_rule(conn, invoice_id)
        replies = await _replies(conn, profile_id)

    assert state_rule[0] == "DELIVERING"
    assert [rule_id for _text, rule_id in replies] == ["BR-S02"]


async def test_xml_upload_links_the_newest_manual_required_invoice(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-1.5: an XML upload links to the profile's MANUAL_REQUIRED invoice and queues attach_upload."""
    profile_id = _profile()
    invoice_id = await _invoice_in(db_pool, profile_id, "MANUAL_REQUIRED", None, rule_id="BR-F07")
    msg = _message(profile_id, external_id=_external_id(), attachments=[_upload("xml")])

    async with db_pool.connection() as conn:
        result = await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        cur = await conn.execute(
            "SELECT invoice_id FROM messages WHERE channel = %s AND external_id = %s",
            (msg.channel, msg.external_id),
        )
        linked = await cur.fetchone()
        jobs = await _jobs(conn, invoice_id)

    assert result.status == "stored"
    assert result.invoice_id == invoice_id
    assert linked == (invoice_id,)
    assert jobs == [ATTACH_STEP]


async def _key_invoice_waiting(db_pool: AsyncConnectionPool[AsyncConnection[Any]], profile_id: str) -> int:
    """Return a key invoice parked in MANUAL_REQUIRED, as BR-K03 leaves it (R-S12)."""
    invoice_id = await _invoice_in(db_pool, profile_id, "MANUAL_REQUIRED", None, rule_id="BR-K03")
    async with db_pool.connection() as conn:
        await merge_flow_data(
            conn,
            invoice_id,
            {"clave": {"ruc": "20000000001", "tipo": "01", "serie": "E001", "numero": "40", "fixing": True}},
        )
    return invoice_id


async def test_pdf_for_a_waiting_key_invoice_continues_it_as_a_download(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-S12, BR-S09: a PDF for a BR-K03 invoice links to it, makes it RECEIVED and queues download_media."""
    profile_id = _profile()
    invoice_id = await _key_invoice_waiting(db_pool, profile_id)
    msg = _message(profile_id, external_id=_external_id(), attachments=[_upload("pdf")])

    async with db_pool.connection() as conn:
        result = await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        cur = await conn.execute(
            "SELECT invoice_id FROM messages WHERE channel = %s AND external_id = %s",
            (msg.channel, msg.external_id),
        )
        linked = await cur.fetchone()
        jobs = await _jobs(conn, invoice_id)
        cur = await conn.execute(
            "SELECT state, flow_data_json->'clave'->>'fixing' FROM invoices WHERE id = %s", (invoice_id,)
        )
        state = await cur.fetchone()
        replies = await _replies(conn, profile_id)

    assert result.invoice_id == invoice_id
    assert linked == (invoice_id,)
    assert jobs == [DOWNLOAD_STEP]
    assert state == ("RECEIVED", "false")
    assert [rule_id for _text, rule_id in replies] == ["BR-S09"]


async def test_xml_for_a_waiting_key_invoice_asks_for_the_pdf_and_queues_nothing(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-S12: only a PDF continues a key invoice; an XML is answered with the ask for the PDF."""
    profile_id = _profile()
    invoice_id = await _key_invoice_waiting(db_pool, profile_id)
    msg = _message(profile_id, external_id=_external_id(), attachments=[_upload("xml")])

    async with db_pool.connection() as conn:
        await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        jobs = await _jobs(conn, invoice_id)
        replies = await _replies(conn, profile_id)

    assert jobs == []
    assert [text for text, _rule_id in replies] == [MESSAGES["BR-F13_upload"]]


async def _key_invoice_retrying(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], profile_id: str, **changes: Any
) -> int:
    """Return a RECEIVED key invoice whose retry is queued, as BR-K04 leaves it (R-S12)."""
    invoice_id = await _invoice_in(db_pool, profile_id, "RECEIVED", None)
    clave = {"ruc": "20000000001", "tipo": "01", "serie": "E001", "numero": "40"}
    clave |= {"retry_until": "2099-01-01T18:00:00-05:00"} | changes
    async with db_pool.connection() as conn:
        await merge_flow_data(conn, invoice_id, {"clave": clave})
    return invoice_id


async def _send(db_pool: AsyncConnectionPool[AsyncConnection[Any]], msg: InboundMessage) -> IntakeResult:
    """Run intake for ``msg`` on its own connection."""
    async with db_pool.connection() as conn:
        return await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )


async def _linked_invoice(conn: AsyncConnection[Any], msg: InboundMessage) -> int | None:
    """Return the invoice ``msg`` was linked to."""
    cur = await conn.execute(
        "SELECT invoice_id FROM messages WHERE channel = %s AND external_id = %s",
        (msg.channel, msg.external_id),
    )
    row = await cur.fetchone()
    assert row is not None
    return None if row[0] is None else int(row[0])


async def test_lone_pdf_for_the_only_retrying_key_invoice_becomes_its_file(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-S12, BR-S09: while a retry is queued, a PDF is taken as in MANUAL_REQUIRED, not a new invoice."""
    profile_id = _profile()
    invoice_id = await _key_invoice_retrying(db_pool, profile_id)
    msg = _message(profile_id, external_id=_external_id(), attachments=[_upload("pdf")])

    result = await _send(db_pool, msg)

    async with db_pool.connection() as conn:
        assert await _linked_invoice(conn, msg) == invoice_id
        assert await _jobs(conn, invoice_id) == [DOWNLOAD_STEP]
        assert [rule_id for _text, rule_id in await _replies(conn, profile_id)] == ["BR-S09"]
        cur = await conn.execute(
            "SELECT state, flow_data_json->'clave'->>'pdf_taken' FROM invoices WHERE profile_id = %s",
            (profile_id,),
        )
        assert await cur.fetchall() == [("RECEIVED", "true")]
    assert result.invoice_id == invoice_id


@pytest.mark.parametrize("quoted", ["inbound", "bot"])
async def test_pdf_quoting_a_retrying_key_invoice_becomes_its_file(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], quoted: str
) -> None:
    """R-S12, R-1.5, D102: the quote picks the retrying key invoice among several waiting ones."""
    profile_id = _profile()
    invoice_id = await _key_invoice_retrying(db_pool, profile_id)
    await _invoice_in(db_pool, profile_id, "MANUAL_REQUIRED", None, rule_id="BR-F07")
    quote = _external_id()
    async with db_pool.connection() as conn:
        if quoted == "inbound":
            await store_inbound(conn, _message(profile_id, external_id=quote))
            await link_message_to_invoice(conn, "whatsapp", quote, invoice_id)
        else:
            await queue_message(
                conn, Addressee("whatsapp", profile_id), "x", invoice_id=invoice_id, rule_id="BR-K04"
            )
            await conn.execute(
                "UPDATE outbox SET channel_message_id = %s WHERE invoice_id = %s", (quote, invoice_id)
            )
    msg = _message(
        profile_id, external_id=_external_id(), attachments=[_upload("pdf")], reply_to_external_id=quote
    )

    await _send(db_pool, msg)

    async with db_pool.connection() as conn:
        assert await _linked_invoice(conn, msg) == invoice_id
        assert await _jobs(conn, invoice_id) == [DOWNLOAD_STEP]


async def test_pdf_with_a_manual_and_a_retrying_invoice_waiting_lists_both(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-S12, BR-D14: with several waiting and no quote, all are listed and nothing is linked."""
    profile_id = _profile()
    retrying = await _key_invoice_retrying(db_pool, profile_id)
    manual = await _invoice_in(db_pool, profile_id, "MANUAL_REQUIRED", None, rule_id="BR-F07")
    msg = _message(profile_id, external_id=_external_id(), attachments=[_upload("pdf")])

    await _send(db_pool, msg)

    async with db_pool.connection() as conn:
        assert await _linked_invoice(conn, msg) is None
        assert await _jobs(conn, retrying) + await _jobs(conn, manual) == []
        [(text, rule_id)] = await _replies(conn, profile_id)
    assert rule_id == "BR-D14"
    assert f"#{retrying}" in text
    assert f"#{manual}" in text


@pytest.mark.parametrize("case", ["ordinary", "no_retry", "has_file", "pdf_taken"])
async def test_lone_pdf_ignores_a_received_invoice_that_does_not_wait(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], case: str
) -> None:
    """R-S12, D121: only a key invoice with a queued retry and no file takes the PDF."""
    profile_id = _profile()
    if case == "ordinary":
        other = await _invoice_in(db_pool, profile_id, "RECEIVED", None)
    elif case == "no_retry":
        other = await _key_invoice_retrying(db_pool, profile_id, retry_until=None)
    elif case == "pdf_taken":
        other = await _key_invoice_retrying(db_pool, profile_id, pdf_taken=True)
    else:
        other = await _key_invoice_retrying(db_pool, profile_id)
        async with db_pool.connection() as conn:
            await add_file(conn, other, FileRecord("pdf", "/nowhere.pdf", None, "0" * 64, 1))
    msg = _message(profile_id, external_id=_external_id(), attachments=[_upload("pdf")])

    result = await _send(db_pool, msg)

    assert result.status == "queued"
    assert result.invoice_id != other


async def test_xml_for_a_retrying_key_invoice_asks_for_the_pdf_and_links_nothing(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-S12: an XML alone is answered with the ask for the PDF while the retry is queued too."""
    profile_id = _profile()
    invoice_id = await _key_invoice_retrying(db_pool, profile_id)
    msg = _message(profile_id, external_id=_external_id(), attachments=[_upload("xml")])

    await _send(db_pool, msg)

    async with db_pool.connection() as conn:
        assert await _linked_invoice(conn, msg) is None
        assert await _jobs(conn, invoice_id) == []
        assert [text for text, _rule_id in await _replies(conn, profile_id)] == [MESSAGES["BR-F13_upload"]]


async def test_pdf_waits_for_a_provider_file_that_is_being_stored(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-S12: intake waits for the fetch's lock, then sees the invoice no longer waits for a PDF."""
    profile_id = _profile()
    invoice_id = await _key_invoice_retrying(db_pool, profile_id)
    msg = _message(profile_id, external_id=_external_id(), attachments=[_upload("pdf")])

    async with db_pool.connection() as conn, conn.transaction():
        await lock_invoice(conn, invoice_id)
        await add_file(conn, invoice_id, FileRecord("pdf", "/nowhere.pdf", None, "0" * 64, 1))
        sending = asyncio.create_task(_send(db_pool, msg))
        done, _pending = await asyncio.wait({sending}, timeout=0.5)
        assert not done
    result = await sending

    assert result.status == "queued"
    assert result.invoice_id != invoice_id


async def test_pdf_for_an_ordinary_manual_required_invoice_still_attaches(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-1.5: an invoice with no key keeps the attach_upload path for a PDF."""
    profile_id = _profile()
    invoice_id = await _invoice_in(db_pool, profile_id, "MANUAL_REQUIRED", None, rule_id="BR-F07")
    msg = _message(profile_id, external_id=_external_id(), attachments=[_upload("pdf")])

    async with db_pool.connection() as conn:
        await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        jobs = await _jobs(conn, invoice_id)

    assert jobs == [ATTACH_STEP]


async def test_upload_quoting_an_older_invoice_wins_over_the_newest(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-1.5: an upload quoting an older MANUAL_REQUIRED invoice links to that one."""
    profile_id = _profile()
    older = await _invoice_in(db_pool, profile_id, "MANUAL_REQUIRED", None, rule_id="BR-F07")
    newer = await _invoice_in(db_pool, profile_id, "MANUAL_REQUIRED", None, rule_id="BR-F07")
    source = _message(profile_id, external_id=_external_id(), text="aquí van sus archivos")
    async with db_pool.connection() as conn, conn.transaction():
        assert await store_inbound(conn, source) is True
        await link_message_to_invoice(conn, source.channel, source.external_id, older)

    msg = _message(
        profile_id,
        external_id=_external_id(),
        attachments=[_upload("pdf")],
        reply_to_external_id=source.external_id,
    )
    async with db_pool.connection() as conn:
        result = await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        older_jobs = await _jobs(conn, older)
        newer_jobs = await _jobs(conn, newer)

    assert result.invoice_id == older
    assert older_jobs == [ATTACH_STEP]
    assert newer_jobs == []


async def test_ambiguous_upload_asks_which_invoice(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D102: an unquoted upload with two open invoices lists both and links neither."""
    profile_id = _profile()
    older_reading = _reading(await _today(db_pool))
    older = await _invoice_in(db_pool, profile_id, "MANUAL_REQUIRED", older_reading, rule_id="BR-F07")
    newer_reading = _reading(await _today(db_pool))
    newer = await _invoice_in(db_pool, profile_id, "MANUAL_REQUIRED", newer_reading, rule_id="BR-F07")
    msg = _message(profile_id, external_id=_external_id(), attachments=[_upload("xml")])

    async with db_pool.connection() as conn:
        result = await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        replies = await _replies(conn, profile_id)
        older_jobs = await _jobs(conn, older)
        newer_jobs = await _jobs(conn, newer)
        cur = await conn.execute(
            "SELECT invoice_id FROM messages WHERE channel = %s AND external_id = %s",
            (msg.channel, msg.external_id),
        )
        linked = await cur.fetchall()

    expected = MESSAGES["BR-D14"].format(
        invoices=(
            f"#{newer} {newer_reading.value('serie')}-{newer_reading.value('numero')}, "
            f"#{older} {older_reading.value('serie')}-{older_reading.value('numero')}"
        )
    )
    assert result.status == "stored"
    assert result.invoice_id is None
    assert replies == [(expected, "BR-D14")]
    assert linked == [(None,)]
    assert older_jobs == []
    assert newer_jobs == []


def _listed_invoices(reply: str) -> str:
    """Return the ``{invoices}`` part of a BR-D14 reply."""
    prefix, suffix = MESSAGES["BR-D14"].split("{invoices}")
    return reply.removeprefix(prefix).removesuffix(suffix)


async def test_ambiguous_upload_lists_ten_newest_invoices(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-D14: twelve open invoices list the ten newest, then ``, …`` (D140)."""
    profile_id = _profile()
    readings = [_reading(await _today(db_pool)) for _ in range(12)]
    invoice_ids = [
        await _invoice_in(db_pool, profile_id, "MANUAL_REQUIRED", reading, rule_id="BR-F07")
        for reading in readings
    ]
    msg = _message(profile_id, external_id=_external_id(), attachments=[_upload("xml")])

    async with db_pool.connection() as conn:
        await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        replies = await _replies(conn, profile_id)

    assert len(replies) == 1
    text, rule_id = replies[0]
    assert rule_id == "BR-D14"
    invoices_text = _listed_invoices(text)
    assert invoices_text.endswith(", …")
    labels = invoices_text.removesuffix(", …").split(", ")
    newest_first = sorted(zip(invoice_ids, readings, strict=True), key=lambda pair: pair[0], reverse=True)
    expected = [f"#{invoice_id} F001-{reading.value('numero')}" for invoice_id, reading in newest_first[:10]]
    assert labels == expected
    assert labels[0].startswith(f"#{max(invoice_ids)} ")


async def test_ambiguous_upload_lists_both_invoices(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-D14: two open invoices list both newest first with no ``, …`` (D140)."""
    profile_id = _profile()
    readings = [_reading(await _today(db_pool)) for _ in range(2)]
    invoice_ids = [
        await _invoice_in(db_pool, profile_id, "MANUAL_REQUIRED", reading, rule_id="BR-F07")
        for reading in readings
    ]
    msg = _message(profile_id, external_id=_external_id(), attachments=[_upload("xml")])

    async with db_pool.connection() as conn:
        await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        replies = await _replies(conn, profile_id)

    assert len(replies) == 1
    text, rule_id = replies[0]
    assert rule_id == "BR-D14"
    invoices_text = _listed_invoices(text)
    newest_first = sorted(zip(invoice_ids, readings, strict=True), key=lambda pair: pair[0], reverse=True)
    expected = [f"#{invoice_id} F001-{reading.value('numero')}" for invoice_id, reading in newest_first]
    assert invoices_text == ", ".join(expected)
    assert "…" not in invoices_text


async def test_ambiguous_upload_quoting_one_invoice_links_it(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-1.5: quoting one of several open invoices links that invoice, not BR-D14."""
    profile_id = _profile()
    older = await _invoice_in(
        db_pool, profile_id, "MANUAL_REQUIRED", _reading(await _today(db_pool)), rule_id="BR-F07"
    )
    newer = await _invoice_in(
        db_pool, profile_id, "MANUAL_REQUIRED", _reading(await _today(db_pool)), rule_id="BR-F07"
    )
    source = _message(profile_id, external_id=_external_id(), text="aquí van sus archivos")
    async with db_pool.connection() as conn, conn.transaction():
        assert await store_inbound(conn, source) is True
        await link_message_to_invoice(conn, source.channel, source.external_id, older)

    msg = _message(
        profile_id,
        external_id=_external_id(),
        attachments=[_upload("pdf")],
        reply_to_external_id=source.external_id,
    )
    async with db_pool.connection() as conn:
        result = await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        replies = await _replies(conn, profile_id)
        older_jobs = await _jobs(conn, older)
        newer_jobs = await _jobs(conn, newer)

    assert result.invoice_id == older
    assert replies == []
    assert older_jobs == [ATTACH_STEP]
    assert newer_jobs == []


async def test_single_open_invoice_still_links_without_a_quote(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-1.5, D102: with one open invoice an unquoted upload still links to it and asks nothing."""
    profile_id = _profile()
    invoice_id = await _invoice_in(
        db_pool, profile_id, "MANUAL_REQUIRED", _reading(await _today(db_pool)), rule_id="BR-F07"
    )
    msg = _message(profile_id, external_id=_external_id(), attachments=[_upload("xml")])

    async with db_pool.connection() as conn:
        result = await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        replies = await _replies(conn, profile_id)
        jobs = await _jobs(conn, invoice_id)

    assert result.invoice_id == invoice_id
    assert replies == []
    assert jobs == [ATTACH_STEP]


async def test_another_profiles_invoice_is_never_matched(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-1.5: an upload links only an invoice of the same profile, never another's."""
    mine = _profile()
    theirs = _profile()
    foreign = await _invoice_in(db_pool, theirs, "MANUAL_REQUIRED", None, rule_id="BR-F07")
    msg = _message(mine, external_id=_external_id(), attachments=[_upload("xml")])

    async with db_pool.connection() as conn:
        result = await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        jobs = await _jobs(conn, foreign)

    assert result.invoice_id is None
    assert jobs == []


async def test_lone_pdf_starts_an_invoice(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-1.1, D121: a PDF with no open invoice becomes a RECEIVED invoice, job and BR-S09."""
    profile_id = _profile()
    msg = _message(profile_id, external_id=_external_id(), attachments=[_upload("pdf")])

    async with db_pool.connection() as conn:
        result = await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        invoice_id = result.invoice_id
        assert invoice_id is not None
        state_rule = await _state_rule(conn, invoice_id)
        jobs = await _jobs(conn, invoice_id)
        replies = await _replies(conn, profile_id)
        cur = await conn.execute(
            "SELECT invoice_id FROM messages WHERE channel = %s AND external_id = %s",
            (msg.channel, msg.external_id),
        )
        linked = await cur.fetchone()

    assert result.status == "queued"
    assert state_rule == ("RECEIVED", None)
    assert jobs == ["download_media"]
    assert replies == [(MESSAGES["BR-S09"].format(id=invoice_id), "BR-S09")]
    assert linked == (invoice_id,)


async def test_lone_xml_gets_br_e10_and_creates_nothing(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-E10, D121, D232: a lone XML asks for its invoice's photo or PDF first and creates no invoice."""
    profile_id = _profile()
    msg = _message(profile_id, external_id=_external_id(), attachments=[_upload("xml")])

    async with db_pool.connection() as conn:
        result = await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES_7, timezone=TIMEZONE
        )
        counts = await _counts(conn, profile_id)
        replies = await _replies(conn, profile_id)

    assert result.status == "stored"
    assert result.invoice_id is None
    assert counts == (1, 0, 0, 1)
    assert len(replies) == 1
    text, rule_id = replies[0]
    assert rule_id == "BR-E10"
    assert text == (
        "Recibí un XML, pero primero necesito la foto (JPG o PNG, hasta 7 MB) o el PDF (hasta 7 MB) "
        "de su comprobante. Envíame eso; si luego me falta el XML, te lo pediré."
    )
    assert "no es compatible" not in text


async def test_lone_xml_refusal_names_the_photo_and_pdf_caps_separately(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-E10, D232: a lone XML's answer quotes the photo cap and the PDF cap separately."""
    profile_id = _profile()
    msg = _message(profile_id, external_id=_external_id(), attachments=[_upload("xml")])
    media_max_bytes = MediaMaxBytes(image=10 * MEGABYTE, pdf=20 * MEGABYTE, xml=MEGABYTE, zip=10 * MEGABYTE)

    async with db_pool.connection() as conn:
        result = await handle_inbound(
            conn,
            msg,
            max_queued_per_sender=MAX_QUEUED,
            media_max_bytes=media_max_bytes,
            timezone=TIMEZONE,
        )
        replies = await _replies(conn, profile_id)

    assert result.status == "stored"
    assert len(replies) == 1
    text, rule_id = replies[0]
    assert rule_id == "BR-E10"
    assert text == (
        "Recibí un XML, pero primero necesito la foto (JPG o PNG, hasta 10 MB) o el PDF (hasta 20 MB) "
        "de su comprobante. Envíame eso; si luego me falta el XML, te lo pediré."
    )
    assert "hasta 10 MB" in text
    assert "hasta 20 MB" in text


async def test_lone_pdf_over_the_queue_cap_gets_br_s01(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-S01, D121: a lone PDF with the queue full is stored and answered with BR-S01."""
    profile_id = _profile()
    photo = _message(profile_id, external_id=_external_id(), attachments=[_photo()])
    pdf = _message(profile_id, external_id=_external_id(), attachments=[_upload("pdf")])

    async with db_pool.connection() as conn:
        await handle_inbound(
            conn, photo, max_queued_per_sender=1, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        result = await handle_inbound(
            conn, pdf, max_queued_per_sender=1, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        counts = await _counts(conn, profile_id)
        replies = await _replies(conn, profile_id)

    assert result.status == "back_pressure"
    assert result.invoice_id is None
    assert counts == (2, 1, 1, 2)
    assert [rule_id for _text, rule_id in replies] == ["BR-S09", "BR-S01"]


async def test_confirming_invoice_is_not_matched(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-1.5, D101: a CONFIRMING invoice waits for read-more, so an upload links no invoice."""
    profile_id = _profile()
    invoice_id = await _invoice_in(
        db_pool, profile_id, "CONFIRMING", _reading(await _today(db_pool)), rule_id="BR-R03"
    )
    msg = _message(profile_id, external_id=_external_id(), attachments=[_upload("xml")])

    async with db_pool.connection() as conn:
        result = await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        jobs = await _jobs(conn, invoice_id)

    assert result.invoice_id is None
    assert jobs == []


async def test_br_f02_url_is_echoed_as_br_f14(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D191: a URL after BR-F02 stores the candidate and echoes BR-F14, teaching nothing yet."""
    profile_id = _profile()
    issuer = _issuer()
    invoice_id = await _invoice_in(
        db_pool,
        profile_id,
        "MANUAL_REQUIRED",
        _reading(await _today(db_pool), issuer=issuer),
        rule_id="BR-F07",
    )
    async with db_pool.connection() as conn:
        await _queue_br_f02(conn, profile_id, invoice_id, issuer)
    msg = _message(profile_id, external_id=_external_id(), text=GOOD_URL)

    async with db_pool.connection() as conn:
        result = await handle_inbound(
            conn,
            msg,
            max_queued_per_sender=MAX_QUEUED,
            media_max_bytes=MEDIA_MAX_BYTES,
            timezone=TIMEZONE,
            roles=_teach_roles(profile_id),
        )
        link = await taught_links.get(conn, int(issuer))
        candidate = await portal_candidates.get(conn, invoice_id)
        replies = await _replies(conn, profile_id)

    expected = MESSAGES["BR-F14"].format(razon_social=UNKNOWN_ISSUER, url=GOOD_URL)
    assert result.status == "stored"
    assert result.invoice_id is None
    assert link is None
    assert candidate == GOOD_URL
    assert replies[-1] == (expected, "BR-F14")


async def test_br_f02_dont_know_answers_and_stores_nothing(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-11.4, D190: "no sé" after BR-F02 on a MANUAL_REQUIRED invoice answers the manual text."""
    profile_id = _profile()
    issuer = _issuer()
    invoice_id = await _invoice_in(
        db_pool,
        profile_id,
        "MANUAL_REQUIRED",
        _reading(await _today(db_pool), issuer=issuer),
        rule_id="BR-F07",
    )
    async with db_pool.connection() as conn:
        await _queue_br_f02(conn, profile_id, invoice_id, issuer)
    msg = _message(profile_id, external_id=_external_id(), text="no sé")

    async with db_pool.connection() as conn:
        result = await handle_inbound(
            conn,
            msg,
            max_queued_per_sender=MAX_QUEUED,
            media_max_bytes=MEDIA_MAX_BYTES,
            timezone=TIMEZONE,
            roles=_teach_roles(profile_id),
        )
        link = await taught_links.get(conn, int(issuer))
        replies = await _replies(conn, profile_id)

    assert result.status == "stored"
    assert link is None
    assert replies[-1] == (MESSAGES["BR-F02_dont_know_manual"], "BR-F02_dont_know")


async def test_br_f02_url_after_a_newer_question_is_not_taken(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-11.4: a URL after a newer BR-R03 question is not taken as a portal."""
    profile_id = _profile()
    issuer = _issuer()
    invoice_id = await _invoice_in(
        db_pool,
        profile_id,
        "CONFIRMING",
        _reading(await _today(db_pool), issuer=issuer),
        rule_id="BR-R03",
    )
    async with db_pool.connection() as conn:
        await queue_message(
            conn,
            Addressee("whatsapp", profile_id),
            "¿Confirmas el flujo?",
            invoice_id=invoice_id,
            rule_id="BR-R03",
        )
    msg = _message(profile_id, external_id=_external_id(), text=GOOD_URL)

    async with db_pool.connection() as conn:
        result = await handle_inbound(
            conn,
            msg,
            max_queued_per_sender=MAX_QUEUED,
            media_max_bytes=MEDIA_MAX_BYTES,
            timezone=TIMEZONE,
            roles=_teach_roles(profile_id),
        )
        link = await taught_links.get(conn, int(issuer))

    assert result.status == "stored"
    assert link is None


async def test_br_f02_command_still_runs(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-11.4: /estado after BR-F02 still runs the command, not the portal answer."""
    profile_id = _profile()
    issuer = _issuer()
    invoice_id = await _invoice_in(
        db_pool,
        profile_id,
        "MANUAL_REQUIRED",
        _reading(await _today(db_pool), issuer=issuer),
        rule_id="BR-F07",
    )
    async with db_pool.connection() as conn:
        await _queue_br_f02(conn, profile_id, invoice_id, issuer)
    msg = _message(profile_id, external_id=_external_id(), text=f"/estado {invoice_id}")

    async with db_pool.connection() as conn:
        result = await handle_inbound(
            conn,
            msg,
            max_queued_per_sender=MAX_QUEUED,
            media_max_bytes=MEDIA_MAX_BYTES,
            timezone=TIMEZONE,
            roles=_teach_roles(profile_id),
        )
        link = await taught_links.get(conn, int(issuer))
        replies = await _replies(conn, profile_id)

    assert result.status == "stored"
    assert link is None
    assert replies[-1][1] is None
    assert str(invoice_id) in replies[-1][0]


async def test_br_f02_edit_still_edits(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-3.5: a serie=F001 edit after BR-F02 still edits, not the portal answer."""
    profile_id = _profile()
    issuer = _issuer()
    invoice_id = await _invoice_in(
        db_pool,
        profile_id,
        "MANUAL_REQUIRED",
        _reading(await _today(db_pool), issuer=issuer),
        rule_id="BR-F07",
    )
    async with db_pool.connection() as conn:
        await _queue_br_f02(conn, profile_id, invoice_id, issuer)
    msg = _message(profile_id, external_id=_external_id(), text="serie=F001")

    async with db_pool.connection() as conn:
        result = await handle_inbound(
            conn,
            msg,
            max_queued_per_sender=MAX_QUEUED,
            media_max_bytes=MEDIA_MAX_BYTES,
            timezone=TIMEZONE,
            roles=_teach_roles(profile_id),
        )
        link = await taught_links.get(conn, int(issuer))
        serie = await _field(conn, invoice_id, "serie")

    assert result.invoice_id == invoice_id
    assert link is None
    assert serie == ("F001", "user")


async def test_br_f02_url_without_teach_roles_is_not_taken(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-11.4: with roles.teach None a URL after BR-F02 goes the usual way."""
    profile_id = _profile()
    issuer = _issuer()
    invoice_id = await _invoice_in(
        db_pool,
        profile_id,
        "MANUAL_REQUIRED",
        _reading(await _today(db_pool), issuer=issuer),
        rule_id="BR-F07",
    )
    async with db_pool.connection() as conn:
        await _queue_br_f02(conn, profile_id, invoice_id, issuer)
    msg = _message(profile_id, external_id=_external_id(), text=GOOD_URL)

    async with db_pool.connection() as conn:
        result = await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        link = await taught_links.get(conn, int(issuer))

    assert result.status == "stored"
    assert link is None


async def test_br_f15_total_edit_is_applied_not_answered(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-F15, D192: total=118 while BR-F15 is newest edits the invoice and sends no retry."""
    profile_id = _profile()
    invoice_id = await _invoice_in(
        db_pool, profile_id, "MANUAL_REQUIRED", _reading(await _today(db_pool)), rule_id="BR-F07"
    )
    async with db_pool.connection() as conn:
        await _queue_br_f15(conn, profile_id, invoice_id)
    msg = _message(profile_id, external_id=_external_id(), text="total=118")

    async with db_pool.connection() as conn:
        result = await handle_inbound(
            conn,
            msg,
            max_queued_per_sender=MAX_QUEUED,
            media_max_bytes=MEDIA_MAX_BYTES,
            timezone=TIMEZONE,
            roles=_teach_roles(profile_id),
        )
        total = await _field(conn, invoice_id, "total")
        replies = await _replies(conn, profile_id)

    assert result.invoice_id == invoice_id
    assert total == ("118", "user")
    assert MESSAGES["BR-F15_retry"] not in [text for text, _rule_id in replies]


async def test_br_f15_bad_ruc_edit_answers_its_own_error(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-F15, D192: ruc=123 answers BR-E02 while BR-F15 is newest, not BR-F15_retry."""
    profile_id = _profile()
    invoice_id = await _invoice_in(
        db_pool, profile_id, "MANUAL_REQUIRED", _reading(await _today(db_pool)), rule_id="BR-F07"
    )
    async with db_pool.connection() as conn:
        await _queue_br_f15(conn, profile_id, invoice_id)
    msg = _message(profile_id, external_id=_external_id(), text="ruc=123")

    async with db_pool.connection() as conn:
        result = await handle_inbound(
            conn,
            msg,
            max_queued_per_sender=MAX_QUEUED,
            media_max_bytes=MEDIA_MAX_BYTES,
            timezone=TIMEZONE,
            roles=_teach_roles(profile_id),
        )
        replies = await _replies(conn, profile_id)

    assert result.invoice_id == invoice_id
    assert replies[-1] == (MESSAGES["BR-E02"].format(ruc="123"), "BR-E02")
    assert MESSAGES["BR-F15_retry"] not in [text for text, _rule_id in replies]


async def test_br_f15_motivo_override_is_stored_not_answered(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-F15, D192: motivo=almuerzo while BR-F15 is newest stores the override, no retry."""
    profile_id = _profile()
    invoice_id = await _invoice_in(
        db_pool, profile_id, "MANUAL_REQUIRED", _reading(await _today(db_pool)), rule_id="BR-F07"
    )
    async with db_pool.connection() as conn:
        await _queue_br_f15(conn, profile_id, invoice_id)
    msg = _message(profile_id, external_id=_external_id(), text="motivo=almuerzo")

    async with db_pool.connection() as conn:
        result = await handle_inbound(
            conn,
            msg,
            max_queued_per_sender=MAX_QUEUED,
            media_max_bytes=MEDIA_MAX_BYTES,
            timezone=TIMEZONE,
            roles=_teach_roles(profile_id),
        )
        flow = await _flow_data(conn, invoice_id)
        replies = await _replies(conn, profile_id)

    assert result.invoice_id == invoice_id
    assert flow["overrides"] == {"motivo": "almuerzo"}
    assert MESSAGES["BR-F15_retry"] not in [text for text, _rule_id in replies]


async def test_br_f15_url_is_echoed_as_br_f14_not_treated_as_an_edit(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-F15, D192: a typed URL with a query string is echoed as BR-F14, not an edit error."""
    profile_id = _profile()
    invoice_id = await _invoice_in(
        db_pool, profile_id, "MANUAL_REQUIRED", _reading(await _today(db_pool)), rule_id="BR-F07"
    )
    async with db_pool.connection() as conn:
        await _queue_br_f15(conn, profile_id, invoice_id)
    url = "https://portal.example.pe/?ruc=2"
    msg = _message(profile_id, external_id=_external_id(), text=url)

    async with db_pool.connection() as conn:
        result = await handle_inbound(
            conn,
            msg,
            max_queued_per_sender=MAX_QUEUED,
            media_max_bytes=MEDIA_MAX_BYTES,
            timezone=TIMEZONE,
            roles=_teach_roles(profile_id),
        )
        candidate = await portal_candidates.get(conn, invoice_id)
        total = await _field(conn, invoice_id, "total")
        replies = await _replies(conn, profile_id)

    expected = MESSAGES["BR-F14"].format(razon_social=UNKNOWN_ISSUER, url=url)
    assert result.invoice_id is None
    assert candidate == url
    assert total == ("49.90", "qr")
    assert replies[-1] == (expected, "BR-F14")
    assert EDIT_INVALID.format(line=url) not in [text for text, _rule_id in replies]


async def test_br_f15_unknown_key_still_gets_the_retry(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-F15, D192: color=rojo is an unknown key, not an edit, so BR-F15_retry is sent."""
    profile_id = _profile()
    invoice_id = await _invoice_in(
        db_pool, profile_id, "MANUAL_REQUIRED", _reading(await _today(db_pool)), rule_id="BR-F07"
    )
    async with db_pool.connection() as conn:
        await _queue_br_f15(conn, profile_id, invoice_id)
    msg = _message(profile_id, external_id=_external_id(), text="color=rojo")

    async with db_pool.connection() as conn:
        result = await handle_inbound(
            conn,
            msg,
            max_queued_per_sender=MAX_QUEUED,
            media_max_bytes=MEDIA_MAX_BYTES,
            timezone=TIMEZONE,
            roles=_teach_roles(profile_id),
        )
        total = await _field(conn, invoice_id, "total")
        replies = await _replies(conn, profile_id)

    assert result.invoice_id is None
    assert total == ("49.90", "qr")
    assert replies[-1] == (MESSAGES["BR-F15_retry"], "BR-F15")


async def test_br_f15_free_text_still_gets_the_retry(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-F15, D192: hola is no edit, so BR-F15's question repeats with BR-F15_retry."""
    profile_id = _profile()
    invoice_id = await _invoice_in(
        db_pool, profile_id, "MANUAL_REQUIRED", _reading(await _today(db_pool)), rule_id="BR-F07"
    )
    async with db_pool.connection() as conn:
        await _queue_br_f15(conn, profile_id, invoice_id)
    msg = _message(profile_id, external_id=_external_id(), text="hola")

    async with db_pool.connection() as conn:
        result = await handle_inbound(
            conn,
            msg,
            max_queued_per_sender=MAX_QUEUED,
            media_max_bytes=MEDIA_MAX_BYTES,
            timezone=TIMEZONE,
            roles=_teach_roles(profile_id),
        )
        total = await _field(conn, invoice_id, "total")
        replies = await _replies(conn, profile_id)

    assert result.invoice_id is None
    assert total == ("49.90", "qr")
    assert replies[-1] == (MESSAGES["BR-F15_retry"], "BR-F15")


async def _pinned_invoice(
    pool: AsyncConnectionPool[AsyncConnection[Any]], profile_id: str, field: str
) -> int:
    """Create a FETCHING_DOCS invoice with a full reading, pinned on ``field`` as BR-E09 leaves it."""
    invoice_id = await _invoice_in(
        pool,
        profile_id,
        "FETCHING_DOCS",
        _reading(await _today(pool)),
        rule_id="BR-R03",
        answers={"flow": WORK_FLOW, "cap_ok": True},
    )
    async with pool.connection() as conn, conn.transaction():
        await mark_editing(conn, profile_id, invoice_id, field)
    return invoice_id


async def test_typed_amount_on_a_pinned_total_reroutes_with_the_canonical_value(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D215: a bare 45,90 on a pinned total stores 45.90, clears the pin and routes again."""
    profile_id = _profile()
    invoice_id = await _pinned_invoice(db_pool, profile_id, "total")
    msg = _message(profile_id, external_id=_external_id(), text="45,90")

    async with db_pool.connection() as conn:
        result = await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        state_rule = await _state_rule(conn, invoice_id)
        jobs = await _jobs(conn, invoice_id)
        total = await _field(conn, invoice_id, "total")
        flow_data = await _flow_data(conn, invoice_id)

    assert result.invoice_id == invoice_id
    assert state_rule == ("ROUTING", None)
    assert jobs == ["route"]
    assert total == ("45.90", "user")
    assert "editing" not in flow_data


async def test_invalid_typed_amount_on_a_pinned_total_answers_edit_invalid_and_keeps_the_pin(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D215: a bare abc on a pinned total answers EDIT_INVALID, changes nothing and keeps the pin."""
    profile_id = _profile()
    invoice_id = await _pinned_invoice(db_pool, profile_id, "total")
    msg = _message(profile_id, external_id=_external_id(), text="abc")

    async with db_pool.connection() as conn:
        await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        state_rule = await _state_rule(conn, invoice_id)
        total = await _field(conn, invoice_id, "total")
        flow_data = await _flow_data(conn, invoice_id)
        replies = await _replies(conn, profile_id)

    assert state_rule == ("FETCHING_DOCS", "BR-R03")
    assert total == ("49.90", "qr")
    assert flow_data["editing"] == "total"
    assert replies == [(EDIT_INVALID.format(line="abc"), None)]


async def test_impossible_typed_date_on_a_pinned_fecha_answers_br_e03(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D215, BR-E03: a bare 31/02/2026 on a pinned fecha answers BR-E03 and keeps the pin."""
    profile_id = _profile()
    invoice_id = await _pinned_invoice(db_pool, profile_id, "fecha_emision")
    msg = _message(profile_id, external_id=_external_id(), text="31/02/2026")

    async with db_pool.connection() as conn:
        await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        flow_data = await _flow_data(conn, invoice_id)
        replies = await _replies(conn, profile_id)

    assert flow_data["editing"] == "fecha_emision"
    assert replies == [(MESSAGES["BR-E03"].format(fecha="31/02/2026"), "BR-E03")]


async def test_multiline_text_on_a_pinned_total_answers_edit_invalid_and_keeps_the_pin(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D215: a two-line bare answer is one bad total: nothing is stored and the pin stays."""
    profile_id = _profile()
    invoice_id = await _pinned_invoice(db_pool, profile_id, "total")
    text = "45.90\nnumero hola"
    msg = _message(profile_id, external_id=_external_id(), text=text)

    async with db_pool.connection() as conn:
        await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        state_rule = await _state_rule(conn, invoice_id)
        total = await _field(conn, invoice_id, "total")
        flow_data = await _flow_data(conn, invoice_id)
        replies = await _replies(conn, profile_id)

    assert state_rule == ("FETCHING_DOCS", "BR-R03")
    assert total == ("49.90", "qr")
    assert flow_data["editing"] == "total"
    assert replies == [(error_text(parse_field("total", text).errors[0]), None)]


async def _ask_field(
    pool: AsyncConnectionPool[AsyncConnection[Any]], profile_id: str, invoice_id: int
) -> None:
    """Queue BR-E09 for the invoice, as the [✏️ field] press does."""
    async with pool.connection() as conn, conn.transaction():
        await queue_message(
            conn, Addressee("whatsapp", profile_id), "BR-E09 asks", invoice_id=invoice_id, rule_id="BR-E09"
        )


@pytest.mark.parametrize("portal_question", ["BR-F02", "BR-F15"])
async def test_a_url_typed_for_a_newer_portal_question_is_not_a_pinned_answer(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
    portal_question: str,
) -> None:
    """D215, BR-F02, BR-F15: a pin older than another invoice's portal question leaves the URL to it."""
    profile_id = _profile()
    pinned_id = await _pinned_invoice(db_pool, profile_id, "total")
    await _ask_field(db_pool, profile_id, pinned_id)
    asked_id = await _invoice_in(
        db_pool, profile_id, "MANUAL_REQUIRED", _reading(await _today(db_pool)), rule_id="BR-F07"
    )
    async with db_pool.connection() as conn:
        if portal_question == "BR-F15":
            await _queue_br_f15(conn, profile_id, asked_id)
        else:
            await _queue_br_f02(conn, profile_id, asked_id, _issuer())
    url = "https://portal.example.pe/consulta"
    msg = _message(profile_id, external_id=_external_id(), text=url)

    async with db_pool.connection() as conn:
        await handle_inbound(
            conn,
            msg,
            max_queued_per_sender=MAX_QUEUED,
            media_max_bytes=MEDIA_MAX_BYTES,
            timezone=TIMEZONE,
            roles=_teach_roles(profile_id),
        )
        candidate = await portal_candidates.get(conn, asked_id)
        total = await _field(conn, pinned_id, "total")
        flow_data = await _flow_data(conn, pinned_id)
        replies = await _replies(conn, profile_id)

    assert candidate == url
    assert total == ("49.90", "qr")
    assert flow_data["editing"] == "total"
    assert EDIT_INVALID.format(line="total=" + url) not in [text for text, _rule_id in replies]
    assert replies[-1][1] == "BR-F14"


async def test_a_pin_asked_after_a_portal_question_still_takes_the_text(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D215: BR-E09 newer than the sender's BR-F15 is the question the bare text answers."""
    profile_id = _profile()
    asked_id = await _invoice_in(
        db_pool, profile_id, "MANUAL_REQUIRED", _reading(await _today(db_pool)), rule_id="BR-F07"
    )
    async with db_pool.connection() as conn:
        await _queue_br_f15(conn, profile_id, asked_id)
    pinned_id = await _pinned_invoice(db_pool, profile_id, "total")
    await _ask_field(db_pool, profile_id, pinned_id)
    msg = _message(profile_id, external_id=_external_id(), text="45,90")

    async with db_pool.connection() as conn:
        result = await handle_inbound(
            conn,
            msg,
            max_queued_per_sender=MAX_QUEUED,
            media_max_bytes=MEDIA_MAX_BYTES,
            timezone=TIMEZONE,
            roles=_teach_roles(profile_id),
        )
        total = await _field(conn, pinned_id, "total")

    assert result.invoice_id == pinned_id
    assert total == ("45.90", "user")


async def test_text_is_not_a_pinned_answer_once_the_invoice_left_editable(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D215: a bare gracias does not reach a pinned invoice that is already DELIVERING."""
    profile_id = _profile()
    invoice_id = await _invoice_in(
        db_pool, profile_id, "DELIVERING", _reading(await _today(db_pool)), rule_id="BR-D21"
    )
    async with db_pool.connection() as conn, conn.transaction():
        await mark_editing(conn, profile_id, invoice_id, "total")
    await _ask_field(db_pool, profile_id, invoice_id)
    msg = _message(profile_id, external_id=_external_id(), text="gracias")

    async with db_pool.connection() as conn:
        result = await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        total = await _field(conn, invoice_id, "total")
        replies = await _replies(conn, profile_id)

    assert result.invoice_id is None
    assert total == ("49.90", "qr")
    assert [rule_id for _, rule_id in replies] == ["BR-E09"]


async def _inbound(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
    profile_id: str,
    text: str,
    roles: IntakeRoles = NO_ROLES,
) -> Any:
    """Handle one text message from ``profile_id`` and return its result."""
    msg = _message(profile_id, external_id=_external_id(), text=text)
    async with db_pool.connection() as conn:
        return await handle_inbound(
            conn,
            msg,
            max_queued_per_sender=MAX_QUEUED,
            media_max_bytes=MEDIA_MAX_BYTES,
            timezone=TIMEZONE,
            roles=roles,
        )


async def _invoice_count(db_pool: AsyncConnectionPool[AsyncConnection[Any]], profile_id: str) -> int:
    """Return how many invoices ``profile_id`` has."""
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT count(*) FROM invoices WHERE profile_id = %s", (profile_id,))
        row = await cur.fetchone()
    assert row is not None
    return int(row[0])


async def test_a_typed_key_queues_a_fetch_by_key(db_pool: AsyncConnectionPool[AsyncConnection[Any]]) -> None:
    """R-S8, R-S9: a text that is wholly a key starts an invoice and a fetch_key job."""
    profile_id = _profile()

    result = await _inbound(db_pool, profile_id, "20000000001 E001-40")

    assert result.status == "queued"
    async with db_pool.connection() as conn:
        assert await _jobs(conn, result.invoice_id) == ["fetch_key"]
        assert [rule for _, rule in await _replies(conn, profile_id)] == ["BR-K01"]


async def test_a_typed_key_without_downloads_answers_br_k07_and_creates_nothing(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-K07, E-D660: where nothing can be downloaded by key, no invoice and no job are made."""
    profile_id = _profile()

    result = await _inbound(
        db_pool, profile_id, "20000000001 E001-40", replace(NO_ROLES, key_downloads=False)
    )

    assert (result.status, result.invoice_id) == ("stored", None)
    assert await _invoice_count(db_pool, profile_id) == 0
    async with db_pool.connection() as conn:
        assert [rule for _, rule in await _replies(conn, profile_id)] == ["BR-K07"]


async def test_a_typed_key_correction_without_downloads_answers_br_k07_and_changes_nothing(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """E-D660, BR-K07: a key typed after "Corregir" leaves the waiting invoice and its key as they were."""
    profile_id = _profile()
    invoice_id = await _key_invoice_waiting(db_pool, profile_id)

    result = await _inbound(
        db_pool, profile_id, "20000000001 E002-41", replace(NO_ROLES, key_downloads=False)
    )

    assert (result.status, result.invoice_id) == ("stored", None)
    assert await _invoice_count(db_pool, profile_id) == 1
    async with db_pool.connection() as conn:
        cur = await conn.execute(
            "SELECT state, flow_data_json->'clave' FROM invoices WHERE id = %s", (invoice_id,)
        )
        assert await cur.fetchone() == (
            "MANUAL_REQUIRED",
            {"ruc": "20000000001", "tipo": "01", "serie": "E001", "numero": "40", "fixing": True},
        )
        assert await _jobs(conn, invoice_id) == []
        assert [rule for _, rule in await _replies(conn, profile_id)] == ["BR-K07"]


@pytest.mark.parametrize(
    ("downloads", "serie", "jobs", "rule"),
    [(False, "E001", [], "BR-K07"), (True, "E002", ["fetch_key"], "REPROCESS_STARTED")],
    ids=["off", "on"],
)
async def test_a_key_corrected_as_an_edit_follows_the_downloads_switch(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
    downloads: bool,
    serie: str,
    jobs: list[str],
    rule: str,
) -> None:
    """E-D660, BR-K07, R-S12: ``serie=E002`` changes the key and fetches again only with downloads on."""
    profile_id = _profile()
    invoice_id = await _key_invoice_waiting(db_pool, profile_id)

    await _inbound(db_pool, profile_id, "serie=E002", replace(NO_ROLES, key_downloads=downloads))

    async with db_pool.connection() as conn:
        cur = await conn.execute(
            "SELECT flow_data_json->'clave'->>'serie' FROM invoices WHERE id = %s", (invoice_id,)
        )
        assert await cur.fetchone() == (serie,)
        assert await _jobs(conn, invoice_id) == jobs
        assert [r for _, r in await _replies(conn, profile_id)] == [rule]


async def test_a_key_with_a_short_ruc_is_refused_with_br_k02(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-S8: a RUC of ten digits answers BR-K02 with the length reason and creates nothing."""
    profile_id = _profile()

    result = await _inbound(db_pool, profile_id, "2000000002 E001-40")

    assert (result.status, result.invoice_id) == ("stored", None)
    assert await _invoice_count(db_pool, profile_id) == 0
    async with db_pool.connection() as conn:
        [(text, rule)] = await _replies(conn, profile_id)
    assert rule == "BR-K02"
    assert "tiene 10 dígitos; debe tener 11" in text


async def test_a_key_followed_by_other_words_is_not_a_key(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """E-D019: a key with trailing words is stored as before, with no invoice and no BR-K02."""
    profile_id = _profile()

    result = await _inbound(db_pool, profile_id, "20000000001 E001-40 gracias")

    assert (result.status, result.invoice_id) == ("stored", None)
    assert await _invoice_count(db_pool, profile_id) == 0
    async with db_pool.connection() as conn:
        assert await _replies(conn, profile_id) == []


async def test_a_captcha_ask_takes_a_key_text_before_the_key_does(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D209, R-S8: while a captcha ask is open its answer handler takes the text; no invoice is made."""
    profile_id = _profile()
    waiting = await _invoice_in(db_pool, profile_id, "WAITING_CAPTCHA", None, rule_id="BR-F18")
    async with db_pool.connection() as conn, conn.transaction():
        await queue_message(
            conn, Addressee("whatsapp", profile_id), "captcha", invoice_id=waiting, rule_id="BR-F18"
        )

    result = await _inbound(db_pool, profile_id, "20000000001 E001-40")

    assert result.status == "stored"
    assert await _invoice_count(db_pool, profile_id) == 1
    async with db_pool.connection() as conn:
        assert "BR-K01" not in [rule for _, rule in await _replies(conn, profile_id)]


async def test_a_pinned_field_takes_a_key_text_before_the_key_does(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D215, R-S8: a text typed while a field is pinned is that field's answer, not a key."""
    profile_id = _profile()
    pinned = await _pinned_invoice(db_pool, profile_id, "total")

    result = await _inbound(db_pool, profile_id, "20000000001 E001-40")

    assert (result.status, result.invoice_id) == ("stored", pinned)
    assert await _invoice_count(db_pool, profile_id) == 1


async def test_a_command_and_an_edit_are_still_what_they_were(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-10.1, R-3.5: /estado stays a command and serie=E001 stays an edit, neither a key."""
    profile_id = _profile()
    invoice_id = await _invoice_in(
        db_pool, profile_id, "CONFIRMING", _reading(await _today(db_pool)), rule_id="BR-R03"
    )

    command = await _inbound(db_pool, profile_id, "/estado")
    edit = await _inbound(db_pool, profile_id, "serie=E001")

    assert command.invoice_id is None
    assert edit.invoice_id == invoice_id
    assert await _invoice_count(db_pool, profile_id) == 1


async def test_a_late_captcha_answer_behind_a_newer_question_gets_br_f19(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-F19: a text nothing else takes is still answered when BR-F07 came after the timeout."""
    profile_id = _profile()
    invoice_id = await _invoice_in(db_pool, profile_id, "FETCHING_DOCS", None)
    async with db_pool.connection() as conn, conn.transaction():
        await record_attempt(conn, invoice_id, "portal_registry", "portal", FetchReason.CAPTCHA_TIMEOUT, 0)
        for rule in ("BR-F05", "BR-F07"):
            await queue_message(
                conn, Addressee("whatsapp", profile_id), rule, invoice_id=invoice_id, rule_id=rule
            )

    await _inbound(db_pool, profile_id, "AB12")

    async with db_pool.connection() as conn:
        assert [rule for _, rule in await _replies(conn, profile_id)] == ["BR-F05", "BR-F07", "BR-F19"]


async def test_owners_link_veto_is_queued_for_the_ops_repo(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-5.11, D255: the owner's veto press rejects the issuer's links and queues the file for the repo."""
    repo = f"owner/ops-{uuid4().hex}"
    owner = _profile()  # its own profile: a shared one would leave an open WhatsApp window for other tests
    roles = replace(NO_ROLES, owner_profile=owner, mirror_repo=repo)
    press = InboundMessage(
        channel="whatsapp",
        external_id=_external_id(),
        profile_id=owner,
        sender_role="owner",
        button_id=f"q{OWNER_RUC}:no",
        received_at=datetime.now(UTC),
    )
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM learned_links WHERE ruc_emisor = %s", (int(OWNER_RUC),))

        await handle_inbound(
            conn,
            press,
            max_queued_per_sender=MAX_QUEUED,
            media_max_bytes=MEDIA_MAX_BYTES,
            timezone=TIMEZONE,
            roles=roles,
        )

        row = await learned_links.get(conn, int(OWNER_RUC))
        cur = await conn.execute(
            """SELECT payload_json->>'op' FROM outbox WHERE channel = 'github' AND "to" = %s""", (repo,)
        )
        queued = [op for (op,) in await cur.fetchall()]
    assert row is not None
    assert row.state == REJECTED
    assert queued == ["learned_link"]


async def _handle(conn: AsyncConnection[Any], msg: InboundMessage) -> IntakeResult:
    """Run intake on one message with the shared limits."""
    return await handle_inbound(
        conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
    )


async def test_refused_file_gets_br_e07_and_creates_nothing(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-E07: a document of an unsupported type is answered with the refusal and creates no invoice."""
    profile_id = _profile()
    msg = _message(profile_id, external_id=_external_id(), text="total=1.00")
    msg = msg.model_copy(update={"refused_file": True})

    async with db_pool.connection() as conn:
        result = await _handle(conn, msg)
        replies = await _replies(conn, profile_id)
        invoices = (await _counts(conn, profile_id))[1]

    assert result.status == "stored"
    assert invoices == 0
    assert [rule_id for _, rule_id in replies] == ["BR-E07"]
    assert "el tipo de archivo no es compatible" in replies[0][0]


@pytest.mark.parametrize("parked", [False, True], ids=["extract_failed", "parked"])
async def test_photo_quoting_an_unreadable_invoice_closes_it(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], parked: bool
) -> None:
    """BR-E01: a new photo that quotes the failed one replaces it, also after it was parked."""
    profile_id = _profile()
    old = await _invoice_in(db_pool, profile_id, "EXTRACT_FAILED", None, rule_id="BR-E01")
    original = _external_id()
    async with db_pool.connection() as conn, conn.transaction():
        await store_inbound(conn, _message(profile_id, external_id=original, attachments=[_photo()]))
        await link_message_to_invoice(conn, "whatsapp", original, old)
    if parked:
        await _park(db_pool, old, "EXTRACT_FAILED", "BR-E01")
    msg = _message(
        profile_id, external_id=_external_id(), attachments=[_photo()], reply_to_external_id=original
    )

    async with db_pool.connection() as conn:
        result = await _handle(conn, msg)
        old_state = await _state_rule(conn, old)

    assert result.status == "queued"
    assert result.invoice_id != old
    assert old_state == ("CANCELLED", "BR-E01")


@pytest.mark.parametrize(
    ("state", "quotes"),
    [("EXTRACT_FAILED", False), ("CONFIRMING", True)],
    ids=["no_quote", "quoted_but_read"],
)
async def test_photo_leaves_other_invoices_open(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], state: str, quotes: bool
) -> None:
    """BR-E01: only a quoted invoice that failed to read is closed by a new photo."""
    profile_id = _profile()
    rule_id = "BR-E01" if state == "EXTRACT_FAILED" else "BR-R03"
    old = await _invoice_in(db_pool, profile_id, state, None, rule_id=rule_id)
    original = _external_id()
    async with db_pool.connection() as conn, conn.transaction():
        await store_inbound(conn, _message(profile_id, external_id=original, attachments=[_photo()]))
        await link_message_to_invoice(conn, "whatsapp", original, old)
    msg = _message(
        profile_id,
        external_id=_external_id(),
        attachments=[_photo()],
        reply_to_external_id=original if quotes else None,
    )

    async with db_pool.connection() as conn:
        await _handle(conn, msg)
        old_state = await _state_rule(conn, old)

    assert old_state == (state, rule_id)


async def test_edit_of_another_field_rechecks_a_bad_issuer_ruc(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-E02: a fecha= edit does not route an invoice whose issuer RUC still fails the check digit."""
    profile_id = _profile()
    bad_ruc = OWNER_RUC[:-1] + str((int(OWNER_RUC[-1]) + 1) % 10)
    today = await _today(db_pool)
    invoice_id = await _invoice_in(
        db_pool, profile_id, "EXTRACT_FAILED", _reading(today, issuer=bad_ruc), rule_id="BR-E01"
    )
    msg = _message(profile_id, external_id=_external_id(), text=f"fecha={today:%d/%m/%Y}")

    async with db_pool.connection() as conn:
        await _handle(conn, msg)
        state = await _state_rule(conn, invoice_id)
        jobs = await _jobs(conn, invoice_id)
        replies = await _replies(conn, profile_id)

    assert state == ("EXTRACT_FAILED", "BR-E02")
    assert jobs == []
    assert [rule_id for _, rule_id in replies] == ["BR-E02"]
    assert bad_ruc in replies[0][0]


@pytest.mark.parametrize("waiting_count", [1, 2])
async def test_bare_pdf_with_waiting_receipts_starts_a_new_invoice_flagged_bare(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], waiting_count: int
) -> None:
    """D262, BR-D14: an unquoted PDF is read before it is matched, so waiting receipts are not asked about."""
    profile_id = _profile()
    waiting = [
        await _invoice_in(
            db_pool, profile_id, "MANUAL_REQUIRED", _reading(await _today(db_pool)), rule_id="BR-F07"
        )
        for _ in range(waiting_count)
    ]
    msg = _message(profile_id, external_id=_external_id(), attachments=[_upload("pdf")])

    async with db_pool.connection() as conn:
        result = await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        replies = await _replies(conn, profile_id)
        waiting_jobs = [await _jobs(conn, invoice_id) for invoice_id in waiting]
        assert result.invoice_id is not None
        cur = await conn.execute(
            "SELECT flow_data_json->>'bare_pdf' FROM invoices WHERE id = %s", (result.invoice_id,)
        )
        flag = await cur.fetchone()

    assert result.status == "queued"
    assert [rule for _, rule in replies if rule == "BR-D14"] == []
    assert waiting_jobs == [[] for _ in waiting]
    assert flag == ("true",)


async def test_bare_pdf_with_an_unreadable_key_asks_which_receipt_when_several_wait(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D262, D102, BR-D14: a bare PDF whose key cannot be read keeps the old matching: several waiting ask."""
    profile_id = _profile()
    for _ in range(2):
        await _invoice_in(
            db_pool, profile_id, "MANUAL_REQUIRED", _reading(await _today(db_pool)), rule_id="BR-F07"
        )
    async with db_pool.connection() as conn, conn.transaction():
        bare = await create_invoice(conn, profile_id, "whatsapp")
        await merge_flow_data(conn, bare, {"bare_pdf": True})
        settled = await settle_unreadable(
            conn, bare, profile_id, Addressee("whatsapp", profile_id), expected="RECEIVED"
        )
        replies = await _replies(conn, profile_id)
        row = await get_state(conn, bare)

    assert settled is True
    assert [rule for _, rule in replies] == ["BR-D14"]
    assert row is not None
    assert row[0] == "CANCELLED"


async def test_bare_pdf_with_an_unreadable_key_goes_to_the_only_waiting_receipt(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D262, D102: a bare PDF whose key cannot be read is the only waiting receipt's file."""
    profile_id = _profile()
    waiting = await _invoice_in(
        db_pool, profile_id, "MANUAL_REQUIRED", _reading(await _today(db_pool)), rule_id="BR-F07"
    )
    async with db_pool.connection() as conn, conn.transaction():
        bare = await create_invoice(conn, profile_id, "whatsapp")
        settled = await settle_unreadable(
            conn, bare, profile_id, Addressee("whatsapp", profile_id), expected="RECEIVED"
        )
        jobs = await _jobs(conn, waiting)
        row = await get_state(conn, bare)

    assert settled is True
    assert jobs == [ATTACH_STEP]
    assert row is not None
    assert row[0] == "CANCELLED"


async def test_bare_pdf_whose_invoice_moved_on_is_not_settled(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D95, D262: an invoice cancelled meanwhile keeps its state; nothing is moved or asked."""
    profile_id = _profile()
    waiting = await _invoice_in(
        db_pool, profile_id, "MANUAL_REQUIRED", _reading(await _today(db_pool)), rule_id="BR-F07"
    )
    async with db_pool.connection() as conn, conn.transaction():
        bare = await create_invoice(conn, profile_id, "whatsapp")
        with pytest.raises(StateMoved):
            await settle_unreadable(
                conn, bare, profile_id, Addressee("whatsapp", profile_id), expected="EXTRACTING"
            )
    async with db_pool.connection() as conn:
        assert await _jobs(conn, waiting) == []


def _tap(profile_id: str, button: str) -> InboundMessage:
    """Build a press of a raw button id."""
    return InboundMessage(
        channel="whatsapp",
        external_id=_external_id(),
        profile_id=profile_id,
        sender_role="owner",
        button_id=button,
        received_at=datetime.now(UTC),
    )


async def _ambiguous_pdf(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], profile_id: str, kind: AttachmentKind = "pdf"
) -> tuple[InboundMessage, list[int]]:
    """Send an unquoted upload while two key invoices wait, so BR-D14 asks (R-S12)."""
    waiting = [
        await _key_invoice_retrying(db_pool, profile_id),
        await _key_invoice_retrying(db_pool, profile_id),
    ]
    msg = _message(profile_id, external_id=_external_id(), attachments=[_upload(kind)])
    await _send(db_pool, msg)
    return msg, waiting


async def test_br_d14_offers_a_button_per_waiting_receipt_and_another_one_for_a_pdf(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D263, BR-D14: the ask has one button per waiting receipt, newest first, then "Es otro comprobante"."""
    profile_id = _profile()
    _, waiting = await _ambiguous_pdf(db_pool, profile_id)

    async with db_pool.connection() as conn:
        [buttons] = await _reply_buttons(conn, profile_id)

    assert [button["id"] for button in buttons] == [f"w{waiting[1]}", f"w{waiting[0]}", "w0"]
    assert buttons[-1]["title"] == "Es otro comprobante"


async def test_br_d14_for_an_xml_has_no_other_receipt_button(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D263, R-1.5: an XML cannot start a receipt, so BR-D14 offers only the waiting ones."""
    profile_id = _profile()
    _, waiting = await _ambiguous_pdf(db_pool, profile_id, "xml")

    async with db_pool.connection() as conn:
        [buttons] = await _reply_buttons(conn, profile_id)

    assert [button["id"] for button in buttons] == [f"w{waiting[1]}", f"w{waiting[0]}"]


async def test_tapping_a_waiting_receipt_links_the_file_to_it(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D263, R-1.5: the tapped receipt takes the upload and gets an attach job."""
    profile_id = _profile()
    msg, waiting = await _ambiguous_pdf(db_pool, profile_id)
    manual = await _invoice_in(db_pool, profile_id, "MANUAL_REQUIRED", None, rule_id="BR-F07")

    await _send(db_pool, _tap(profile_id, f"w{manual}"))

    async with db_pool.connection() as conn:
        assert await _linked_invoice(conn, msg) == manual
        assert await _jobs(conn, manual) == ["attach_upload"]
        assert [await _jobs(conn, invoice_id) for invoice_id in waiting] == [[], []]


async def test_tapping_another_receipt_starts_a_new_one_from_the_pdf(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D263: "Es otro comprobante" makes a new receipt of the PDF, read as any dropped PDF."""
    profile_id = _profile()
    msg, _ = await _ambiguous_pdf(db_pool, profile_id)

    await _send(db_pool, _tap(profile_id, "w0"))

    async with db_pool.connection() as conn:
        created = await _linked_invoice(conn, msg)
        assert created is not None
        assert await _jobs(conn, created) == [DOWNLOAD_STEP]
        cur = await conn.execute("SELECT flow_data_json->>'bare_pdf' FROM invoices WHERE id = %s", (created,))
        assert await cur.fetchone() == (None,)


async def test_a_second_tap_is_answered_that_the_file_is_gone(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D263, BR-D32: once the upload is placed, another tap changes nothing."""
    profile_id = _profile()
    await _ambiguous_pdf(db_pool, profile_id)
    await _send(db_pool, _tap(profile_id, "w0"))

    await _send(db_pool, _tap(profile_id, "w0"))

    async with db_pool.connection() as conn:
        replies = await _replies(conn, profile_id)
        cur = await conn.execute(
            "SELECT count(*) FROM invoices WHERE profile_id = %s AND state = 'RECEIVED'", (profile_id,)
        )
        received = await cur.fetchone()
    assert [rule for _, rule in replies][-1] == "BR-D32"
    assert received == (3,)


async def test_a_tap_never_takes_an_older_upload_than_the_newest(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D263, BR-D32: an older unplaced upload is not taken once a newer upload was placed."""
    profile_id = _profile()
    old = _message(profile_id, external_id=_external_id(), attachments=[_upload("xml")])
    await _send(db_pool, old)
    await _ambiguous_pdf(db_pool, profile_id)
    await _send(db_pool, _tap(profile_id, "w0"))

    await _send(db_pool, _tap(profile_id, "w0"))

    async with db_pool.connection() as conn:
        assert await _linked_invoice(conn, old) is None
        assert [rule for _, rule in await _replies(conn, profile_id)][-1] == "BR-D32"


async def test_another_receipt_for_an_xml_is_answered_that_the_file_is_gone(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D263, R-1.5, BR-D32: an XML cannot start a receipt, so w0 changes nothing."""
    profile_id = _profile()
    msg, _ = await _ambiguous_pdf(db_pool, profile_id, "xml")

    await _send(db_pool, _tap(profile_id, "w0"))

    async with db_pool.connection() as conn:
        assert await _linked_invoice(conn, msg) is None
        assert [rule for _, rule in await _replies(conn, profile_id)][-1] == "BR-D32"


async def test_a_tap_on_a_receipt_no_longer_open_is_answered_that_the_file_is_gone(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D263, BR-D32: a receipt that is not open for this profile takes nothing."""
    profile_id = _profile()
    msg, _ = await _ambiguous_pdf(db_pool, profile_id)
    other = await _invoice_in(db_pool, _profile(), "MANUAL_REQUIRED", None, rule_id="BR-F07")

    await _send(db_pool, _tap(profile_id, f"w{other}"))

    async with db_pool.connection() as conn:
        assert await _linked_invoice(conn, msg) is None
        assert await _jobs(conn, other) == []
        assert [rule for _, rule in await _replies(conn, profile_id)][-1] == "BR-D32"


async def test_a_tap_moves_the_pdf_off_the_copy_d262_cancelled(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D263, D262: the PDF whose key could not be read goes from its cancelled copy to the chosen receipt."""
    profile_id = _profile()
    waiting = [
        await _invoice_in(db_pool, profile_id, "MANUAL_REQUIRED", None, rule_id="BR-F07") for _ in range(2)
    ]
    msg = _message(profile_id, external_id=_external_id(), attachments=[_upload("pdf")])
    async with db_pool.connection() as conn, conn.transaction():
        await store_inbound(conn, msg)
        copy = await create_invoice(conn, profile_id, "whatsapp")
        await link_message_to_invoice(conn, msg.channel, msg.external_id, copy)
        await settle_unreadable(
            conn, copy, profile_id, Addressee("whatsapp", profile_id), expected="RECEIVED"
        )
        [buttons] = await _reply_buttons(conn, profile_id)
    assert [button["id"] for button in buttons] == [f"w{waiting[1]}", f"w{waiting[0]}", "w0"]

    await _send(db_pool, _tap(profile_id, f"w{waiting[0]}"))

    async with db_pool.connection() as conn:
        assert await _linked_invoice(conn, msg) == waiting[0]
        assert await _jobs(conn, waiting[0]) == ["attach_upload"]
