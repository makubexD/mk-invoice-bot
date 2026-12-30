"""Integration tests for button actions and their intake path (R-1.8, R-3.5, R-7.8, R-7.13)."""

from __future__ import annotations

import hashlib
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from invoicebot.channels.base import InboundMessage
from invoicebot.channels.buttons import button_id
from invoicebot.config.loader import load_config
from invoicebot.config.models import Flow, MediaMaxBytes
from invoicebot.extract.fields import FULL_CONFIDENCE, Field, Reading
from invoicebot.net.guard import Resolver
from invoicebot.pipeline.actions import (
    ARRIVED_ACTION,
    INVALID_OK_ACTION,
    SELF_SEND_ACTION,
    SENT_ACTION,
    FieldAskSetup,
    send_not_confirmed,
)
from invoicebot.pipeline.done import MAIL_TO_KEY
from invoicebot.pipeline.edits import apply_fields, parse_field
from invoicebot.pipeline.fetch_progress import make_fetch_progress_handler
from invoicebot.pipeline.field_ask import (
    ASK_ACTION,
    ASK_MENU,
    ASKABLE_FIELDS,
    EDIT_ACTION,
    SUMMARY_ACTION,
    field_buttons,
    field_prompt,
    picker,
)
from invoicebot.pipeline.handlers import MEGABYTE
from invoicebot.pipeline.intake import IntakeRoles, handle_inbound
from invoicebot.pipeline.intake_config import field_ask_setup, intake_settings
from invoicebot.pipeline.outgoing import Addressee, queue_message
from invoicebot.pipeline.questions import CANCEL_ACTION, LATER_ACTION, unreadable_buttons
from invoicebot.pipeline.summary import review_fields
from invoicebot.pipeline.summary_post import (
    SUMMARY_KEY,
    hold_summary_inputs,
    post_summary,
    save_summary_inputs,
)
from invoicebot.pipeline.teach import NOT_QUESTIONS, TeachSetup
from invoicebot.pipeline.unreadable import unreadable_text
from invoicebot.queue import outbox
from invoicebot.queue.jobs import Job
from invoicebot.rules.messages_es import (
    BUTTON_ARRIVED,
    BUTTON_BACK,
    BUTTON_CANCEL,
    BUTTON_EDIT,
    BUTTON_SELF_SEND,
    BUTTON_VIA_LAPTOP,
    CANCELLED_BY_USER,
    EDIT_INVALID,
    FETCH_PROGRESS,
    FIELD_PICK,
    MESSAGES,
    STATUS,
    state_desc,
)
from invoicebot.store import portal_candidates
from invoicebot.store.clock import owner_today
from invoicebot.store.flow_b import (
    PERUNIO_CHOSEN,
    get_batch_state,
    load_flow_data,
    merge_flow_data,
    open_batch,
    set_batch_state,
)
from invoicebot.store.invoices import (
    FileRecord,
    add_file,
    create_invoice,
    editing_field,
    get_file_path,
    load_reading,
    mark_editing,
    record_upload_rejection,
    save_reading,
    set_flow,
    set_pending_row,
    set_state,
)
from invoicebot.store.mail_jobs import add_mail_job
from invoicebot.store.resends import hold_resend_for_auth, release_resends

pytestmark = pytest.mark.asyncio(loop_scope="session")

MAX_QUEUED = 10
MEDIA_MAX_BYTES = MediaMaxBytes(image=10 * MEGABYTE, pdf=10 * MEGABYTE, xml=MEGABYTE, zip=10 * MEGABYTE)
#: The owner timezone, for the dates a command prints (S11.4).
TIMEZONE = "America/Lima"
EXAMPLE_CONFIG = Path(__file__).resolve().parents[2] / "config" / "example.yaml"
FLOW = "work_microsoft"
#: A flow whose modes are [inbox_rule, laptop_outlook] (D109).
LAPTOP_FLOW = "inbox_rule_laptop"
CONFIRMING = "CONFIRMING"
CONFIRM_INVALID = "CONFIRM_INVALID"
EXTRACT_FAILED = "EXTRACT_FAILED"
ROUTING = "ROUTING"
PENDING_USER = "PENDING_USER"
FETCHING_DOCS = "FETCHING_DOCS"
MANUAL_REQUIRED = "MANUAL_REQUIRED"
DELIVERING = "DELIVERING"
BATCHED = "BATCHED"
DONE = "DONE"
CANCELLED = "CANCELLED"
RULE_UNREADABLE = "BR-E01"
RULE_ASK = "BR-R03"
RULE_BUYER = "BR-R04"
RULE_BRAND = "BR-R09"
RULE_CAP = "BR-D06"
RULE_BATCHED = "BR-D07"
RULE_SENT = "BR-D08"
RULE_DONE = "BR-D10"
RULE_NOT_CONFIRMED = "BR-D11"
RULE_INBOX = "BR-D13"
RULE_ANNULLED = "BR-V02"
RULE_NOT_AUTHORIZED = "BR-V06"
FLOW_CHOICES = ("flow_a", "flow_b")
#: The folder and synthetic serie/numero BR-D10 and BR-D11 name.
FOLDER = "2026-11-Support_1_LaLena"
SERIE = "F001"
NUMERO = "15160"
MAIL_TO = ["rrhh@example.com"]
DONE_TEXT = MESSAGES["BR-D10"].format(serie=SERIE, numero=NUMERO, folder=FOLDER, to="rrhh@example.com")


class FakeResolver(Resolver):
    """A ``Resolver`` that answers the public address, whatever the host is."""

    async def resolve(self, host: str) -> list[str]:
        """Return the fixed public address."""
        return ["93.184.216.34"]


def _field(value: str) -> Field:
    return Field(value=value, source="qr", confidence=1.0)


def _reading() -> Reading:
    """Build a synthetic reading with the serie and numero BR-D11 names."""
    return Reading(fields={"serie": _field(SERIE), "numero": _field(NUMERO)}, document_url=None)


def _partial_reading() -> Reading:
    """Build a BR-E01 reading missing ``fecha_emision`` and ``total`` (D188)."""
    return Reading(
        fields={
            "ruc_emisor": _field("20000000001"),
            "tipo": _field("01"),
            "serie": _field("F001"),
            "numero": _field("123"),
        },
        document_url=None,
    )


async def _summary_reading(pool: AsyncConnectionPool[AsyncConnection[Any]]) -> Reading:
    """Build a complete reading with a doubtful OCR total and today's date (R-K46)."""
    async with pool.connection() as conn:
        today = await owner_today(conn, TIMEZONE)
    return Reading(
        fields={
            "ruc_emisor": _field("20000000001"),
            "tipo": _field("01"),
            "serie": _field(SERIE),
            "numero": _field("123"),
            "total": Field(value="118.00", source="ocr", confidence=0.1),
            "fecha_emision": _field(today.isoformat()),
        },
        document_url=None,
    )


def _profile() -> str:
    """Return a profile id no other test uses, so tests cannot interfere."""
    return f"press-{uuid4().hex}"


def _press(
    invoice_id: int,
    action: str,
    profile_id: str,
    choice: int | None = None,
    menu: int | None = None,
) -> InboundMessage:
    """Build a canonical button press for the invoice, on menu 0 unless another is given."""
    if choice is not None and menu is None:
        menu = 0
    return InboundMessage(
        channel="whatsapp",
        external_id=f"ext-{uuid4().hex}",
        profile_id=profile_id,
        sender_role="owner",
        button_id=button_id(invoice_id, action, choice, menu),
        received_at=datetime.now(UTC),
    )


def _text(profile_id: str, text: str) -> InboundMessage:
    """Build a canonical text message for profile_id."""
    return InboundMessage(
        channel="whatsapp",
        external_id=f"ext-{uuid4().hex}",
        profile_id=profile_id,
        sender_role="owner",
        text=text,
        received_at=datetime.now(UTC),
    )


async def _confirming_invoice(
    pool: AsyncConnectionPool[AsyncConnection[Any]],
    profile_id: str,
    rule_id: str,
    *,
    choices: tuple[str, ...] | None = None,
    menu: int = 0,
    answers: dict[str, Any] | None = None,
) -> int:
    """Create a CONFIRMING invoice waiting on rule_id, with the offered choices and menu."""
    async with pool.connection() as conn, conn.transaction():
        invoice_id = await create_invoice(conn, profile_id, "whatsapp")
        await set_flow(conn, invoice_id, FLOW)
        flow_data: dict[str, Any] = {}
        if choices is not None:
            flow_data["choices"] = list(choices)
            flow_data["menu"] = menu
        if answers is not None:
            flow_data["answers"] = answers
        if flow_data:
            await merge_flow_data(conn, invoice_id, flow_data)
        await set_state(conn, invoice_id, CONFIRMING, rule_id=rule_id)
    return invoice_id


async def _confirm_invalid_invoice(
    pool: AsyncConnectionPool[AsyncConnection[Any]], profile_id: str, rule_id: str
) -> int:
    """Create a CONFIRM_INVALID invoice waiting on rule_id (BR-V02, BR-V06)."""
    async with pool.connection() as conn, conn.transaction():
        invoice_id = await create_invoice(conn, profile_id, "whatsapp")
        await set_flow(conn, invoice_id, FLOW)
        await set_state(conn, invoice_id, CONFIRM_INVALID, rule_id=rule_id)
    return invoice_id


async def _park(
    pool: AsyncConnectionPool[AsyncConnection[Any]],
    invoice_id: int,
    waiting_state: str,
    waiting_rule_id: str,
) -> None:
    """Move the invoice to PENDING_USER, storing the state and rule it waited in (D94)."""
    async with pool.connection() as conn, conn.transaction():
        await set_state(conn, invoice_id, PENDING_USER, rule_id="BR-S08")
        await conn.execute(
            "UPDATE invoices SET waiting_state = %s, waiting_rule_id = %s WHERE id = %s",
            (waiting_state, waiting_rule_id, invoice_id),
        )


async def _extract_failed_invoice(
    pool: AsyncConnectionPool[AsyncConnection[Any]],
    profile_id: str,
    reading: Reading,
) -> int:
    """Create an EXTRACT_FAILED invoice waiting on BR-E01 with its partial reading (D188)."""
    async with pool.connection() as conn, conn.transaction():
        invoice_id = await create_invoice(conn, profile_id, "whatsapp")
        await save_reading(conn, invoice_id, reading)
        await set_state(conn, invoice_id, EXTRACT_FAILED, rule_id=RULE_UNREADABLE)
    return invoice_id


async def _invoice_in(
    pool: AsyncConnectionPool[AsyncConnection[Any]],
    profile_id: str,
    state: str,
    rule_id: str | None = None,
) -> int:
    """Create an invoice in state, waiting on rule_id when one is given."""
    async with pool.connection() as conn, conn.transaction():
        invoice_id = await create_invoice(conn, profile_id, "whatsapp")
        await set_flow(conn, invoice_id, FLOW)
        await set_state(conn, invoice_id, state, rule_id=rule_id)
    return invoice_id


async def _waiting_invoice(pool: AsyncConnectionPool[AsyncConnection[Any]], profile_id: str) -> int:
    """Create a BR-D06 invoice in CONFIRMING and return its id."""
    return await _confirming_invoice(pool, profile_id, RULE_CAP)


async def _batched_invoice(
    pool: AsyncConnectionPool[AsyncConnection[Any]],
    profile_id: str,
    tmp_path: Path,
) -> tuple[int, Path]:
    """Create a BATCHED invoice with a prepared batch and one synthetic photo."""
    photo = tmp_path / f"{uuid4().hex}.jpg"
    photo.write_bytes(b"\xff\xd8\xff synthetic photo\n")
    async with pool.connection() as conn, conn.transaction():
        invoice_id = await create_invoice(conn, profile_id, "whatsapp")
        await set_flow(conn, invoice_id, FLOW)
        await set_state(conn, invoice_id, BATCHED, rule_id=RULE_BATCHED)
        await open_batch(conn, invoice_id, FLOW, "prepared")
        await add_file(
            conn,
            invoice_id,
            FileRecord(
                kind="photo",
                local_path=str(photo),
                remote_ref=None,
                sha256=hashlib.sha256(photo.read_bytes()).hexdigest(),
                size=photo.stat().st_size,
            ),
        )
    return invoice_id, photo


async def _done_invoice(
    pool: AsyncConnectionPool[AsyncConnection[Any]],
    profile_id: str,
    *,
    batch_state: str | None = None,
    with_mail_job: bool = False,
    flow: str = FLOW,
) -> int:
    """Create a DONE BR-D13 invoice with a reading and folder, optionally a batch and mail job."""
    async with pool.connection() as conn, conn.transaction():
        invoice_id = await create_invoice(conn, profile_id, "whatsapp")
        await save_reading(conn, invoice_id, _reading())
        await set_flow(conn, invoice_id, flow)
        await set_state(conn, invoice_id, DONE, rule_id=RULE_INBOX)
        await merge_flow_data(conn, invoice_id, {"folder": FOLDER, MAIL_TO_KEY: MAIL_TO})
        if batch_state is not None:
            batch_id = await open_batch(conn, invoice_id, FLOW, "prepared")
            await set_batch_state(conn, batch_id, batch_state)
        if with_mail_job:
            await add_mail_job(conn, uuid4().hex, invoice_id)
    return invoice_id


async def _prepared_laptop_invoice(pool: AsyncConnectionPool[AsyncConnection[Any]], profile_id: str) -> int:
    """Create a BATCHED laptop invoice whose batch is prepared, with a reading and folder."""
    async with pool.connection() as conn, conn.transaction():
        invoice_id = await create_invoice(conn, profile_id, "whatsapp")
        await save_reading(conn, invoice_id, _reading())
        await set_flow(conn, invoice_id, FLOW)
        await set_state(conn, invoice_id, BATCHED, rule_id=RULE_BATCHED)
        await merge_flow_data(conn, invoice_id, {"folder": FOLDER, MAIL_TO_KEY: MAIL_TO})
        await open_batch(conn, invoice_id, FLOW, "prepared")
    return invoice_id


async def test_arrived_links_the_filed_folder(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-7.18, BR-D10: [Ya llegó] answers with the folder's link."""
    profile_id = _profile()
    invoice_id = await _prepared_laptop_invoice(db_pool, profile_id)
    url = "https://example.com/folder"
    async with db_pool.connection() as conn, conn.transaction():
        await merge_flow_data(conn, invoice_id, {"folder_url": url})

    await _press_once(db_pool, invoice_id, ARRIVED_ACTION, profile_id)

    async with db_pool.connection() as conn:
        cur = await conn.execute(
            """SELECT payload_json->'links'->0->>'url' FROM outbox
            WHERE "to" = %s AND payload_json->>'rule_id' = 'BR-D10'""",
            (profile_id,),
        )
        assert await cur.fetchone() == (url,)


async def _invoice_row(conn: AsyncConnection[Any], invoice_id: int) -> tuple[str, str | None]:
    """Return the invoice's ``(state, rule_id)``."""
    cur = await conn.execute("SELECT state, rule_id FROM invoices WHERE id = %s", (invoice_id,))
    row = await cur.fetchone()
    assert row is not None
    return str(row[0]), None if row[1] is None else str(row[1])


async def _waiting_row(conn: AsyncConnection[Any], invoice_id: int) -> tuple[str | None, str | None]:
    """Return the invoice's ``(waiting_state, waiting_rule_id)``."""
    cur = await conn.execute(
        "SELECT waiting_state, waiting_rule_id FROM invoices WHERE id = %s",
        (invoice_id,),
    )
    row = await cur.fetchone()
    assert row is not None
    return row[0], row[1]


async def _jobs(conn: AsyncConnection[Any], invoice_id: int) -> list[str]:
    """Return the steps of the invoice's queued jobs, in insertion order."""
    cur = await conn.execute("SELECT step FROM jobs WHERE invoice_id = %s ORDER BY id", (invoice_id,))
    return [str(step) for (step,) in await cur.fetchall()]


async def _texts(conn: AsyncConnection[Any], profile_id: str) -> list[tuple[str | None, str]]:
    """Return the outbox's ``(rule_id, text)`` rows for profile_id, oldest first."""
    cur = await conn.execute(
        """
        SELECT payload_json->>'rule_id', payload_json->>'text'
        FROM outbox
        WHERE "to" = %s
        ORDER BY id
        """,
        (profile_id,),
    )
    return [(rule_id, str(text)) for rule_id, text in await cur.fetchall()]


async def _messages(conn: AsyncConnection[Any], profile_id: str) -> list[tuple[str | None, str, Any]]:
    """Return the outbox's ``(rule_id, text, buttons)`` rows for profile_id, oldest first."""
    cur = await conn.execute(
        """
        SELECT payload_json->>'rule_id', payload_json->>'text', payload_json->'buttons'
        FROM outbox
        WHERE "to" = %s
        ORDER BY id
        """,
        (profile_id,),
    )
    return [(rule_id, str(text), buttons) for rule_id, text, buttons in await cur.fetchall()]


async def test_continue_stores_the_cap_answer_and_reroutes(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-D06: [Continuar] stores cap_ok, sets ROUTING and queues a route job."""
    profile_id = _profile()
    invoice_id = await _waiting_invoice(db_pool, profile_id)
    async with db_pool.connection() as conn, conn.transaction():
        await save_reading(conn, invoice_id, _reading())
    msg = _press(invoice_id, "continue", profile_id)

    async with db_pool.connection() as conn:
        result = await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        invoice = await _invoice_row(conn, invoice_id)
        flow_data = await load_flow_data(conn, invoice_id)
        jobs = await _jobs(conn, invoice_id)
        texts = await _texts(conn, profile_id)

    assert result.status == "stored"
    assert result.invoice_id == invoice_id
    assert flow_data["answers"]["cap_ok"] is True
    assert flow_data["answers"]["cap_total"] == _reading().value(
        "total"
    )  # R-7.13: the total the sender accepted
    assert invoice == (ROUTING, RULE_CAP)
    assert jobs == ["route"]
    assert texts == []


async def test_pick_stores_the_chosen_flow_and_reroutes(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-R03: [pick] choice 1 stores the second candidate, sets ROUTING and queues a route job."""
    profile_id = _profile()
    invoice_id = await _confirming_invoice(db_pool, profile_id, RULE_ASK, choices=FLOW_CHOICES)
    msg = _press(invoice_id, "pick", profile_id, choice=1)

    async with db_pool.connection() as conn:
        result = await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        invoice = await _invoice_row(conn, invoice_id)
        flow_data = await load_flow_data(conn, invoice_id)
        jobs = await _jobs(conn, invoice_id)
        texts = await _texts(conn, profile_id)

    assert result.status == "stored"
    assert result.invoice_id == invoice_id
    assert flow_data["answers"]["flow"] == FLOW_CHOICES[1]
    assert invoice == (ROUTING, RULE_ASK)
    assert jobs == ["route"]
    assert texts == []


async def test_pick_on_a_buyer_question_is_stale(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-S02: [pick] on a BR-R04 invoice answers BR-S02 and changes nothing."""
    profile_id = _profile()
    invoice_id = await _confirming_invoice(db_pool, profile_id, RULE_BUYER)
    msg = _press(invoice_id, "pick", profile_id, choice=0)

    async with db_pool.connection() as conn:
        result = await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        invoice = await _invoice_row(conn, invoice_id)
        flow_data = await load_flow_data(conn, invoice_id)
        jobs = await _jobs(conn, invoice_id)
        texts = await _texts(conn, profile_id)

    assert result.status == "stored"
    assert invoice == (CONFIRMING, RULE_BUYER)
    assert "answers" not in flow_data
    assert jobs == []
    assert texts == [("BR-S02", MESSAGES["BR-S02"].format(id=invoice_id, state_desc=state_desc(CONFIRMING)))]


async def test_pick_on_a_parked_br_r03_invoice_resumes_and_reroutes(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D94: a [pick] on an invoice parked from BR-R03 unparks it and routes with answers.flow."""
    profile_id = _profile()
    invoice_id = await _confirming_invoice(db_pool, profile_id, RULE_ASK, choices=FLOW_CHOICES)
    await _park(db_pool, invoice_id, CONFIRMING, RULE_ASK)
    msg = _press(invoice_id, "pick", profile_id, choice=1)

    async with db_pool.connection() as conn:
        result = await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        invoice = await _invoice_row(conn, invoice_id)
        waiting = await _waiting_row(conn, invoice_id)
        flow_data = await load_flow_data(conn, invoice_id)
        jobs = await _jobs(conn, invoice_id)
        texts = await _texts(conn, profile_id)

    assert result.status == "stored"
    assert result.invoice_id == invoice_id
    assert flow_data["answers"]["flow"] == FLOW_CHOICES[1]
    assert invoice == (ROUTING, RULE_ASK)
    assert waiting == (None, None)
    assert jobs == ["route"]
    assert texts == []


async def test_pick_out_of_range_on_a_parked_br_r03_invoice_stays_parked(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D94, BR-S02: an out-of-range [pick] on an invoice parked from BR-R03 leaves it parked."""
    profile_id = _profile()
    invoice_id = await _confirming_invoice(db_pool, profile_id, RULE_ASK, choices=FLOW_CHOICES)
    await _park(db_pool, invoice_id, CONFIRMING, RULE_ASK)
    msg = _press(invoice_id, "pick", profile_id, choice=7)

    async with db_pool.connection() as conn:
        result = await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        invoice = await _invoice_row(conn, invoice_id)
        waiting = await _waiting_row(conn, invoice_id)
        flow_data = await load_flow_data(conn, invoice_id)
        jobs = await _jobs(conn, invoice_id)
        texts = await _texts(conn, profile_id)

    assert result.status == "stored"
    assert result.invoice_id is None
    assert invoice == (PENDING_USER, "BR-S08")
    assert waiting == (CONFIRMING, RULE_ASK)
    assert "answers" not in flow_data
    assert jobs == []
    assert texts == [
        ("BR-S02", MESSAGES["BR-S02"].format(id=invoice_id, state_desc=state_desc(PENDING_USER)))
    ]


async def test_pick_from_another_menu_on_a_parked_br_r03_invoice_stays_parked(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D94, BR-S02: a [pick] from another menu on a parked BR-R03 invoice leaves it parked."""
    profile_id = _profile()
    invoice_id = await _confirming_invoice(db_pool, profile_id, RULE_ASK, choices=FLOW_CHOICES)
    await _park(db_pool, invoice_id, CONFIRMING, RULE_ASK)
    msg = _press(invoice_id, "pick", profile_id, choice=0, menu=5)

    async with db_pool.connection() as conn:
        result = await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        invoice = await _invoice_row(conn, invoice_id)
        waiting = await _waiting_row(conn, invoice_id)
        flow_data = await load_flow_data(conn, invoice_id)
        jobs = await _jobs(conn, invoice_id)
        texts = await _texts(conn, profile_id)

    assert result.status == "stored"
    assert result.invoice_id is None
    assert invoice == (PENDING_USER, "BR-S08")
    assert waiting == (CONFIRMING, RULE_ASK)
    assert "answers" not in flow_data
    assert jobs == []
    assert texts == [
        ("BR-S02", MESSAGES["BR-S02"].format(id=invoice_id, state_desc=state_desc(PENDING_USER)))
    ]


async def test_pick_in_range_on_a_parked_br_r03_invoice_resumes(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D94, BR-S02: an in-range [pick] on a parked BR-R03 invoice resumes it and stores the flow."""
    profile_id = _profile()
    invoice_id = await _confirming_invoice(db_pool, profile_id, RULE_ASK, choices=FLOW_CHOICES)
    await _park(db_pool, invoice_id, CONFIRMING, RULE_ASK)
    msg = _press(invoice_id, "pick", profile_id, choice=0)

    async with db_pool.connection() as conn:
        result = await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        invoice = await _invoice_row(conn, invoice_id)
        waiting = await _waiting_row(conn, invoice_id)
        flow_data = await load_flow_data(conn, invoice_id)
        jobs = await _jobs(conn, invoice_id)

    assert result.status == "stored"
    assert result.invoice_id == invoice_id
    assert flow_data["answers"]["flow"] == FLOW_CHOICES[0]
    assert invoice == (ROUTING, RULE_ASK)
    assert waiting == (None, None)
    assert jobs == ["route"]


async def test_yes_on_a_parked_br_r03_invoice_is_stale_and_stays_parked(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-S02: a [Sí] on an invoice parked from BR-R03 answers BR-S02 and leaves it parked."""
    profile_id = _profile()
    invoice_id = await _confirming_invoice(db_pool, profile_id, RULE_ASK)
    await _park(db_pool, invoice_id, CONFIRMING, RULE_ASK)
    msg = _press(invoice_id, "yes", profile_id)

    async with db_pool.connection() as conn:
        result = await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        invoice = await _invoice_row(conn, invoice_id)
        waiting = await _waiting_row(conn, invoice_id)
        jobs = await _jobs(conn, invoice_id)
        texts = await _texts(conn, profile_id)

    assert result.status == "stored"
    assert result.invoice_id is None
    assert invoice == (PENDING_USER, "BR-S08")
    assert waiting == (CONFIRMING, RULE_ASK)
    assert jobs == []
    assert texts == [
        ("BR-S02", MESSAGES["BR-S02"].format(id=invoice_id, state_desc=state_desc(PENDING_USER)))
    ]


@pytest.mark.parametrize(("action", "buyer_ok"), [("yes", True), ("change", False)])
async def test_yes_and_change_store_the_buyer_answer(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
    action: str,
    buyer_ok: bool,
) -> None:
    """BR-R04: [Sí] stores buyer_ok true and [Cambiar] stores it false, then re-routes."""
    profile_id = _profile()
    invoice_id = await _buyer_invoice_with_reading(
        db_pool, profile_id, _ocr_buyer_reading(num_doc_adq="20000000001")
    )
    msg = _press(invoice_id, action, profile_id, choice=0, menu=0)

    async with db_pool.connection() as conn:
        result = await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        invoice = await _invoice_row(conn, invoice_id)
        flow_data = await load_flow_data(conn, invoice_id)
        jobs = await _jobs(conn, invoice_id)

    assert result.status == "stored"
    assert flow_data["answers"]["buyer_ok"] is buyer_ok
    assert invoice == (ROUTING, RULE_BUYER)
    assert jobs == ["route"]


def _doubtful_buyer_reading() -> Reading:
    """Build a reading whose buyer fields are inferred and below the review threshold (D215)."""
    doubtful = Field(value="20000000001", source="ocr", confidence=0.4, flag="inferred")
    return Reading(
        fields={
            "serie": _field(SERIE),
            "numero": _field(NUMERO),
            "num_doc_adq": doubtful,
            "tipo_doc_adq": replace(doubtful, value="6"),
        },
        document_url=None,
    )


async def _buyer_invoice_with_reading(
    pool: AsyncConnectionPool[AsyncConnection[Any]], profile_id: str, reading: Reading
) -> int:
    """Create a BR-R04 invoice that holds reading and asked about its buyer number on menu 0."""
    buyer = reading.fields.get("num_doc_adq")
    invoice_id = await _confirming_invoice(
        pool, profile_id, RULE_BUYER, choices=(buyer.value if buyer else "",), menu=0
    )
    async with pool.connection() as conn, conn.transaction():
        await save_reading(conn, invoice_id, reading)
    return invoice_id


async def test_yes_confirms_the_buyer_fields_in_the_reposted_summary(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D215: after [Sí] the buyer fields are user-sourced and the summary no longer doubts them."""
    profile_id = _profile()
    invoice_id = await _buyer_invoice_with_reading(db_pool, profile_id, _doubtful_buyer_reading())
    cfg = load_config(EXAMPLE_CONFIG)

    async with db_pool.connection() as conn:
        await handle_inbound(
            conn,
            _press(invoice_id, "yes", profile_id, choice=0, menu=0),
            max_queued_per_sender=MAX_QUEUED,
            media_max_bytes=MEDIA_MAX_BYTES,
            timezone=TIMEZONE,
        )
        reading = await load_reading(conn, invoice_id)
    async with db_pool.connection() as conn, conn.transaction():
        await save_summary_inputs(conn, invoice_id, rule_id="BR-R01", extra_lines=())
        await post_summary(conn, cfg, invoice_id)
    async with db_pool.connection() as conn:
        summary = (await _texts(conn, profile_id))[-1][1]

    assert reading is not None
    for name in ("num_doc_adq", "tipo_doc_adq"):
        assert reading.fields[name] == Field(
            _doubtful_buyer_reading().fields[name].value, "user", FULL_CONFIDENCE
        )
    assert "ℹ️ Deducido" not in summary
    assert "documento del cliente" not in summary


async def test_yes_does_not_invent_a_missing_buyer_field(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D215: [Sí] confirms only the buyer fields the reading has."""
    profile_id = _profile()
    invoice_id = await _buyer_invoice_with_reading(db_pool, profile_id, _reading())

    async with db_pool.connection() as conn:
        await handle_inbound(
            conn,
            _press(invoice_id, "yes", profile_id, choice=0, menu=0),
            max_queued_per_sender=MAX_QUEUED,
            media_max_bytes=MEDIA_MAX_BYTES,
            timezone=TIMEZONE,
        )
        reading = await load_reading(conn, invoice_id)

    assert reading == _reading()


async def _press_yes_and_load(
    pool: AsyncConnectionPool[AsyncConnection[Any]], profile_id: str, invoice_id: int
) -> Reading:
    """Press [Sí] on invoice_id and return its stored reading."""
    async with pool.connection() as conn:
        await handle_inbound(
            conn,
            _press(invoice_id, "yes", profile_id, choice=0, menu=0),
            max_queued_per_sender=MAX_QUEUED,
            media_max_bytes=MEDIA_MAX_BYTES,
            timezone=TIMEZONE,
        )
        reading = await load_reading(conn, invoice_id)
    assert reading is not None
    return reading


def _ocr_buyer_reading(**buyer: str) -> Reading:
    """Build a reading with the given buyer fields read by ocr at 0.7."""
    fields = {"serie": _field(SERIE), "numero": _field(NUMERO)}
    for name, value in buyer.items():
        fields[name] = Field(value, "ocr", 0.7, "inferred" if name == "tipo_doc_adq" else None)
    return Reading(fields=fields, document_url=None)


async def test_yes_confirms_a_buyer_type_that_matches_the_number(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-R04, D220: [Sí] confirms the number and a type that is the number's type."""
    profile_id = _profile()
    reading_in = _ocr_buyer_reading(num_doc_adq="20000000001", tipo_doc_adq="6")
    invoice_id = await _buyer_invoice_with_reading(db_pool, profile_id, reading_in)

    reading = await _press_yes_and_load(db_pool, profile_id, invoice_id)

    assert reading.fields["num_doc_adq"] == Field("20000000001", "user", FULL_CONFIDENCE)
    assert reading.fields["tipo_doc_adq"] == Field("6", "user", FULL_CONFIDENCE)


@pytest.mark.parametrize(("tipo", "num_doc"), [("4", "AB1234567"), ("7", "X123")])
async def test_yes_confirms_a_ce_or_passport_buyer_type(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
    tipo: str,
    num_doc: str,
) -> None:
    """D226: [Sí] confirms a CE or passport number and its type."""
    profile_id = _profile()
    reading_in = _ocr_buyer_reading(num_doc_adq=num_doc, tipo_doc_adq=tipo)
    invoice_id = await _buyer_invoice_with_reading(db_pool, profile_id, reading_in)

    reading = await _press_yes_and_load(db_pool, profile_id, invoice_id)

    assert reading.fields["num_doc_adq"] == Field(num_doc, "user", FULL_CONFIDENCE)
    assert reading.fields["tipo_doc_adq"] == Field(tipo, "user", FULL_CONFIDENCE)


async def test_yes_keeps_a_ruc_buyer_type_on_a_dni_number(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D226: [Sí] confirms a DNI-shaped number but leaves a RUC type as read."""
    profile_id = _profile()
    reading_in = _ocr_buyer_reading(num_doc_adq="40000000", tipo_doc_adq="6")
    invoice_id = await _buyer_invoice_with_reading(db_pool, profile_id, reading_in)

    reading = await _press_yes_and_load(db_pool, profile_id, invoice_id)

    assert reading.fields["num_doc_adq"] == Field("40000000", "user", FULL_CONFIDENCE)
    assert reading.fields["tipo_doc_adq"] == reading_in.fields["tipo_doc_adq"]


async def test_yes_keeps_a_buyer_type_that_does_not_match_the_number(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-R04, D220: [Sí] confirms the number but leaves a mismatched type as read."""
    profile_id = _profile()
    reading_in = _ocr_buyer_reading(num_doc_adq="20000000001", tipo_doc_adq="1")
    invoice_id = await _buyer_invoice_with_reading(db_pool, profile_id, reading_in)

    reading = await _press_yes_and_load(db_pool, profile_id, invoice_id)

    assert reading.fields["num_doc_adq"] == Field("20000000001", "user", FULL_CONFIDENCE)
    assert reading.fields["tipo_doc_adq"] == reading_in.fields["tipo_doc_adq"]


async def test_yes_with_only_a_buyer_number_confirms_it(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-R04, D220: [Sí] confirms a number alone and adds no type."""
    profile_id = _profile()
    reading_in = _ocr_buyer_reading(num_doc_adq="20000000001")
    invoice_id = await _buyer_invoice_with_reading(db_pool, profile_id, reading_in)

    reading = await _press_yes_and_load(db_pool, profile_id, invoice_id)

    assert reading.fields["num_doc_adq"] == Field("20000000001", "user", FULL_CONFIDENCE)
    assert "tipo_doc_adq" not in reading.fields


async def test_yes_on_a_buyer_number_the_question_did_not_show_is_stale(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D226: [Sí] on the current menu whose number is not the reading's answers BR-S02, confirms nothing."""
    profile_id = _profile()
    invoice_id = await _confirming_invoice(db_pool, profile_id, RULE_BUYER, choices=("20000000001",), menu=0)
    reading_in = _ocr_buyer_reading(num_doc_adq="20000000002")
    async with db_pool.connection() as conn, conn.transaction():
        await save_reading(conn, invoice_id, reading_in)

    reading = await _press_yes_and_load(db_pool, profile_id, invoice_id)

    async with db_pool.connection() as conn:
        flow_data = await load_flow_data(conn, invoice_id)
        texts = await _texts(conn, profile_id)
    assert reading.fields == reading_in.fields
    assert "answers" not in flow_data
    assert texts == [("BR-S02", MESSAGES["BR-S02"].format(id=invoice_id, state_desc=state_desc(CONFIRMING)))]


async def test_yes_with_only_a_buyer_type_leaves_it_as_read(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-R04, D220: [Sí] does not confirm a type the sender never saw a number for."""
    profile_id = _profile()
    reading_in = _ocr_buyer_reading(tipo_doc_adq="6")
    invoice_id = await _buyer_invoice_with_reading(db_pool, profile_id, reading_in)

    reading = await _press_yes_and_load(db_pool, profile_id, invoice_id)

    assert reading.fields["tipo_doc_adq"] == reading_in.fields["tipo_doc_adq"]


async def test_change_leaves_the_buyer_fields_as_they_were(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D215: [Cambiar] does not confirm the buyer fields."""
    profile_id = _profile()
    invoice_id = await _buyer_invoice_with_reading(db_pool, profile_id, _doubtful_buyer_reading())

    async with db_pool.connection() as conn:
        await handle_inbound(
            conn,
            _press(invoice_id, "change", profile_id, choice=0, menu=0),
            max_queued_per_sender=MAX_QUEUED,
            media_max_bytes=MEDIA_MAX_BYTES,
            timezone=TIMEZONE,
        )
        reading = await load_reading(conn, invoice_id)

    assert reading == _doubtful_buyer_reading()


async def _press_on_buyer_invoice(
    pool: AsyncConnectionPool[AsyncConnection[Any]], profile_id: str, invoice_id: int, msg: InboundMessage
) -> tuple[tuple[str, str | None], list[tuple[str, str]], Reading | None, dict[str, Any]]:
    """Handle msg and return the invoice row, the texts sent, the reading and the flow data."""
    async with pool.connection() as conn:
        await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        return (
            await _invoice_row(conn, invoice_id),
            await _texts(conn, profile_id),
            await load_reading(conn, invoice_id),
            await load_flow_data(conn, invoice_id),
        )


async def test_yes_on_the_current_buyer_question_confirms_both_fields(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D226: the [Sí] of the question now asked confirms the buyer number and type as user."""
    profile_id = _profile()
    reading_in = _ocr_buyer_reading(num_doc_adq="20000000001", tipo_doc_adq="6")
    invoice_id = await _buyer_invoice_with_reading(db_pool, profile_id, reading_in)

    _, _, reading, flow_data = await _press_on_buyer_invoice(
        db_pool, profile_id, invoice_id, _press(invoice_id, "yes", profile_id, choice=0, menu=0)
    )

    assert reading is not None
    assert reading.fields["num_doc_adq"] == Field("20000000001", "user", FULL_CONFIDENCE)
    assert reading.fields["tipo_doc_adq"] == Field("6", "user", FULL_CONFIDENCE)
    assert flow_data["answers"]["buyer_ok"] is True


async def test_yes_from_an_older_buyer_question_is_stale(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D226, BR-S02: an old [Sí] after an edit re-asked BR-R04 (menu 1) confirms nothing."""
    profile_id = _profile()
    reading_in = _ocr_buyer_reading(num_doc_adq="20000000002", tipo_doc_adq="6")
    invoice_id = await _confirming_invoice(db_pool, profile_id, RULE_BUYER, choices=("20000000002",), menu=1)
    async with db_pool.connection() as conn, conn.transaction():
        await save_reading(conn, invoice_id, reading_in)

    invoice, texts, reading, flow_data = await _press_on_buyer_invoice(
        db_pool, profile_id, invoice_id, _press(invoice_id, "yes", profile_id, choice=0, menu=0)
    )

    assert reading == reading_in
    assert "answers" not in flow_data
    assert invoice == (CONFIRMING, RULE_BUYER)
    assert [rule for rule, _ in texts] == ["BR-S02"]


async def test_yes_without_a_menu_number_is_stale(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D226, BR-S02: a [Sí] sent before the deploy (no menu number) confirms nothing."""
    profile_id = _profile()
    reading_in = _ocr_buyer_reading(num_doc_adq="20000000001", tipo_doc_adq="6")
    invoice_id = await _buyer_invoice_with_reading(db_pool, profile_id, reading_in)

    invoice, texts, reading, flow_data = await _press_on_buyer_invoice(
        db_pool, profile_id, invoice_id, _press(invoice_id, "yes", profile_id)
    )

    assert reading == reading_in
    assert "answers" not in flow_data
    assert invoice == (CONFIRMING, RULE_BUYER)
    assert [rule for rule, _ in texts] == ["BR-S02"]


async def test_change_on_the_current_buyer_question_asks_for_the_change(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D226: the [Cambiar] of the question now asked stores buyer_ok false and re-routes."""
    profile_id = _profile()
    invoice_id = await _buyer_invoice_with_reading(db_pool, profile_id, _doubtful_buyer_reading())

    invoice, _, reading, flow_data = await _press_on_buyer_invoice(
        db_pool, profile_id, invoice_id, _press(invoice_id, "change", profile_id, choice=0, menu=0)
    )

    assert reading == _doubtful_buyer_reading()
    assert flow_data["answers"]["buyer_ok"] is False
    assert invoice == (ROUTING, RULE_BUYER)


async def test_brand_with_an_out_of_range_choice_is_stale(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-R09: [brand] choice 5 of 2 answers BR-S02 and changes nothing."""
    profile_id = _profile()
    invoice_id = await _confirming_invoice(db_pool, profile_id, RULE_BRAND, choices=FLOW_CHOICES)
    msg = _press(invoice_id, "brand", profile_id, choice=5)

    async with db_pool.connection() as conn:
        result = await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        invoice = await _invoice_row(conn, invoice_id)
        flow_data = await load_flow_data(conn, invoice_id)
        jobs = await _jobs(conn, invoice_id)
        texts = await _texts(conn, profile_id)

    assert result.status == "stored"
    assert invoice == (CONFIRMING, RULE_BRAND)
    assert "answers" not in flow_data
    assert jobs == []
    assert texts == [("BR-S02", MESSAGES["BR-S02"].format(id=invoice_id, state_desc=state_desc(CONFIRMING)))]


async def test_brand_from_an_older_menu_is_stale(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-3.5, BR-S02: [brand] on menu 0 when menu 1 was asked answers BR-S02 and changes nothing."""
    profile_id = _profile()
    invoice_id = await _confirming_invoice(db_pool, profile_id, RULE_BRAND, choices=FLOW_CHOICES, menu=1)
    msg = _press(invoice_id, "brand", profile_id, choice=0, menu=0)

    async with db_pool.connection() as conn:
        result = await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        invoice = await _invoice_row(conn, invoice_id)
        flow_data = await load_flow_data(conn, invoice_id)
        jobs = await _jobs(conn, invoice_id)
        texts = await _texts(conn, profile_id)

    assert result.status == "stored"
    assert invoice == (CONFIRMING, RULE_BRAND)
    assert "answers" not in flow_data
    assert jobs == []
    assert texts == [("BR-S02", MESSAGES["BR-S02"].format(id=invoice_id, state_desc=state_desc(CONFIRMING)))]


async def test_brand_from_the_current_menu_is_taken(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-3.5, BR-S02: [brand] on the menu just asked stores its choice and re-routes."""
    profile_id = _profile()
    invoice_id = await _confirming_invoice(db_pool, profile_id, RULE_BRAND, choices=FLOW_CHOICES, menu=1)
    msg = _press(invoice_id, "brand", profile_id, choice=0, menu=1)

    async with db_pool.connection() as conn:
        result = await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        invoice = await _invoice_row(conn, invoice_id)
        flow_data = await load_flow_data(conn, invoice_id)
        jobs = await _jobs(conn, invoice_id)
        texts = await _texts(conn, profile_id)

    assert result.status == "stored"
    assert flow_data["answers"]["comercio"] == FLOW_CHOICES[0]
    assert invoice == (ROUTING, RULE_BRAND)
    assert jobs == ["route"]
    assert texts == []


async def test_pick_from_an_older_menu_is_stale(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-3.5, BR-S02: [pick] on menu 0 of the BR-R09 invoice answers BR-S02 and changes nothing."""
    profile_id = _profile()
    invoice_id = await _confirming_invoice(db_pool, profile_id, RULE_BRAND, choices=FLOW_CHOICES, menu=1)
    msg = _press(invoice_id, "pick", profile_id, choice=0, menu=0)

    async with db_pool.connection() as conn:
        result = await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        invoice = await _invoice_row(conn, invoice_id)
        flow_data = await load_flow_data(conn, invoice_id)
        jobs = await _jobs(conn, invoice_id)
        texts = await _texts(conn, profile_id)

    assert result.status == "stored"
    assert invoice == (CONFIRMING, RULE_BRAND)
    assert "answers" not in flow_data
    assert jobs == []
    assert texts == [("BR-S02", MESSAGES["BR-S02"].format(id=invoice_id, state_desc=state_desc(CONFIRMING)))]


async def test_an_answer_keeps_the_answers_stored_before_it(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D92: a later flow answer keeps the buyer_ok stored before it."""
    profile_id = _profile()
    invoice_id = await _buyer_invoice_with_reading(
        db_pool, profile_id, _ocr_buyer_reading(num_doc_adq="20000000001")
    )
    async with db_pool.connection() as conn:
        await handle_inbound(
            conn,
            _press(invoice_id, "yes", profile_id, choice=0, menu=0),
            max_queued_per_sender=MAX_QUEUED,
            media_max_bytes=MEDIA_MAX_BYTES,
            timezone=TIMEZONE,
        )

    async with db_pool.connection() as conn, conn.transaction():
        await merge_flow_data(conn, invoice_id, {"choices": list(FLOW_CHOICES), "menu": 0})
        await set_state(conn, invoice_id, CONFIRMING, rule_id=RULE_ASK)

    async with db_pool.connection() as conn:
        await handle_inbound(
            conn,
            _press(invoice_id, "pick", profile_id, choice=0),
            max_queued_per_sender=MAX_QUEUED,
            media_max_bytes=MEDIA_MAX_BYTES,
            timezone=TIMEZONE,
        )
        flow_data = await load_flow_data(conn, invoice_id)

    assert flow_data["answers"] == {"buyer_ok": True, "flow": FLOW_CHOICES[0]}


async def test_cancel_cancels_the_invoice_and_replies(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-7.13, BR-D06: [Cancelar] moves the invoice to CANCELLED and sends one reply."""
    profile_id = _profile()
    invoice_id = await _waiting_invoice(db_pool, profile_id)
    msg = _press(invoice_id, "cancel", profile_id)

    async with db_pool.connection() as conn:
        result = await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        invoice = await _invoice_row(conn, invoice_id)
        jobs = await _jobs(conn, invoice_id)
        texts = await _texts(conn, profile_id)

    assert result.status == "stored"
    assert result.invoice_id == invoice_id
    assert invoice == ("CANCELLED", RULE_CAP)
    assert jobs == []
    assert texts == [(None, CANCELLED_BY_USER.format(id=invoice_id))]


async def test_cancel_in_fetching_docs_cancels_the_invoice(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-D06: [Cancelar] in FETCHING_DOCS moves the invoice to CANCELLED and replies."""
    profile_id = _profile()
    invoice_id = await _invoice_in(db_pool, profile_id, FETCHING_DOCS)
    msg = _press(invoice_id, "cancel", profile_id)

    async with db_pool.connection() as conn:
        result = await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        invoice = await _invoice_row(conn, invoice_id)
        jobs = await _jobs(conn, invoice_id)
        texts = await _texts(conn, profile_id)

    assert result.status == "stored"
    assert result.invoice_id == invoice_id
    assert invoice == ("CANCELLED", RULE_CAP)
    assert jobs == []
    assert texts == [(None, CANCELLED_BY_USER.format(id=invoice_id))]


async def test_edit_in_fetching_docs_sends_the_picker_with_doubtful_fields_first(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D215: [Corregir] in FETCHING_DOCS sends the picker, the doubtful fields first, and changes no state."""
    profile_id = _profile()
    cfg = load_config(EXAMPLE_CONFIG)
    invoice_id = await _invoice_in(db_pool, profile_id, FETCHING_DOCS)
    fields = dict(_partial_reading().fields)
    fields["total"] = Field(value="10.00", source="ocr", confidence=0.1)
    async with db_pool.connection() as conn, conn.transaction():
        await save_reading(conn, invoice_id, Reading(fields=fields, document_url=None))
        await save_summary_inputs(conn, invoice_id, rule_id="BR-R01", extra_lines=())
        assert await post_summary(conn, cfg, invoice_id)
    msg = _press(invoice_id, "edit", profile_id)
    setup = field_ask_setup(cfg)
    roles = IntakeRoles(reprocess_min_interval_s=0, field_ask=setup)

    async with db_pool.connection() as conn:
        result = await handle_inbound(
            conn,
            msg,
            max_queued_per_sender=MAX_QUEUED,
            media_max_bytes=MEDIA_MAX_BYTES,
            timezone=TIMEZONE,
            roles=roles,
        )
        invoice = await _invoice_row(conn, invoice_id)
        jobs = await _jobs(conn, invoice_id)
        messages = await _messages(conn, profile_id)

    first = ["total", "fecha_emision"]
    rest = [name for name in ASKABLE_FIELDS if name not in first]
    expected = [
        *(button.id for button in field_buttons(invoice_id, [*first, *rest])),
        button_id(invoice_id, SUMMARY_ACTION),
    ]
    assert result.status == "stored"
    assert result.invoice_id == invoice_id
    assert invoice == (FETCHING_DOCS, None)
    assert jobs == []
    assert len(messages) == 2
    rule_id, text, buttons = messages[1]
    assert (rule_id, text) == (None, FIELD_PICK.format(id=invoice_id))
    assert [button["id"] for button in buttons] == expected


async def test_edit_in_done_is_stale(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-3.4, BR-S02: [Editar] in DONE answers BR-S02 and changes nothing."""
    profile_id = _profile()
    invoice_id = await _invoice_in(db_pool, profile_id, DONE)
    msg = _press(invoice_id, "edit", profile_id)

    async with db_pool.connection() as conn:
        result = await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        invoice = await _invoice_row(conn, invoice_id)
        jobs = await _jobs(conn, invoice_id)
        texts = await _texts(conn, profile_id)

    assert result.status == "stored"
    assert result.invoice_id is None
    assert invoice == (DONE, None)
    assert jobs == []
    assert texts == [("BR-S02", MESSAGES["BR-S02"].format(id=invoice_id, state_desc=state_desc(DONE)))]


async def test_ask_press_sends_br_e09_pins_the_field_and_stores_the_choices(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D215, BR-E09: a field press sends the prompt, pins the field and stores the choices."""
    profile_id = _profile()
    invoice_id = await _invoice_in(db_pool, profile_id, FETCHING_DOCS)
    reading = Reading(fields={"total": Field(value="10.00", source="ocr", confidence=0.1)}, document_url=None)
    async with db_pool.connection() as conn, conn.transaction():
        await save_reading(conn, invoice_id, reading)
    msg = _press(invoice_id, "ask", profile_id, choice=ASKABLE_FIELDS.index("total"), menu=0)
    roles = IntakeRoles(reprocess_min_interval_s=0, field_ask=field_ask_setup(load_config(EXAMPLE_CONFIG)))

    async with db_pool.connection() as conn:
        await handle_inbound(
            conn,
            msg,
            max_queued_per_sender=MAX_QUEUED,
            media_max_bytes=MEDIA_MAX_BYTES,
            timezone=TIMEZONE,
            roles=roles,
        )
        flow_data = await load_flow_data(conn, invoice_id)
        messages = await _messages(conn, profile_id)

    text, buttons = field_prompt(invoice_id, "total", reading, ["10.00"], flow_data["field_menu"])
    assert flow_data["editing"] == "total"
    assert flow_data["field_choices"] == ["10.00"]
    assert "choices" not in flow_data
    assert len(messages) == 1
    rule_id, sent_text, sent_buttons = messages[0]
    assert (rule_id, sent_text) == ("BR-E09", text)
    assert [button.title for button in buttons] == ["✅ 10.00", BUTTON_BACK]
    assert [button["id"] for button in sent_buttons] == [button.id for button in buttons]
    assert [button["title"] for button in sent_buttons] == ["✅ 10.00", BUTTON_BACK]


async def test_volver_press_after_ask_sends_the_picker_and_makes_the_value_press_stale(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-K46, D215, BR-S02: BR-E09's Volver sends the picker, unpins the field and stales its value button."""
    profile_id = _profile()
    invoice_id = await _invoice_in(db_pool, profile_id, FETCHING_DOCS)
    reading = Reading(fields={"total": Field(value="10.00", source="ocr", confidence=0.1)}, document_url=None)
    async with db_pool.connection() as conn, conn.transaction():
        await save_reading(conn, invoice_id, reading)
    roles = IntakeRoles(reprocess_min_interval_s=0, field_ask=field_ask_setup(load_config(EXAMPLE_CONFIG)))
    ask_msg = _press(invoice_id, "ask", profile_id, choice=ASKABLE_FIELDS.index("total"), menu=0)

    async with db_pool.connection() as conn:
        await handle_inbound(
            conn,
            ask_msg,
            max_queued_per_sender=MAX_QUEUED,
            media_max_bytes=MEDIA_MAX_BYTES,
            timezone=TIMEZONE,
            roles=roles,
        )
        messages = await _messages(conn, profile_id)

    _, _, ask_buttons = messages[0]
    back_id = next(button["id"] for button in ask_buttons if button["title"] == BUTTON_BACK)
    value_id = next(button["id"] for button in ask_buttons if button["title"] != BUTTON_BACK)
    back_msg = ask_msg.model_copy(update={"external_id": f"ext-{uuid4().hex}", "button_id": back_id})

    async with db_pool.connection() as conn:
        await handle_inbound(
            conn,
            back_msg,
            max_queued_per_sender=MAX_QUEUED,
            media_max_bytes=MEDIA_MAX_BYTES,
            timezone=TIMEZONE,
            roles=roles,
        )
        editing = await editing_field(conn, invoice_id)
        messages = await _messages(conn, profile_id)

    picker_text, _ = picker(invoice_id, [])
    assert editing is None
    assert len(messages) == 2
    rule_id, sent_text, _ = messages[-1]
    assert (rule_id, sent_text) == (None, picker_text)

    stale_msg = back_msg.model_copy(update={"external_id": f"ext-{uuid4().hex}", "button_id": value_id})
    async with db_pool.connection() as conn:
        await handle_inbound(
            conn,
            stale_msg,
            max_queued_per_sender=MAX_QUEUED,
            media_max_bytes=MEDIA_MAX_BYTES,
            timezone=TIMEZONE,
            roles=roles,
        )
        invoice = await _invoice_row(conn, invoice_id)
        editing = await editing_field(conn, invoice_id)
        messages = await _messages(conn, profile_id)

    stale_rule, stale_text, _ = messages[-1]
    assert invoice == (FETCHING_DOCS, None)
    assert editing is None
    assert (stale_rule, stale_text) == (
        "BR-S02",
        MESSAGES["BR-S02"].format(id=invoice_id, state_desc=state_desc(FETCHING_DOCS)),
    )


async def test_volver_from_br_e09_on_a_failed_invoice_lists_the_unreadable_fields(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-K46, BR-E01: [Volver] on BR-E09 of an EXTRACT_FAILED invoice re-sends BR-E01 with its buttons."""
    profile_id = _profile()
    reading = _partial_reading()
    invoice_id = await _extract_failed_invoice(db_pool, profile_id, reading)
    await _handle_with_field_ask(
        db_pool, _press(invoice_id, "ask", profile_id, choice=ASKABLE_FIELDS.index("total"), menu=0)
    )
    await _handle_with_field_ask(db_pool, _press(invoice_id, EDIT_ACTION, profile_id))

    async with db_pool.connection() as conn:
        invoice = await _invoice_row(conn, invoice_id)
        messages = await _messages(conn, profile_id)

    assert invoice == (EXTRACT_FAILED, RULE_UNREADABLE)
    assert [rule_id for rule_id, _, _ in messages] == ["BR-E09", RULE_UNREADABLE]
    rule_id, text, buttons = messages[-1]
    assert (rule_id, text) == (RULE_UNREADABLE, unreadable_text(invoice_id, reading))
    assert buttons == [{"id": button.id, "title": button.title} for button in unreadable_buttons(invoice_id)]


async def test_summary_press_queues_the_summary_again_with_the_editable_buttons(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-K46, D215: the picker's Volver queues the summary again with an editable invoice's field buttons."""
    profile_id = _profile()
    cfg = load_config(EXAMPLE_CONFIG)
    invoice_id = await _invoice_in(db_pool, profile_id, FETCHING_DOCS)
    reading = await _summary_reading(db_pool)
    async with db_pool.connection() as conn, conn.transaction():
        await save_reading(conn, invoice_id, reading)
        await save_summary_inputs(conn, invoice_id, rule_id="BR-R01", extra_lines=())
        assert await post_summary(conn, cfg, invoice_id)

    await _handle_with_field_ask(db_pool, _press(invoice_id, SUMMARY_ACTION, profile_id))

    async with db_pool.connection() as conn:
        invoice = await _invoice_row(conn, invoice_id)
        flow_data = await load_flow_data(conn, invoice_id)
        messages = await _messages(conn, profile_id)

    assert invoice == (FETCHING_DOCS, None)
    assert flow_data[SUMMARY_KEY]["posted"] is True
    assert len(messages) == 2
    assert messages[1] == messages[0]
    _, _, buttons = messages[1]
    ask_total = button_id(invoice_id, ASK_ACTION, ASKABLE_FIELDS.index("total"), ASK_MENU)
    assert [button["id"] for button in buttons] == [
        ask_total,
        button_id(invoice_id, EDIT_ACTION),
        button_id(invoice_id, CANCEL_ACTION),
    ]


async def test_summary_press_without_saved_summary_ressends_the_picker(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-K46: pressing Volver with no saved summary inputs re-sends the picker instead of a dead button."""
    profile_id = _profile()
    invoice_id = await _invoice_in(db_pool, profile_id, FETCHING_DOCS)
    reading = await _summary_reading(db_pool)
    async with db_pool.connection() as conn, conn.transaction():
        await save_reading(conn, invoice_id, reading)

    await _handle_with_field_ask(db_pool, _press(invoice_id, SUMMARY_ACTION, profile_id))

    async with db_pool.connection() as conn:
        invoice = await _invoice_row(conn, invoice_id)
        flow_data = await load_flow_data(conn, invoice_id)
        messages = await _messages(conn, profile_id)
        today = await owner_today(conn, TIMEZONE)

    cfg = load_config(EXAMPLE_CONFIG)
    text, picker_buttons = picker(invoice_id, review_fields(reading, cfg.extraction, today))
    assert invoice == (FETCHING_DOCS, None)
    assert flow_data["editing"] is True
    assert len(messages) == 1
    rule_id, sent_text, buttons = messages[0]
    assert (rule_id, sent_text) == (None, text)
    assert [button["id"] for button in buttons] == [button.id for button in picker_buttons]


async def test_edit_picker_on_a_confirming_invoice_has_no_volver(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-K46: [Corregir] on a CONFIRMING invoice sends the picker without [Volver]."""
    profile_id = _profile()
    cfg = load_config(EXAMPLE_CONFIG)
    invoice_id = await _confirming_invoice(db_pool, profile_id, RULE_ASK, choices=FLOW_CHOICES)
    reading = await _summary_reading(db_pool)
    async with db_pool.connection() as conn, conn.transaction():
        await save_reading(conn, invoice_id, reading)
        await save_summary_inputs(conn, invoice_id, rule_id="BR-R01", extra_lines=())
        assert await post_summary(conn, cfg, invoice_id)

    await _handle_with_field_ask(db_pool, _press(invoice_id, EDIT_ACTION, profile_id))

    async with db_pool.connection() as conn:
        messages = await _messages(conn, profile_id)

    _, _, buttons = messages[-1]
    assert button_id(invoice_id, SUMMARY_ACTION) not in [button["id"] for button in buttons]
    assert len(buttons) == len(ASKABLE_FIELDS)


async def test_summary_press_on_a_done_invoice_is_stale(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-K46, BR-S02: pressing Volver to the summary on a DONE invoice answers BR-S02 and changes nothing."""
    profile_id = _profile()
    invoice_id = await _invoice_in(db_pool, profile_id, DONE)

    async with db_pool.connection() as conn:
        result = await handle_inbound(
            conn,
            _press(invoice_id, SUMMARY_ACTION, profile_id),
            max_queued_per_sender=MAX_QUEUED,
            media_max_bytes=MEDIA_MAX_BYTES,
            timezone=TIMEZONE,
        )
        invoice = await _invoice_row(conn, invoice_id)
        jobs = await _jobs(conn, invoice_id)
        texts = await _texts(conn, profile_id)

    assert result.status == "stored"
    assert result.invoice_id is None
    assert invoice == (DONE, None)
    assert jobs == []
    assert texts == [("BR-S02", MESSAGES["BR-S02"].format(id=invoice_id, state_desc=state_desc(DONE)))]


async def test_field_press_for_the_buyer_offers_only_the_senders_own_rucs(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-E09, D220: a num_doc_adq press offers the read value and the sender's own RUCs, no one else's."""
    cfg = load_config(EXAMPLE_CONFIG)
    mapped, unmapped = _profile(), _profile()
    setup = FieldAskSetup(
        own_rucs_by_profile={mapped: frozenset({cfg.owner.ruc})},
        tipos=tuple(cfg.extraction.supported_tipos),
        flows=cfg.flows,
        extraction=cfg.extraction,
        timezone=cfg.owner.timezone,
    )
    roles = IntakeRoles(reprocess_min_interval_s=0, field_ask=setup)
    read = "20999999999"
    choices: dict[str, list[str]] = {}
    for profile_id in (mapped, unmapped):
        invoice_id = await _invoice_in(db_pool, profile_id, FETCHING_DOCS)
        reading = Reading(
            fields={"num_doc_adq": Field(value=read, source="ocr", confidence=0.1)}, document_url=None
        )
        async with db_pool.connection() as conn, conn.transaction():
            await save_reading(conn, invoice_id, reading)
        msg = _press(invoice_id, "ask", profile_id, choice=ASKABLE_FIELDS.index("num_doc_adq"), menu=0)
        async with db_pool.connection() as conn:
            await handle_inbound(
                conn,
                msg,
                max_queued_per_sender=MAX_QUEUED,
                media_max_bytes=MEDIA_MAX_BYTES,
                timezone=TIMEZONE,
                roles=roles,
            )
            choices[profile_id] = (await load_flow_data(conn, invoice_id))["field_choices"]

    assert choices[mapped] == [read, cfg.owner.ruc]
    assert choices[unmapped] == [read]


async def test_ask_press_with_an_unknown_field_is_stale(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D215, BR-S02: an ask press whose choice indexes no askable field answers BR-S02."""
    profile_id = _profile()
    invoice_id = await _invoice_in(db_pool, profile_id, FETCHING_DOCS)
    msg = _press(invoice_id, "ask", profile_id, choice=9, menu=0)

    async with db_pool.connection() as conn:
        await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        flow_data = await load_flow_data(conn, invoice_id)
        texts = await _texts(conn, profile_id)

    assert "editing" not in flow_data
    assert texts == [
        ("BR-S02", MESSAGES["BR-S02"].format(id=invoice_id, state_desc=state_desc(FETCHING_DOCS)))
    ]


async def test_ask_press_in_done_is_stale(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D215, BR-S02: an ask press in DONE answers BR-S02 and changes nothing."""
    profile_id = _profile()
    invoice_id = await _invoice_in(db_pool, profile_id, DONE)
    msg = _press(invoice_id, "ask", profile_id, choice=0, menu=0)

    async with db_pool.connection() as conn:
        await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        invoice = await _invoice_row(conn, invoice_id)
        texts = await _texts(conn, profile_id)

    assert invoice == (DONE, None)
    assert texts == [("BR-S02", MESSAGES["BR-S02"].format(id=invoice_id, state_desc=state_desc(DONE)))]


async def test_value_press_on_a_pinned_total_confirms_it(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D215, BR-E09_ok: a value press on a pinned total confirms the stored value and clears the pin."""
    profile_id = _profile()
    invoice_id = await _invoice_in(db_pool, profile_id, FETCHING_DOCS)
    reading = Reading(fields={"total": Field(value="10.00", source="ocr", confidence=0.1)}, document_url=None)
    async with db_pool.connection() as conn, conn.transaction():
        await save_reading(conn, invoice_id, reading)
        await merge_flow_data(conn, invoice_id, {"field_choices": ["10.00"], "field_menu": 3})
        await mark_editing(conn, profile_id, invoice_id, "total")
    msg = _press(invoice_id, "value", profile_id, choice=0, menu=3)

    async with db_pool.connection() as conn:
        await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        invoice = await _invoice_row(conn, invoice_id)
        flow_data = await load_flow_data(conn, invoice_id)
        texts = await _texts(conn, profile_id)

    assert invoice == (FETCHING_DOCS, None)
    assert "editing" not in flow_data
    assert [rule_id for rule_id, _ in texts] == ["BR-E09_ok"]


async def test_value_press_with_no_pin_is_stale(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D215, BR-S02: a value press on an invoice with no pinned field answers BR-S02 and changes nothing."""
    profile_id = _profile()
    invoice_id = await _invoice_in(db_pool, profile_id, FETCHING_DOCS)
    async with db_pool.connection() as conn, conn.transaction():
        await merge_flow_data(conn, invoice_id, {"field_choices": ["10.00"], "field_menu": 3})
    msg = _press(invoice_id, "value", profile_id, choice=0, menu=3)

    async with db_pool.connection() as conn:
        await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        invoice = await _invoice_row(conn, invoice_id)
        texts = await _texts(conn, profile_id)

    assert invoice == (FETCHING_DOCS, None)
    assert texts == [
        ("BR-S02", MESSAGES["BR-S02"].format(id=invoice_id, state_desc=state_desc(FETCHING_DOCS)))
    ]


async def _parked_value_invoice(
    pool: AsyncConnectionPool[AsyncConnection[Any]],
    profile_id: str,
    *,
    choices: list[str],
    pinned: bool = True,
) -> int:
    """Create a parked CONFIRMING/BR-R04 invoice with a low-confidence total and BR-E09 menu 3."""
    invoice_id = await _invoice_in(pool, profile_id, CONFIRMING, "BR-R04")
    reading = Reading(fields={"total": Field(value="10.00", source="ocr", confidence=0.1)}, document_url=None)
    async with pool.connection() as conn, conn.transaction():
        await save_reading(conn, invoice_id, reading)
        await merge_flow_data(conn, invoice_id, {"field_choices": choices, "field_menu": 3})
        if pinned:
            await mark_editing(conn, profile_id, invoice_id, "total")
    await _park(pool, invoice_id, CONFIRMING, "BR-R04")
    return invoice_id


async def test_value_press_on_a_parked_invoice_confirms_the_stored_value(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D220, D94: a value press on a parked invoice unparks it and confirms the stored value."""
    profile_id = _profile()
    invoice_id = await _parked_value_invoice(db_pool, profile_id, choices=["10.00"])
    msg = _press(invoice_id, "value", profile_id, choice=0, menu=3)

    async with db_pool.connection() as conn:
        await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        invoice = await _invoice_row(conn, invoice_id)
        flow_data = await load_flow_data(conn, invoice_id)
        texts = await _texts(conn, profile_id)
        reading = await load_reading(conn, invoice_id)

    assert invoice == (CONFIRMING, "BR-R04")
    assert "editing" not in flow_data
    assert [rule_id for rule_id, _ in texts] == ["BR-E09_ok"]
    assert reading is not None
    assert reading.fields["total"].source == "user"


async def _store_question(
    pool: AsyncConnectionPool[AsyncConnection[Any]], invoice_id: int, rule_id: str
) -> None:
    """Store a sent question for the invoice, addressed elsewhere so a test's texts see only new rows."""
    async with pool.connection() as conn, conn.transaction():
        await queue_message(
            conn, Addressee("whatsapp", _profile()), "question", invoice_id=invoice_id, rule_id=rule_id
        )


async def _confirm_parked(
    pool: AsyncConnectionPool[AsyncConnection[Any]], profile_id: str, invoice_id: int, msg: InboundMessage
) -> tuple[tuple[str, str | None], list[str | None]]:
    """Handle msg, returning the invoice's ``(state, rule)`` and the rule ids queued for the profile."""
    async with pool.connection() as conn:
        await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        invoice = await _invoice_row(conn, invoice_id)
        texts = await _texts(conn, profile_id)
    return invoice, [rule_id for rule_id, _ in texts]


async def test_value_press_on_a_parked_invoice_asks_the_stored_question_again(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D226: confirming the stored value on a parked invoice sends BR-E09_ok, then BR-R04 again."""
    profile_id = _profile()
    invoice_id = await _parked_value_invoice(db_pool, profile_id, choices=["10.00"])
    await _store_question(db_pool, invoice_id, "BR-R04")

    invoice, rules = await _confirm_parked(
        db_pool, profile_id, invoice_id, _press(invoice_id, "value", profile_id, choice=0, menu=3)
    )

    assert invoice == (CONFIRMING, "BR-R04")
    assert rules == ["BR-E09_ok", "BR-R04"]


async def test_typed_stored_value_on_a_parked_invoice_asks_the_stored_question_again(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D226: a typed value equal to the stored one on a parked invoice sends BR-E09_ok, then BR-R04 again."""
    profile_id = _profile()
    invoice_id = await _parked_value_invoice(db_pool, profile_id, choices=["10.00"])
    await _store_question(db_pool, invoice_id, "BR-R04")

    invoice, rules = await _confirm_parked(db_pool, profile_id, invoice_id, _text(profile_id, "10.00"))

    assert invoice == (CONFIRMING, "BR-R04")
    assert rules == ["BR-E09_ok", "BR-R04"]


async def test_changed_value_on_a_parked_invoice_does_not_ask_the_question_again(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D226: a changed value routes again and queues no copy of the stored question."""
    profile_id = _profile()
    invoice_id = await _parked_value_invoice(db_pool, profile_id, choices=["10.00", "12.00"])
    await _store_question(db_pool, invoice_id, "BR-R04")

    invoice, rules = await _confirm_parked(
        db_pool, profile_id, invoice_id, _press(invoice_id, "value", profile_id, choice=1, menu=3)
    )

    assert invoice[0] == ROUTING
    assert "BR-R04" not in rules


async def test_value_press_on_a_parked_invoice_with_another_value_routes_again(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D220, D94: a value press naming another value on a parked invoice stores it and routes again."""
    profile_id = _profile()
    invoice_id = await _parked_value_invoice(db_pool, profile_id, choices=["10.00", "12.00"])
    msg = _press(invoice_id, "value", profile_id, choice=1, menu=3)

    async with db_pool.connection() as conn:
        await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        invoice = await _invoice_row(conn, invoice_id)
        jobs = await _jobs(conn, invoice_id)
        reading = await load_reading(conn, invoice_id)

    assert invoice[0] == ROUTING
    assert jobs.count("route") == 1
    assert reading is not None
    assert reading.fields["total"].value == "12.00"
    assert reading.fields["total"].source == "user"


async def test_value_press_on_a_parked_invoice_with_an_invalid_value_keeps_the_pin(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D220, D94: an offered value that fails validation stays parked and pinned, with the edit error."""
    profile_id = _profile()
    invoice_id = await _parked_value_invoice(db_pool, profile_id, choices=["not-a-total"])
    msg = _press(invoice_id, "value", profile_id, choice=0, menu=3)

    async with db_pool.connection() as conn:
        await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        invoice = await _invoice_row(conn, invoice_id)
        flow_data = await load_flow_data(conn, invoice_id)
        texts = await _texts(conn, profile_id)

    assert invoice == (PENDING_USER, "BR-S08")
    assert "editing" in flow_data
    assert texts == [(None, EDIT_INVALID.format(line="not-a-total"))]


async def test_value_press_on_a_parked_invoice_with_no_pin_is_stale(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D220, BR-S02: a value press on a parked invoice with no pinned field is stale and keeps it parked."""
    profile_id = _profile()
    invoice_id = await _parked_value_invoice(db_pool, profile_id, choices=["10.00"], pinned=False)
    msg = _press(invoice_id, "value", profile_id, choice=0, menu=3)

    async with db_pool.connection() as conn:
        await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        invoice = await _invoice_row(conn, invoice_id)
        texts = await _texts(conn, profile_id)

    assert invoice == (PENDING_USER, "BR-S08")
    assert texts == [
        ("BR-S02", MESSAGES["BR-S02"].format(id=invoice_id, state_desc=state_desc(PENDING_USER)))
    ]


async def test_value_press_on_a_parked_invoice_from_another_menu_is_stale(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D220, BR-S02: a value press from another menu on a parked invoice is stale and keeps it parked."""
    profile_id = _profile()
    invoice_id = await _parked_value_invoice(db_pool, profile_id, choices=["10.00"])
    msg = _press(invoice_id, "value", profile_id, choice=0, menu=2)

    async with db_pool.connection() as conn:
        await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        invoice = await _invoice_row(conn, invoice_id)
        texts = await _texts(conn, profile_id)

    assert invoice == (PENDING_USER, "BR-S08")
    assert texts == [
        ("BR-S02", MESSAGES["BR-S02"].format(id=invoice_id, state_desc=state_desc(PENDING_USER)))
    ]


async def _handle_with_field_ask(
    pool: AsyncConnectionPool[AsyncConnection[Any]], msg: InboundMessage
) -> None:
    """Run one message through intake with D215's field-ask setup."""
    roles = IntakeRoles(reprocess_min_interval_s=0, field_ask=field_ask_setup(load_config(EXAMPLE_CONFIG)))
    async with pool.connection() as conn:
        await handle_inbound(
            conn,
            msg,
            max_queued_per_sender=MAX_QUEUED,
            media_max_bytes=MEDIA_MAX_BYTES,
            timezone=TIMEZONE,
            roles=roles,
        )


async def _br_r03_invoice_with_a_total(
    pool: AsyncConnectionPool[AsyncConnection[Any]], profile_id: str
) -> int:
    """Create a CONFIRMING BR-R03 invoice, menu 0, whose reading holds a doubtful total."""
    invoice_id = await _confirming_invoice(pool, profile_id, RULE_ASK, choices=FLOW_CHOICES)
    reading = Reading(fields={"total": Field(value="10.00", source="ocr", confidence=0.1)}, document_url=None)
    async with pool.connection() as conn, conn.transaction():
        await save_reading(conn, invoice_id, reading)
    return invoice_id


async def test_a_field_press_keeps_the_routing_menu_alive(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D215, BR-R03: [✏️ total] on a BR-R03 invoice leaves the routing menu answerable."""
    profile_id = _profile()
    invoice_id = await _br_r03_invoice_with_a_total(db_pool, profile_id)
    await _handle_with_field_ask(
        db_pool, _press(invoice_id, "ask", profile_id, choice=ASKABLE_FIELDS.index("total"), menu=0)
    )
    await _handle_with_field_ask(db_pool, _press(invoice_id, "pick", profile_id, choice=1, menu=0))

    async with db_pool.connection() as conn:
        invoice = await _invoice_row(conn, invoice_id)
        flow_data = await load_flow_data(conn, invoice_id)
        jobs = await _jobs(conn, invoice_id)
        texts = await _texts(conn, profile_id)

    assert flow_data["answers"]["flow"] == FLOW_CHOICES[1]
    assert flow_data["choices"] == list(FLOW_CHOICES)
    assert invoice == (ROUTING, RULE_ASK)
    assert jobs == ["route"]
    assert [rule_id for rule_id, _ in texts] == ["BR-E09"]


async def test_a_value_press_after_a_field_press_confirms_on_a_br_r03_invoice(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D215, BR-E09_ok: with a routing menu stored, the field's own value button still confirms."""
    profile_id = _profile()
    invoice_id = await _br_r03_invoice_with_a_total(db_pool, profile_id)
    await _handle_with_field_ask(
        db_pool, _press(invoice_id, "ask", profile_id, choice=ASKABLE_FIELDS.index("total"), menu=0)
    )
    async with db_pool.connection() as conn:
        field_menu = (await load_flow_data(conn, invoice_id))["field_menu"]
    await _handle_with_field_ask(db_pool, _press(invoice_id, "value", profile_id, choice=0, menu=field_menu))

    async with db_pool.connection() as conn:
        invoice = await _invoice_row(conn, invoice_id)
        flow_data = await load_flow_data(conn, invoice_id)
        texts = await _texts(conn, profile_id)

    assert invoice == (CONFIRMING, RULE_ASK)
    assert "editing" not in flow_data
    assert [rule_id for rule_id, _ in texts] == ["BR-E09", "BR-E09_ok"]


async def test_a_value_press_on_a_routing_menu_never_becomes_a_field_value(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D215, BR-S02: a crafted value press naming the routing menu's flow id answers BR-S02, not an edit."""
    profile_id = _profile()
    invoice_id = await _br_r03_invoice_with_a_total(db_pool, profile_id)
    async with db_pool.connection() as conn, conn.transaction():
        await mark_editing(conn, profile_id, invoice_id, "total")
    await _handle_with_field_ask(db_pool, _press(invoice_id, "value", profile_id, choice=0, menu=0))

    async with db_pool.connection() as conn:
        invoice = await _invoice_row(conn, invoice_id)
        flow_data = await load_flow_data(conn, invoice_id)
        texts = await _texts(conn, profile_id)

    assert invoice == (CONFIRMING, RULE_ASK)
    assert flow_data["editing"] == "total"
    assert [rule_id for rule_id, _ in texts] == ["BR-S02"]


async def test_a_pressed_value_with_an_equals_sign_sets_no_second_field(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D215, EDIT_INVALID: a pressed value like `10.00 numero=9` is one bad total, not two fields."""
    profile_id = _profile()
    invoice_id = await _invoice_in(db_pool, profile_id, FETCHING_DOCS)
    value = "10.00 numero=9"
    reading = Reading(
        fields={"total": Field("10.00", "ocr", 0.1), "numero": Field("5", "ocr", 0.9)}, document_url=None
    )
    async with db_pool.connection() as conn, conn.transaction():
        await save_reading(conn, invoice_id, reading)
        await merge_flow_data(conn, invoice_id, {"field_choices": [value], "field_menu": 3})
        await mark_editing(conn, profile_id, invoice_id, "total")
    await _handle_with_field_ask(db_pool, _press(invoice_id, "value", profile_id, choice=0, menu=3))

    async with db_pool.connection() as conn:
        invoice = await _invoice_row(conn, invoice_id)
        stored = await load_reading(conn, invoice_id)
        flow_data = await load_flow_data(conn, invoice_id)
        texts = await _texts(conn, profile_id)

    assert stored == reading
    assert invoice == (FETCHING_DOCS, None)
    assert flow_data["editing"] == "total"
    assert texts == [(None, EDIT_INVALID.format(line=value))]


async def test_edit_on_an_extract_failed_invoice_lists_the_missing_fields(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D188, BR-E01: [Editar] pins the invoice and re-asks its missing fields."""
    profile_id = _profile()
    reading = _partial_reading()
    invoice_id = await _extract_failed_invoice(db_pool, profile_id, reading)
    msg = _press(invoice_id, "edit", profile_id)

    async with db_pool.connection() as conn:
        result = await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        invoice = await _invoice_row(conn, invoice_id)
        flow_data = await load_flow_data(conn, invoice_id)
        jobs = await _jobs(conn, invoice_id)
        messages = await _messages(conn, profile_id)

    assert result.status == "stored"
    assert result.invoice_id == invoice_id
    assert invoice == (EXTRACT_FAILED, RULE_UNREADABLE)
    assert flow_data["editing"] is True
    assert jobs == []
    assert messages == [
        (
            RULE_UNREADABLE,
            unreadable_text(invoice_id, reading),
            [
                {"id": button_id(invoice_id, "edit"), "title": BUTTON_EDIT},
                {"id": button_id(invoice_id, "cancel"), "title": BUTTON_CANCEL},
            ],
        )
    ]


async def test_edit_on_a_bad_ruc_invoice_missing_fields_lists_them(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D188, BR-E01: [Editar] on a failed invoice still missing fields re-asks them, whatever its rule."""
    profile_id = _profile()
    reading = _partial_reading()
    async with db_pool.connection() as conn, conn.transaction():
        invoice_id = await create_invoice(conn, profile_id, "whatsapp")
        await save_reading(conn, invoice_id, reading)
        await set_state(conn, invoice_id, EXTRACT_FAILED, rule_id="BR-E02")

    async with db_pool.connection() as conn:
        await handle_inbound(
            conn,
            _press(invoice_id, "edit", profile_id),
            max_queued_per_sender=MAX_QUEUED,
            media_max_bytes=MEDIA_MAX_BYTES,
            timezone=TIMEZONE,
        )
        texts = await _texts(conn, profile_id)

    assert texts == [(RULE_UNREADABLE, unreadable_text(invoice_id, reading))]


async def test_status_press_keeps_a_pending_edit(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D188, D90: a [Ver #{id}] press only answers, so the invoice stays the sender's edit target."""
    profile_id = _profile()
    invoice_id = await _extract_failed_invoice(db_pool, profile_id, _partial_reading())

    async with db_pool.connection() as conn:
        for action in ("edit", "status"):
            await handle_inbound(
                conn,
                _press(invoice_id, action, profile_id),
                max_queued_per_sender=MAX_QUEUED,
                media_max_bytes=MEDIA_MAX_BYTES,
                timezone=TIMEZONE,
            )
        flow_data = await load_flow_data(conn, invoice_id)

    assert flow_data["editing"] is True


@pytest.mark.parametrize(
    ("state", "expected_rule"),
    [(FETCHING_DOCS, "BR-S11"), (BATCHED, "BR-S11"), (DONE, "BR-S02")],
)
async def test_later_press_answers_br_s11_and_keeps_the_state(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], state: str, expected_rule: str
) -> None:
    """R-K46, BR-S02: [Después] queues BR-S11 while live and answers BR-S02 on a finished invoice."""
    profile_id = _profile()
    invoice_id = await _invoice_in(db_pool, profile_id, state)

    async with db_pool.connection() as conn:
        result = await handle_inbound(
            conn,
            _press(invoice_id, LATER_ACTION, profile_id),
            max_queued_per_sender=MAX_QUEUED,
            media_max_bytes=MEDIA_MAX_BYTES,
            timezone=TIMEZONE,
        )
        invoice = await _invoice_row(conn, invoice_id)
        jobs = await _jobs(conn, invoice_id)
        texts = await _texts(conn, profile_id)

    assert result.status == "stored"
    assert result.invoice_id == (None if expected_rule == "BR-S02" else invoice_id)
    assert invoice == (state, None)
    assert jobs == []
    if expected_rule == "BR-S02":
        expected_text = MESSAGES["BR-S02"].format(id=invoice_id, state_desc=state_desc(state))
        assert texts == [(expected_rule, expected_text)]
    else:
        assert texts == [(None, MESSAGES["BR-S11"])]


@pytest.mark.parametrize(("state", "rule_id"), [(CANCELLED, RULE_CAP), (DONE, None)])
async def test_later_press_on_a_finished_invoice_answers_br_s02(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], state: str, rule_id: str | None
) -> None:
    """R-K46, BR-S02: a stale [Después] on a CANCELLED or DONE invoice answers BR-S02."""
    profile_id = _profile()
    invoice_id = await _invoice_in(db_pool, profile_id, state, rule_id)

    async with db_pool.connection() as conn:
        result = await handle_inbound(
            conn,
            _press(invoice_id, LATER_ACTION, profile_id),
            max_queued_per_sender=MAX_QUEUED,
            media_max_bytes=MEDIA_MAX_BYTES,
            timezone=TIMEZONE,
        )
        invoice = await _invoice_row(conn, invoice_id)
        jobs = await _jobs(conn, invoice_id)
        texts = await _texts(conn, profile_id)

    assert result.status == "stored"
    assert result.invoice_id is None
    assert invoice == (state, rule_id)
    assert jobs == []
    assert texts == [("BR-S02", MESSAGES["BR-S02"].format(id=invoice_id, state_desc=state_desc(state)))]


async def test_later_press_keeps_a_pending_edit(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-K46, D90: a [Después] press only answers, so the invoice stays the sender's edit target."""
    profile_id = _profile()
    invoice_id = await _extract_failed_invoice(db_pool, profile_id, _partial_reading())

    async with db_pool.connection() as conn:
        for action in ("edit", LATER_ACTION):
            await handle_inbound(
                conn,
                _press(invoice_id, action, profile_id),
                max_queued_per_sender=MAX_QUEUED,
                media_max_bytes=MEDIA_MAX_BYTES,
                timezone=TIMEZONE,
            )
        flow_data = await load_flow_data(conn, invoice_id)
        texts = await _texts(conn, profile_id)

    assert flow_data["editing"] is True
    assert texts[-1] == (None, MESSAGES["BR-S11"])


async def test_cancel_on_an_extract_failed_invoice_cancels_it(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D188, R-3.4: [Cancelar] on the BR-E01 question moves the invoice to CANCELLED."""
    profile_id = _profile()
    invoice_id = await _extract_failed_invoice(db_pool, profile_id, _partial_reading())
    msg = _press(invoice_id, "cancel", profile_id)

    async with db_pool.connection() as conn:
        result = await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        invoice = await _invoice_row(conn, invoice_id)
        jobs = await _jobs(conn, invoice_id)
        texts = await _texts(conn, profile_id)

    assert result.status == "stored"
    assert result.invoice_id == invoice_id
    assert invoice == ("CANCELLED", RULE_CAP)
    assert jobs == []
    assert texts == [(None, CANCELLED_BY_USER.format(id=invoice_id))]


async def test_edit_on_a_parked_br_e01_invoice_resumes_and_lists_the_missing_fields(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D188, R-3.7: [Editar] on a parked BR-E01 invoice resumes EXTRACT_FAILED and re-asks."""
    profile_id = _profile()
    reading = _partial_reading()
    invoice_id = await _extract_failed_invoice(db_pool, profile_id, reading)
    await _park(db_pool, invoice_id, EXTRACT_FAILED, RULE_UNREADABLE)
    msg = _press(invoice_id, "edit", profile_id)

    async with db_pool.connection() as conn:
        result = await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        invoice = await _invoice_row(conn, invoice_id)
        waiting = await _waiting_row(conn, invoice_id)
        flow_data = await load_flow_data(conn, invoice_id)
        jobs = await _jobs(conn, invoice_id)
        messages = await _messages(conn, profile_id)

    assert result.status == "stored"
    assert result.invoice_id == invoice_id
    assert invoice == (EXTRACT_FAILED, RULE_UNREADABLE)
    assert waiting == (None, None)
    assert flow_data["editing"] is True
    assert jobs == []
    assert messages == [
        (
            RULE_UNREADABLE,
            unreadable_text(invoice_id, reading),
            [
                {"id": button_id(invoice_id, "edit"), "title": BUTTON_EDIT},
                {"id": button_id(invoice_id, "cancel"), "title": BUTTON_CANCEL},
            ],
        )
    ]


async def test_cancel_in_delivering_is_stale(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-S02: [Cancelar] in DELIVERING answers BR-S02 and changes nothing."""
    profile_id = _profile()
    invoice_id = await _invoice_in(db_pool, profile_id, DELIVERING)
    msg = _press(invoice_id, "cancel", profile_id)

    async with db_pool.connection() as conn:
        result = await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        invoice = await _invoice_row(conn, invoice_id)
        jobs = await _jobs(conn, invoice_id)
        texts = await _texts(conn, profile_id)

    assert result.status == "stored"
    assert result.invoice_id is None
    assert invoice == (DELIVERING, None)
    assert jobs == []
    assert texts == [("BR-S02", MESSAGES["BR-S02"].format(id=invoice_id, state_desc=state_desc(DELIVERING)))]


async def test_sent_closes_a_prepared_batch_and_deletes_the_photo(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
    tmp_path: Path,
) -> None:
    """R-7.8, BR-D08: [Ya lo envié] marks the batch sent, the invoice DONE and deletes the photo."""
    profile_id = _profile()
    invoice_id, photo = await _batched_invoice(db_pool, profile_id, tmp_path)
    msg = _press(invoice_id, "sent", profile_id)

    async with db_pool.connection() as conn:
        result = await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        invoice = await _invoice_row(conn, invoice_id)
        batch_state = await get_batch_state(conn, invoice_id)
        photo_path = await get_file_path(conn, invoice_id, "photo")
        texts = await _texts(conn, profile_id)

    assert result.status == "stored"
    assert result.invoice_id == invoice_id
    assert invoice == (DONE, RULE_SENT)
    assert batch_state == "sent"
    assert photo_path is None
    assert texts == [(RULE_SENT, MESSAGES[RULE_SENT])]
    assert not photo.exists()


async def test_sent_enqueues_one_folder_status_job(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
    tmp_path: Path,
) -> None:
    """R-7.11: [Ya lo envié] leaves exactly one folder_status job for the invoice."""
    profile_id = _profile()
    invoice_id, _ = await _batched_invoice(db_pool, profile_id, tmp_path)
    msg = _press(invoice_id, "sent", profile_id)

    async with db_pool.connection() as conn:
        result = await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        jobs = await _jobs(conn, invoice_id)

    assert result.status == "stored"
    assert jobs == ["folder_status"]


async def test_a_second_sent_press_is_stale_and_changes_nothing(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
    tmp_path: Path,
) -> None:
    """BR-S02: [Ya lo envié] again on the DONE invoice answers BR-S02 and changes nothing."""
    profile_id = _profile()
    invoice_id, _ = await _batched_invoice(db_pool, profile_id, tmp_path)
    async with db_pool.connection() as conn:
        await handle_inbound(
            conn,
            _press(invoice_id, "sent", profile_id),
            max_queued_per_sender=MAX_QUEUED,
            media_max_bytes=MEDIA_MAX_BYTES,
            timezone=TIMEZONE,
        )

    async with db_pool.connection() as conn:
        result = await handle_inbound(
            conn,
            _press(invoice_id, "sent", profile_id),
            max_queued_per_sender=MAX_QUEUED,
            media_max_bytes=MEDIA_MAX_BYTES,
            timezone=TIMEZONE,
        )
        invoice = await _invoice_row(conn, invoice_id)
        batch_state = await get_batch_state(conn, invoice_id)
        jobs = await _jobs(conn, invoice_id)
        texts = await _texts(conn, profile_id)

    assert result.status == "stored"
    assert invoice == (DONE, RULE_SENT)
    assert batch_state == "sent"
    assert jobs == ["folder_status"]
    assert texts == [
        (RULE_SENT, MESSAGES[RULE_SENT]),
        ("BR-S02", MESSAGES["BR-S02"].format(id=invoice_id, state_desc=state_desc(DONE))),
    ]


async def test_sent_on_a_bounced_batch_marks_it_sent_and_keeps_the_invoice_done(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-D08, D207: [Ya lo envié] after a bounce sets the batch sent and the invoice stays DONE."""
    profile_id = _profile()
    invoice_id = await _done_invoice(db_pool, profile_id, batch_state="bounced")

    async with db_pool.connection() as conn:
        await handle_inbound(
            conn,
            _press(invoice_id, "sent", profile_id),
            max_queued_per_sender=MAX_QUEUED,
            media_max_bytes=MEDIA_MAX_BYTES,
            timezone=TIMEZONE,
        )
        invoice = await _invoice_row(conn, invoice_id)
        batch_state = await get_batch_state(conn, invoice_id)
        jobs = await _jobs(conn, invoice_id)
        texts = await _texts(conn, profile_id)

    assert invoice == (DONE, RULE_INBOX)
    assert batch_state == "sent"
    assert jobs == ["folder_status"]
    assert texts == [(RULE_SENT, MESSAGES[RULE_SENT])]


async def test_a_second_sent_press_after_a_bounce_is_stale(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-S02: a second [Ya lo envié] after a bounce answers BR-S02 and queues nothing more."""
    profile_id = _profile()
    invoice_id = await _done_invoice(db_pool, profile_id, batch_state="bounced")
    for _ in range(2):
        async with db_pool.connection() as conn:
            await handle_inbound(
                conn,
                _press(invoice_id, "sent", profile_id),
                max_queued_per_sender=MAX_QUEUED,
                media_max_bytes=MEDIA_MAX_BYTES,
                timezone=TIMEZONE,
            )
    async with db_pool.connection() as conn:
        batch_state = await get_batch_state(conn, invoice_id)
        jobs = await _jobs(conn, invoice_id)
        texts = await _texts(conn, profile_id)

    assert batch_state == "sent"
    assert jobs == ["folder_status"]
    assert texts == [
        (RULE_SENT, MESSAGES[RULE_SENT]),
        ("BR-S02", MESSAGES["BR-S02"].format(id=invoice_id, state_desc=state_desc(DONE))),
    ]


async def test_a_press_from_another_profile_changes_nothing(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-3.5: another profile's button changes no state, job or reply."""
    owner = _profile()
    other = _profile()
    invoice_id = await _waiting_invoice(db_pool, owner)
    msg = _press(invoice_id, "continue", other)

    async with db_pool.connection() as conn:
        result = await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        invoice = await _invoice_row(conn, invoice_id)
        jobs = await _jobs(conn, invoice_id)
        owner_texts = await _texts(conn, owner)
        other_texts = await _texts(conn, other)

    assert result.status == "stored"
    assert result.invoice_id is None
    assert invoice == (CONFIRMING, RULE_CAP)
    assert jobs == []
    assert owner_texts == []
    assert other_texts == []


async def test_a_redelivered_press_acts_once(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
    tmp_path: Path,
) -> None:
    """R-1.8: the same (channel, external_id) press twice acts once and stores one message."""
    profile_id = _profile()
    invoice_id, photo = await _batched_invoice(db_pool, profile_id, tmp_path)
    msg = _press(invoice_id, "sent", profile_id)

    async with db_pool.connection() as conn:
        first = await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        second = await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        invoice = await _invoice_row(conn, invoice_id)
        batch_state = await get_batch_state(conn, invoice_id)
        texts = await _texts(conn, profile_id)

    assert first.status == "stored"
    assert second.status == "duplicate"
    assert second.invoice_id is None
    assert invoice == (DONE, RULE_SENT)
    assert batch_state == "sent"
    assert texts == [(RULE_SENT, MESSAGES[RULE_SENT])]
    assert not photo.exists()


async def test_not_arrived_with_a_laptop_flow_sends_br_d11_with_three_buttons(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-7.8: [No llegó] on a flow listing laptop_outlook offers [Por la laptop] without a mail job."""
    profile_id = _profile()
    invoice_id = await _done_invoice(db_pool, profile_id, flow=LAPTOP_FLOW)
    msg = _press(invoice_id, "not_arrived", profile_id)

    async with db_pool.connection() as conn:
        result = await handle_inbound(
            conn,
            msg,
            max_queued_per_sender=MAX_QUEUED,
            media_max_bytes=MEDIA_MAX_BYTES,
            timezone=TIMEZONE,
            roles=IntakeRoles(reprocess_min_interval_s=0, laptop_flows=frozenset({LAPTOP_FLOW})),
        )
        invoice = await _invoice_row(conn, invoice_id)
        jobs = await _jobs(conn, invoice_id)
        messages = await _messages(conn, profile_id)

    assert result.status == "stored"
    assert result.invoice_id == invoice_id
    assert invoice == (DONE, RULE_INBOX)
    assert jobs == []
    assert messages == [
        (
            RULE_NOT_CONFIRMED,
            MESSAGES[RULE_NOT_CONFIRMED].format(serie=SERIE, numero=NUMERO),
            [
                {"id": button_id(invoice_id, "via_laptop"), "title": BUTTON_VIA_LAPTOP},
                {"id": button_id(invoice_id, "self_send"), "title": BUTTON_SELF_SEND},
                {"id": button_id(invoice_id, "arrived"), "title": BUTTON_ARRIVED},
            ],
        )
    ]


async def test_not_arrived_without_a_laptop_flow_sends_two_buttons(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-7.8: [No llegó] on a flow without laptop_outlook sends no [Por la laptop], even with a mail job."""
    profile_id = _profile()
    invoice_id = await _done_invoice(db_pool, profile_id, with_mail_job=True)
    msg = _press(invoice_id, "not_arrived", profile_id)

    async with db_pool.connection() as conn:
        result = await handle_inbound(
            conn,
            msg,
            max_queued_per_sender=MAX_QUEUED,
            media_max_bytes=MEDIA_MAX_BYTES,
            timezone=TIMEZONE,
            roles=IntakeRoles(reprocess_min_interval_s=0, laptop_flows=frozenset({"another_flow"})),
        )
        invoice = await _invoice_row(conn, invoice_id)
        messages = await _messages(conn, profile_id)

    assert result.status == "stored"
    assert invoice == (DONE, RULE_INBOX)
    assert messages == [
        (
            RULE_NOT_CONFIRMED,
            MESSAGES[RULE_NOT_CONFIRMED].format(serie=SERIE, numero=NUMERO),
            [
                {"id": button_id(invoice_id, "self_send"), "title": BUTTON_SELF_SEND},
                {"id": button_id(invoice_id, "arrived"), "title": BUTTON_ARRIVED},
            ],
        )
    ]


async def test_arrived_completes_a_prepared_batch_with_br_d10(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-D10, D195: [Ya llegó] on a prepared laptop batch sends it, files DONE and queues folder_status."""
    profile_id = _profile()
    invoice_id = await _prepared_laptop_invoice(db_pool, profile_id)
    msg = _press(invoice_id, "arrived", profile_id)

    async with db_pool.connection() as conn:
        result = await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        invoice = await _invoice_row(conn, invoice_id)
        batch_state = await get_batch_state(conn, invoice_id)
        jobs = await _jobs(conn, invoice_id)
        messages = await _messages(conn, profile_id)

    assert result.status == "stored"
    assert result.invoice_id == invoice_id
    assert invoice == (DONE, RULE_DONE)
    assert batch_state == "sent"
    assert jobs == ["folder_status"]
    assert messages == [(RULE_DONE, DONE_TEXT, [])]


async def test_arrived_on_a_prepared_batch_deletes_the_photo(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
    tmp_path: Path,
) -> None:
    """R-9.7: [Ya llegó] that completes a prepared batch clears and deletes the photo."""
    profile_id = _profile()
    invoice_id, photo = await _batched_invoice(db_pool, profile_id, tmp_path)
    async with db_pool.connection() as conn, conn.transaction():
        await save_reading(conn, invoice_id, _reading())
        await merge_flow_data(conn, invoice_id, {"folder": FOLDER, MAIL_TO_KEY: MAIL_TO})
    msg = _press(invoice_id, "arrived", profile_id)

    async with db_pool.connection() as conn:
        await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        photo_path = await get_file_path(conn, invoice_id, "photo")

    assert photo_path is None
    assert not photo.exists()


async def test_arrived_on_a_sent_batch_only_answers_br_d10(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-D10, D195: [Ya llegó] on a sent batch changes no state and only sends BR-D10's text."""
    profile_id = _profile()
    invoice_id = await _done_invoice(db_pool, profile_id, batch_state="sent")
    msg = _press(invoice_id, "arrived", profile_id)

    async with db_pool.connection() as conn:
        result = await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        invoice = await _invoice_row(conn, invoice_id)
        batch_state = await get_batch_state(conn, invoice_id)
        jobs = await _jobs(conn, invoice_id)
        messages = await _messages(conn, profile_id)

    assert result.status == "stored"
    assert result.invoice_id == invoice_id
    assert invoice == (DONE, RULE_INBOX)
    assert batch_state == "sent"
    assert jobs == []
    assert messages == [(RULE_DONE, DONE_TEXT, [])]


async def test_via_laptop_enqueues_one_resend_job_and_changes_no_state(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D109: [Por la laptop] while BR-D11 is the last question enqueues the resend (R-7.14)."""
    profile_id = _profile()
    invoice_id = await _done_invoice(db_pool, profile_id, batch_state="sent")
    laptop_flows = frozenset({FLOW})
    async with db_pool.connection() as conn, conn.transaction():
        await send_not_confirmed(conn, invoice_id, laptop_flows)
    msg = _press(invoice_id, "via_laptop", profile_id)

    async with db_pool.connection() as conn:
        result = await handle_inbound(
            conn,
            msg,
            max_queued_per_sender=MAX_QUEUED,
            media_max_bytes=MEDIA_MAX_BYTES,
            timezone=TIMEZONE,
            roles=IntakeRoles(reprocess_min_interval_s=0, laptop_flows=laptop_flows),
        )
        invoice = await _invoice_row(conn, invoice_id)
        batch_state = await get_batch_state(conn, invoice_id)
        jobs = await _jobs(conn, invoice_id)
        texts = await _texts(conn, profile_id)

    assert result.status == "stored"
    assert result.invoice_id == invoice_id
    assert invoice == (DONE, RULE_INBOX)
    assert batch_state == "sent"
    assert jobs == ["resend_laptop"]
    assert texts == [
        (RULE_NOT_CONFIRMED, MESSAGES[RULE_NOT_CONFIRMED].format(serie=SERIE, numero=NUMERO)),
    ]


async def test_via_laptop_on_a_flow_without_laptop_outlook_answers_br_s02(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D109: [Por la laptop] on a flow without laptop_outlook answers BR-S02 and enqueues nothing."""
    profile_id = _profile()
    invoice_id = await _done_invoice(db_pool, profile_id, batch_state="sent")
    laptop_flows = frozenset({"another_flow"})
    async with db_pool.connection() as conn, conn.transaction():
        await send_not_confirmed(conn, invoice_id, laptop_flows)
    msg = _press(invoice_id, "via_laptop", profile_id)

    async with db_pool.connection() as conn:
        result = await handle_inbound(
            conn,
            msg,
            max_queued_per_sender=MAX_QUEUED,
            media_max_bytes=MEDIA_MAX_BYTES,
            timezone=TIMEZONE,
            roles=IntakeRoles(reprocess_min_interval_s=0, laptop_flows=laptop_flows),
        )
        invoice = await _invoice_row(conn, invoice_id)
        jobs = await _jobs(conn, invoice_id)
        texts = await _texts(conn, profile_id)

    assert result.status == "stored"
    assert result.invoice_id == invoice_id
    assert invoice == (DONE, RULE_INBOX)
    assert jobs == []
    assert texts == [
        (RULE_NOT_CONFIRMED, MESSAGES[RULE_NOT_CONFIRMED].format(serie=SERIE, numero=NUMERO)),
        ("BR-S02", MESSAGES["BR-S02"].format(id=invoice_id, state_desc=state_desc(DONE))),
    ]


async def test_via_laptop_after_br_d10_answers_br_s02(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-S02: [Por la laptop] after the invoice got BR-D10 answers BR-S02 and enqueues nothing."""
    profile_id = _profile()
    invoice_id = await _done_invoice(db_pool, profile_id, batch_state="sent")
    laptop_flows = frozenset({FLOW})
    async with db_pool.connection() as conn, conn.transaction():
        await send_not_confirmed(conn, invoice_id, laptop_flows)
    async with db_pool.connection() as conn:
        await handle_inbound(
            conn,
            _press(invoice_id, "arrived", profile_id),
            max_queued_per_sender=MAX_QUEUED,
            media_max_bytes=MEDIA_MAX_BYTES,
            timezone=TIMEZONE,
        )
    msg = _press(invoice_id, "via_laptop", profile_id)

    async with db_pool.connection() as conn:
        result = await handle_inbound(
            conn,
            msg,
            max_queued_per_sender=MAX_QUEUED,
            media_max_bytes=MEDIA_MAX_BYTES,
            timezone=TIMEZONE,
            roles=IntakeRoles(reprocess_min_interval_s=0, laptop_flows=laptop_flows),
        )
        invoice = await _invoice_row(conn, invoice_id)
        jobs = await _jobs(conn, invoice_id)
        texts = await _texts(conn, profile_id)

    assert result.status == "stored"
    assert result.invoice_id == invoice_id
    assert invoice == (DONE, RULE_INBOX)
    assert jobs == []
    assert texts == [
        (RULE_NOT_CONFIRMED, MESSAGES[RULE_NOT_CONFIRMED].format(serie=SERIE, numero=NUMERO)),
        (RULE_DONE, DONE_TEXT),
        ("BR-S02", MESSAGES["BR-S02"].format(id=invoice_id, state_desc=state_desc(DONE))),
    ]


async def test_self_send_enqueues_one_resend_job_and_changes_no_state(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-7.8: [Lo envío yo] enqueues one resend_eml job and changes no invoice or batch state."""
    profile_id = _profile()
    invoice_id = await _prepared_laptop_invoice(db_pool, profile_id)
    async with db_pool.connection() as conn, conn.transaction():
        await send_not_confirmed(conn, invoice_id, frozenset())
    msg = _press(invoice_id, "self_send", profile_id)

    async with db_pool.connection() as conn:
        result = await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        invoice = await _invoice_row(conn, invoice_id)
        batch_state = await get_batch_state(conn, invoice_id)
        jobs = await _jobs(conn, invoice_id)
        texts = await _texts(conn, profile_id)

    assert result.status == "stored"
    assert result.invoice_id == invoice_id
    assert invoice == (BATCHED, RULE_BATCHED)
    assert batch_state == "prepared"
    assert jobs == ["resend_eml"]
    assert texts == [
        (RULE_NOT_CONFIRMED, MESSAGES[RULE_NOT_CONFIRMED].format(serie=SERIE, numero=NUMERO)),
    ]


async def test_self_send_after_br_d10_answers_br_s02(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-S02: [Lo envío yo] after BR-D10 answers BR-S02."""
    profile_id = _profile()
    invoice_id = await _done_invoice(db_pool, profile_id)
    async with db_pool.connection() as conn, conn.transaction():
        await send_not_confirmed(conn, invoice_id, frozenset())
    async with db_pool.connection() as conn:
        await handle_inbound(
            conn,
            _press(invoice_id, "arrived", profile_id),
            max_queued_per_sender=MAX_QUEUED,
            media_max_bytes=MEDIA_MAX_BYTES,
            timezone=TIMEZONE,
        )
    msg = _press(invoice_id, "self_send", profile_id)

    async with db_pool.connection() as conn:
        result = await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        invoice = await _invoice_row(conn, invoice_id)
        jobs = await _jobs(conn, invoice_id)
        texts = await _texts(conn, profile_id)

    assert result.status == "stored"
    assert result.invoice_id == invoice_id
    assert invoice == (DONE, RULE_INBOX)
    assert jobs == []
    assert texts == [
        (RULE_NOT_CONFIRMED, MESSAGES[RULE_NOT_CONFIRMED].format(serie=SERIE, numero=NUMERO)),
        (RULE_DONE, DONE_TEXT),
        ("BR-S02", MESSAGES["BR-S02"].format(id=invoice_id, state_desc=state_desc(DONE))),
    ]


@pytest.mark.parametrize(("action", "step"), [("self_send", "resend_eml"), ("via_laptop", "resend_laptop")])
async def test_later_press_does_not_steal_br_d11_buttons(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], action: str, step: str
) -> None:
    """R-K46, BR-D11: a [Después] press leaves BR-D11's resend buttons working."""
    profile_id = _profile()
    invoice_id = await _prepared_laptop_invoice(db_pool, profile_id)
    laptop_flows = frozenset({FLOW})
    async with db_pool.connection() as conn, conn.transaction():
        await send_not_confirmed(conn, invoice_id, laptop_flows)
    roles = IntakeRoles(reprocess_min_interval_s=0, laptop_flows=laptop_flows)

    async with db_pool.connection() as conn:
        later = await handle_inbound(
            conn,
            _press(invoice_id, LATER_ACTION, profile_id),
            max_queued_per_sender=MAX_QUEUED,
            media_max_bytes=MEDIA_MAX_BYTES,
            timezone=TIMEZONE,
            roles=roles,
        )
        result = await handle_inbound(
            conn,
            _press(invoice_id, action, profile_id),
            max_queued_per_sender=MAX_QUEUED,
            media_max_bytes=MEDIA_MAX_BYTES,
            timezone=TIMEZONE,
            roles=roles,
        )
        invoice = await _invoice_row(conn, invoice_id)
        jobs = await _jobs(conn, invoice_id)
        texts = await _texts(conn, profile_id)

    assert later.status == "stored"
    assert result.invoice_id == invoice_id
    assert invoice == (BATCHED, RULE_BATCHED)
    assert jobs == [step]
    assert texts == [
        (RULE_NOT_CONFIRMED, MESSAGES[RULE_NOT_CONFIRMED].format(serie=SERIE, numero=NUMERO)),
        (None, MESSAGES["BR-S11"]),
    ]


async def test_later_press_on_another_invoice_does_not_hide_br_f02(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-K46, BR-F02: a [Después] on another invoice's BR-F13 leaves a typed URL answering BR-F02."""
    profile_id = _profile()
    cfg = load_config(EXAMPLE_CONFIG)
    issuer = "20000000001"
    url = "https://portal.example.pe/consulta"
    reading = Reading(
        fields={
            "ruc_emisor": _field(issuer),
            "razon_social": _field("Tienda Example"),
        },
        document_url=None,
    )
    async with db_pool.connection() as conn, conn.transaction():
        asked_id = await create_invoice(conn, profile_id, "whatsapp")
        await save_reading(conn, asked_id, reading)
        await set_state(conn, asked_id, MANUAL_REQUIRED, rule_id="BR-F07")
    other_id = await _invoice_in(db_pool, profile_id, FETCHING_DOCS, rule_id="BR-F13")
    async with db_pool.connection() as conn, conn.transaction():
        await queue_message(
            conn,
            Addressee("whatsapp", profile_id),
            MESSAGES["BR-F02"].format(razon_social="Tienda Example", ruc_emisor=issuer),
            invoice_id=asked_id,
            rule_id="BR-F02",
        )
    teach = TeachSetup(
        profiles={"yo": cfg.profiles["yo"], profile_id: cfg.profiles["asistente"]},
        owner_profile="yo",
        resolver=FakeResolver(),
    )
    roles = IntakeRoles(reprocess_min_interval_s=0, teach=teach)

    async with db_pool.connection() as conn:
        await handle_inbound(
            conn,
            _press(other_id, LATER_ACTION, profile_id),
            max_queued_per_sender=MAX_QUEUED,
            media_max_bytes=MEDIA_MAX_BYTES,
            timezone=TIMEZONE,
            roles=roles,
        )
        after_later = await outbox.last_question(conn, profile_id, NOT_QUESTIONS)
        await handle_inbound(
            conn,
            _text(profile_id, url),
            max_queued_per_sender=MAX_QUEUED,
            media_max_bytes=MEDIA_MAX_BYTES,
            timezone=TIMEZONE,
            roles=roles,
        )
        candidate = await portal_candidates.get(conn, asked_id)
        question = await outbox.last_question(conn, profile_id, NOT_QUESTIONS)
        texts = await _texts(conn, profile_id)

    assert after_later == ("BR-F02", asked_id)
    assert question == ("BR-F14", asked_id)
    assert candidate == url
    assert texts[-1][0] == "BR-F14"


async def test_invalid_ok_on_br_v02_sets_fetching_docs_with_a_fetch_job(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-V02: [Sí] on the annulled question moves the invoice to FETCHING_DOCS and queues a fetch job."""
    profile_id = _profile()
    invoice_id = await _confirm_invalid_invoice(db_pool, profile_id, RULE_ANNULLED)
    msg = _press(invoice_id, INVALID_OK_ACTION, profile_id)

    async with db_pool.connection() as conn:
        result = await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        invoice = await _invoice_row(conn, invoice_id)
        jobs = await _jobs(conn, invoice_id)
        texts = await _texts(conn, profile_id)

    assert result.status == "stored"
    assert result.invoice_id == invoice_id
    assert invoice == (FETCHING_DOCS, RULE_ANNULLED)
    assert jobs == ["fetch"]
    assert texts == []


@pytest.mark.parametrize(
    ("action", "batch_state"),
    [(ARRIVED_ACTION, "sent"), (SENT_ACTION, "bounced"), (SELF_SEND_ACTION, "sent")],
)
async def test_a_settling_press_drops_a_resend_held_for_sign_in(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], action: str, batch_state: str
) -> None:
    """BR-D01: a press that settles the mail drops the held resend, so a sign-in does not send it again."""
    profile_id = _profile()
    account = f"acct-{uuid4().hex}"
    invoice_id = await _done_invoice(db_pool, profile_id, batch_state=batch_state)
    async with db_pool.connection() as conn, conn.transaction():
        await hold_resend_for_auth(conn, invoice_id, "resend_laptop", "microsoft", account)
        if action == SELF_SEND_ACTION:
            await send_not_confirmed(conn, invoice_id, frozenset())

    async with db_pool.connection() as conn:
        await handle_inbound(
            conn,
            _press(invoice_id, action, profile_id),
            max_queued_per_sender=MAX_QUEUED,
            media_max_bytes=MEDIA_MAX_BYTES,
            timezone=TIMEZONE,
        )
        released = await release_resends(conn, "microsoft", account)

    assert released == []


async def test_invalid_ok_queues_the_progress_note_with_the_fetch(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-F17, D206: after [Sí] the slow-fetch note is queued for later, next to the fetch."""
    profile_id = _profile()
    invoice_id = await _confirm_invalid_invoice(db_pool, profile_id, RULE_NOT_AUTHORIZED)
    roles = IntakeRoles(reprocess_min_interval_s=0, fetch_progress_after_s=20)

    async with db_pool.connection() as conn, conn.transaction():
        await hold_summary_inputs(conn, invoice_id, rule_id=RULE_NOT_AUTHORIZED, extra_lines=())

    async with db_pool.connection() as conn:
        await handle_inbound(
            conn,
            _press(invoice_id, INVALID_OK_ACTION, profile_id),
            max_queued_per_sender=MAX_QUEUED,
            media_max_bytes=MEDIA_MAX_BYTES,
            timezone=TIMEZONE,
            roles=roles,
        )
        cur = await conn.execute(
            "SELECT step, run_after > now() + interval '10 seconds' FROM jobs"
            " WHERE invoice_id = %s ORDER BY id",
            (invoice_id,),
        )
        jobs = await cur.fetchall()

    now = datetime.now(UTC)
    job = Job(id=1, invoice_id=invoice_id, step="fetch_progress", attempts=0, crashes=0, lease_until=now)
    await make_fetch_progress_handler(db_pool)(job)
    async with db_pool.connection() as conn:
        texts = await _texts(conn, profile_id)

    assert jobs == [("fetch", False), ("fetch_progress", True)]
    assert texts == [("BR-F17", FETCH_PROGRESS.format(id=invoice_id))]


async def test_invalid_ok_on_br_v06_sets_fetching_docs_with_a_fetch_job(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-V06: [Sí] on the unauthorized question moves the invoice to FETCHING_DOCS and queues a fetch job."""
    profile_id = _profile()
    invoice_id = await _confirm_invalid_invoice(db_pool, profile_id, RULE_NOT_AUTHORIZED)
    msg = _press(invoice_id, INVALID_OK_ACTION, profile_id)

    async with db_pool.connection() as conn:
        result = await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        invoice = await _invoice_row(conn, invoice_id)
        jobs = await _jobs(conn, invoice_id)
        texts = await _texts(conn, profile_id)

    assert result.status == "stored"
    assert result.invoice_id == invoice_id
    assert invoice == (FETCHING_DOCS, RULE_NOT_AUTHORIZED)
    assert jobs == ["fetch"]
    assert texts == []


async def test_invalid_cancel_on_br_v02_cancels_the_invoice(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-V02: [Cancelar] on the annulled question cancels the invoice."""
    profile_id = _profile()
    invoice_id = await _confirm_invalid_invoice(db_pool, profile_id, RULE_ANNULLED)
    msg = _press(invoice_id, "cancel", profile_id)

    async with db_pool.connection() as conn:
        result = await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        invoice = await _invoice_row(conn, invoice_id)
        jobs = await _jobs(conn, invoice_id)
        texts = await _texts(conn, profile_id)

    assert result.status == "stored"
    assert result.invoice_id == invoice_id
    assert invoice == ("CANCELLED", RULE_CAP)
    assert jobs == []
    assert texts == [(None, CANCELLED_BY_USER.format(id=invoice_id))]


async def test_invalid_ok_on_a_fetching_docs_invoice_is_stale(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-S02: [Sí] on an invoice already FETCHING_DOCS answers BR-S02 and changes nothing."""
    profile_id = _profile()
    invoice_id = await _invoice_in(db_pool, profile_id, FETCHING_DOCS)
    msg = _press(invoice_id, INVALID_OK_ACTION, profile_id)

    async with db_pool.connection() as conn:
        result = await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        invoice = await _invoice_row(conn, invoice_id)
        jobs = await _jobs(conn, invoice_id)
        texts = await _texts(conn, profile_id)

    assert result.status == "stored"
    assert result.invoice_id is None
    assert invoice == (FETCHING_DOCS, None)
    assert jobs == []
    assert texts == [
        ("BR-S02", MESSAGES["BR-S02"].format(id=invoice_id, state_desc=state_desc(FETCHING_DOCS)))
    ]


async def test_status_press_answers_like_the_estado_command(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D188: a [Ver #{id}] press answers the same text as /estado {id}."""
    profile_id = _profile()
    invoice_id = await _waiting_invoice(db_pool, profile_id)
    expected = STATUS.format(id=invoice_id, state_desc=state_desc(CONFIRMING))

    async with db_pool.connection() as conn:
        result = await handle_inbound(
            conn,
            _press(invoice_id, "status", profile_id),
            max_queued_per_sender=MAX_QUEUED,
            media_max_bytes=MEDIA_MAX_BYTES,
            timezone=TIMEZONE,
        )
        jobs = await _jobs(conn, invoice_id)
        pressed = await _texts(conn, profile_id)

    async with db_pool.connection() as conn:
        await handle_inbound(
            conn,
            _text(profile_id, f"/estado {invoice_id}"),
            max_queued_per_sender=MAX_QUEUED,
            media_max_bytes=MEDIA_MAX_BYTES,
            timezone=TIMEZONE,
        )
        both = await _texts(conn, profile_id)

    assert result.status == "stored"
    assert result.invoice_id == invoice_id
    assert jobs == []
    assert pressed == [(None, expected)]
    assert both == [(None, expected), (None, expected)]


@pytest.mark.parametrize("state", [CANCELLED, DONE])
async def test_status_press_answers_a_terminal_invoice(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
    state: str,
) -> None:
    """D188: [Ver #{id}] is answered in CANCELLED and DONE, where other actions are stale."""
    profile_id = _profile()
    invoice_id = await _invoice_in(db_pool, profile_id, state, RULE_CAP)
    msg = _press(invoice_id, "status", profile_id)

    async with db_pool.connection() as conn:
        result = await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        invoice = await _invoice_row(conn, invoice_id)
        jobs = await _jobs(conn, invoice_id)
        texts = await _texts(conn, profile_id)

    assert result.status == "stored"
    assert result.invoice_id == invoice_id
    assert invoice == (state, RULE_CAP)
    assert jobs == []
    assert texts == [(None, STATUS.format(id=invoice_id, state_desc=state_desc(state)))]


async def test_status_press_from_another_profile_sends_nothing(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D188, R-10.1: another profile's [Ver #{id}] resolves to None and queues no outbox row."""
    owner = _profile()
    other = _profile()
    invoice_id = await _invoice_in(db_pool, owner, DONE)
    msg = _press(invoice_id, "status", other)

    async with db_pool.connection() as conn:
        result = await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        invoice = await _invoice_row(conn, invoice_id)
        owner_texts = await _texts(conn, owner)
        other_texts = await _texts(conn, other)

    assert result.status == "stored"
    assert result.invoice_id is None
    assert invoice == (DONE, None)
    assert owner_texts == []
    assert other_texts == []


async def _review_invoice(
    pool: AsyncConnectionPool[AsyncConnection[Any]], profile_id: str, batch_state: str = "review"
) -> int:
    """Create a BATCHED BR-D19 invoice whose batch is in ``batch_state`` (D194)."""
    async with pool.connection() as conn, conn.transaction():
        invoice_id = await create_invoice(conn, profile_id, "whatsapp")
        await save_reading(conn, invoice_id, _reading())
        await set_flow(conn, invoice_id, FLOW)
        await set_state(conn, invoice_id, BATCHED, rule_id="BR-D19")
        batch_id = await open_batch(conn, invoice_id, FLOW, "review")
        await set_batch_state(conn, batch_id, batch_state)
    return invoice_id


async def _press_once(
    pool: AsyncConnectionPool[AsyncConnection[Any]], invoice_id: int, action: str, profile_id: str
) -> None:
    """Handle one press of ``action`` on the invoice in its own connection."""
    async with pool.connection() as conn:
        await handle_inbound(
            conn,
            _press(invoice_id, action, profile_id),
            max_queued_per_sender=MAX_QUEUED,
            media_max_bytes=MEDIA_MAX_BYTES,
            timezone=TIMEZONE,
        )


async def test_send_on_a_review_batch_runs_the_delivery_again(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D194, BR-D21: [Enviar] marks the mail reviewed, moves the invoice to DELIVERING and queues deliver."""
    profile_id = _profile()
    invoice_id = await _review_invoice(db_pool, profile_id)

    await _press_once(db_pool, invoice_id, "send", profile_id)

    async with db_pool.connection() as conn:
        invoice = await _invoice_row(conn, invoice_id)
        jobs = await _jobs(conn, invoice_id)
        flow_data = await load_flow_data(conn, invoice_id)
        texts = await _texts(conn, profile_id)
    assert invoice == ("DELIVERING", "BR-D21")
    assert jobs == ["deliver"]
    assert flow_data["reviewed"] is True
    assert texts == [("BR-D21", MESSAGES["BR-D21"].format(serie=SERIE, numero=NUMERO))]


async def test_a_second_send_press_is_stale_and_queues_no_second_job(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D194, BR-S02: [Enviar] again while the invoice is DELIVERING answers BR-S02 and adds no job."""
    profile_id = _profile()
    invoice_id = await _review_invoice(db_pool, profile_id)
    await _press_once(db_pool, invoice_id, "send", profile_id)

    await _press_once(db_pool, invoice_id, "send", profile_id)

    async with db_pool.connection() as conn:
        jobs = await _jobs(conn, invoice_id)
        texts = await _texts(conn, profile_id)
    assert jobs == ["deliver"]
    assert [rule_id for rule_id, _ in texts] == ["BR-D21", "BR-S02"]


async def test_hold_on_a_review_batch_offers_send_again_and_changes_nothing(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D194, BR-D20: [Cancelar] answers BR-D20 with one [Enviar]; the invoice and batch stay as they are."""
    profile_id = _profile()
    invoice_id = await _review_invoice(db_pool, profile_id)

    await _press_once(db_pool, invoice_id, "hold", profile_id)

    async with db_pool.connection() as conn:
        invoice = await _invoice_row(conn, invoice_id)
        batch_state = await get_batch_state(conn, invoice_id)
        jobs = await _jobs(conn, invoice_id)
        messages = await _messages(conn, profile_id)
    assert invoice == (BATCHED, "BR-D19")
    assert batch_state == "review"
    assert jobs == []
    assert messages == [
        (
            "BR-D20",
            MESSAGES["BR-D20"].format(serie=SERIE, numero=NUMERO),
            [{"id": button_id(invoice_id, "send"), "title": "Enviar"}],
        )
    ]


async def test_send_on_a_prepared_batch_is_stale(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D194, BR-S02: [Enviar] on a batch that is not under review answers BR-S02 and changes nothing."""
    profile_id = _profile()
    invoice_id = await _review_invoice(db_pool, profile_id, batch_state="prepared")

    await _press_once(db_pool, invoice_id, "send", profile_id)

    async with db_pool.connection() as conn:
        invoice = await _invoice_row(conn, invoice_id)
        jobs = await _jobs(conn, invoice_id)
        texts = await _texts(conn, profile_id)
    assert invoice == (BATCHED, "BR-D19")
    assert jobs == []
    assert [rule_id for rule_id, _ in texts] == ["BR-S02"]


async def test_hold_on_a_prepared_batch_is_stale(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D194, BR-S02: [Cancelar] on a batch that is not under review answers BR-S02 and changes nothing."""
    profile_id = _profile()
    invoice_id = await _review_invoice(db_pool, profile_id, batch_state="prepared")

    await _press_once(db_pool, invoice_id, "hold", profile_id)

    async with db_pool.connection() as conn:
        invoice = await _invoice_row(conn, invoice_id)
        batch_state = await get_batch_state(conn, invoice_id)
        jobs = await _jobs(conn, invoice_id)
        texts = await _texts(conn, profile_id)
    assert invoice == (BATCHED, "BR-D19")
    assert batch_state == "prepared"
    assert jobs == []
    assert [rule_id for rule_id, _ in texts] == ["BR-S02"]


async def test_docs_press_on_a_done_invoice_enqueues_the_send_job(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D206: [Ver documentos] on a DONE invoice enqueues one send_documents job and queues no message."""
    profile_id = _profile()
    invoice_id = await _invoice_in(db_pool, profile_id, DONE, RULE_DONE)

    async with db_pool.connection() as conn:
        await handle_inbound(
            conn,
            _press(invoice_id, "docs", profile_id),
            max_queued_per_sender=MAX_QUEUED,
            media_max_bytes=MEDIA_MAX_BYTES,
            timezone=TIMEZONE,
        )
        jobs = await _jobs(conn, invoice_id)
        texts = await _texts(conn, profile_id)

    assert jobs == ["send_documents"]
    assert texts == []


async def test_docs_press_on_a_running_invoice_is_stale(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D206, BR-S02: [Ver documentos] on a non-terminal invoice gets BR-S02 and no job."""
    profile_id = _profile()
    invoice_id = await _invoice_in(db_pool, profile_id, FETCHING_DOCS)

    async with db_pool.connection() as conn:
        await handle_inbound(
            conn,
            _press(invoice_id, "docs", profile_id),
            max_queued_per_sender=MAX_QUEUED,
            media_max_bytes=MEDIA_MAX_BYTES,
            timezone=TIMEZONE,
        )
        jobs = await _jobs(conn, invoice_id)
        texts = await _texts(conn, profile_id)

    assert jobs == []
    assert [rule for rule, _ in texts] == ["BR-S02"]


async def test_docs_press_keeps_a_pending_edit(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D206, D90: [Ver documentos] is read-only, so the invoice stays the sender's edit target."""
    profile_id = _profile()
    invoice_id = await _extract_failed_invoice(db_pool, profile_id, _partial_reading())
    async with db_pool.connection() as conn, conn.transaction():
        await set_state(conn, invoice_id, DONE, rule_id=RULE_DONE)
        await merge_flow_data(conn, invoice_id, {"editing": True})

    async with db_pool.connection() as conn:
        await handle_inbound(
            conn,
            _press(invoice_id, "docs", profile_id),
            max_queued_per_sender=MAX_QUEUED,
            media_max_bytes=MEDIA_MAX_BYTES,
            timezone=TIMEZONE,
        )
        flow_data = await load_flow_data(conn, invoice_id)

    assert flow_data["editing"] is True


XML_BUYER = "20000000002"


async def _xml_parked(pool: AsyncConnectionPool[AsyncConnection[Any]], profile_id: str) -> int:
    """Create an invoice parked on BR-F30 with its fetched PDF and XML (D246)."""
    invoice_id = await _confirming_invoice(pool, profile_id, "BR-F30", answers={})
    async with pool.connection() as conn, conn.transaction():
        await merge_flow_data(conn, invoice_id, {"choices": [XML_BUYER], "menu": 1})
        await save_reading(conn, invoice_id, _reading())
        for kind in ("pdf", "xml"):
            record = FileRecord(
                kind=kind, local_path=f"/synthetic/{kind}", remote_ref=None, sha256="0" * 64, size=1
            )
            await add_file(conn, invoice_id, record)
    return invoice_id


async def _press_xml_ok(
    pool: AsyncConnectionPool[AsyncConnection[Any]], invoice_id: int, profile_id: str, menu: int = 1
) -> None:
    """Press BR-F30's [Sí] with the config a flow's required documents come from."""
    roles = IntakeRoles(reprocess_min_interval_s=0, field_ask=field_ask_setup(load_config(EXAMPLE_CONFIG)))
    async with pool.connection() as conn:
        await handle_inbound(
            conn,
            _press(invoice_id, "xml_ok", profile_id, 0, menu),
            max_queued_per_sender=MAX_QUEUED,
            media_max_bytes=MEDIA_MAX_BYTES,
            timezone=TIMEZONE,
            roles=roles,
        )


@pytest.mark.parametrize("parked", [False, True])
async def test_xml_ok_delivers_once_and_stores_the_buyer(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], parked: bool
) -> None:
    """BR-F30, D246: [Sí] stores the XML's buyer and delivers once, parked or not; a second tap is stale."""
    profile_id = _profile()
    invoice_id = await _xml_parked(db_pool, profile_id)
    if parked:
        await _park(db_pool, invoice_id, CONFIRMING, "BR-F30")

    await _press_xml_ok(db_pool, invoice_id, profile_id)
    await _press_xml_ok(db_pool, invoice_id, profile_id)

    async with db_pool.connection() as conn:
        assert await _invoice_row(conn, invoice_id) == (DELIVERING, "BR-F30")
        assert await _jobs(conn, invoice_id) == ["deliver"]
        answers = (await load_flow_data(conn, invoice_id))["answers"]
    assert answers == {"xml_buyer": XML_BUYER}


async def test_xml_ok_follows_the_documents_the_owner_chose(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-F30, Q48: [Sí] delivers an XML-only invoice when the owner's choice asks only for XML."""

    async def xml_only(_conn: AsyncConnection[Any], _name: str, flow: Flow) -> Flow:
        return flow.model_copy(update={"required_docs": ["xml"]})

    profile_id = _profile()
    invoice_id = await _xml_parked(db_pool, profile_id)
    async with db_pool.connection() as conn, conn.transaction():
        await conn.execute("DELETE FROM files WHERE invoice_id = %s AND kind = 'pdf'", (invoice_id,))
    settings = intake_settings(load_config(EXAMPLE_CONFIG), xml_only)
    async with db_pool.connection() as conn:
        await handle_inbound(
            conn,
            _press(invoice_id, "xml_ok", profile_id, 0, 1),
            max_queued_per_sender=MAX_QUEUED,
            media_max_bytes=MEDIA_MAX_BYTES,
            timezone=TIMEZONE,
            roles=settings.roles,
        )

    async with db_pool.connection() as conn:
        assert await _invoice_row(conn, invoice_id) == (DELIVERING, "BR-F30")


async def test_xml_ok_from_an_older_question_is_stale(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-F30, BR-S02: [Sí] from an earlier question never accepts the buyer asked about now."""
    profile_id = _profile()
    invoice_id = await _xml_parked(db_pool, profile_id)

    await _press_xml_ok(db_pool, invoice_id, profile_id, menu=0)

    async with db_pool.connection() as conn:
        assert await _invoice_row(conn, invoice_id) == (CONFIRMING, "BR-F30")
        assert await _jobs(conn, invoice_id) == []


async def test_cancel_on_the_xml_question_cancels(db_pool: AsyncConnectionPool[AsyncConnection[Any]]) -> None:
    """BR-F30: [Cancelar] cancels the parked invoice."""
    profile_id = _profile()
    invoice_id = await _xml_parked(db_pool, profile_id)

    await _press_once(db_pool, invoice_id, CANCEL_ACTION, profile_id)

    async with db_pool.connection() as conn:
        assert (await _invoice_row(conn, invoice_id))[0] == CANCELLED


@pytest.mark.parametrize(("name", "value"), [("numero", "999"), ("num_doc_adq", "20000000003")])
async def test_an_edit_drops_the_fetched_files_and_the_answer(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], name: str, value: str
) -> None:
    """R-3.5, D246: a changed key or buyer drops the fetched documents and BR-F30's answer."""
    profile_id = _profile()
    invoice_id = await _xml_parked(db_pool, profile_id)
    async with db_pool.connection() as conn, conn.transaction():
        await merge_flow_data(conn, invoice_id, {"answers": {"xml_buyer": XML_BUYER, "xml_seen": XML_BUYER}})

    async with db_pool.connection() as conn, conn.transaction():
        await apply_fields(
            conn, _press(invoice_id, CANCEL_ACTION, profile_id), invoice_id, parse_field(name, value)
        )

    async with db_pool.connection() as conn:
        assert (await _invoice_row(conn, invoice_id))[0] == ROUTING
        assert await get_file_path(conn, invoice_id, "pdf") is None
        assert await get_file_path(conn, invoice_id, "xml") is None
        kept = {} if name == "numero" else {"xml_seen": XML_BUYER}
        assert (await load_flow_data(conn, invoice_id))["answers"] == kept


@pytest.mark.parametrize(
    ("name", "value"), [("numero", "999"), ("num_doc_adq", "20000000003"), ("total", "123.45")]
)
async def test_an_edit_that_routes_again_spends_the_perunio_choice(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], name: str, value: str
) -> None:
    """R-S5: the Perunio choice was for the old values, so the edit's new round runs the flow as set."""
    profile_id = _profile()
    invoice_id = await _xml_parked(db_pool, profile_id)
    async with db_pool.connection() as conn, conn.transaction():
        await merge_flow_data(conn, invoice_id, {PERUNIO_CHOSEN: True})

    async with db_pool.connection() as conn, conn.transaction():
        await apply_fields(
            conn, _press(invoice_id, CANCEL_ACTION, profile_id), invoice_id, parse_field(name, value)
        )

    async with db_pool.connection() as conn:
        assert (await load_flow_data(conn, invoice_id))[PERUNIO_CHOSEN] is False


@pytest.mark.parametrize(
    ("name", "value", "kept"), [("numero", "999", False), ("num_doc_adq", "20000000003", True)]
)
async def test_an_edit_drops_later_uploads_only_when_the_key_changes(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], name: str, value: str, kept: bool
) -> None:
    """R-3.5, D246: the file the invoice arrived as stays; an old key's upload goes and is not taken again."""
    profile_id = _profile()
    invoice_id = await _confirming_invoice(db_pool, profile_id, "BR-F30")
    async with db_pool.connection() as conn, conn.transaction():
        await save_reading(conn, invoice_id, _reading())
        for kind, ref in (("pdf", "original"), ("xml", "upload")):
            record = FileRecord(
                kind=kind, local_path=f"/synthetic/{ref}", remote_ref=ref, sha256="0" * 64, size=1
            )
            await add_file(conn, invoice_id, record)

    async with db_pool.connection() as conn, conn.transaction():
        await apply_fields(
            conn, _press(invoice_id, CANCEL_ACTION, profile_id), invoice_id, parse_field(name, value)
        )

    async with db_pool.connection() as conn:
        assert await get_file_path(conn, invoice_id, "pdf") == "/synthetic/original"
        assert (await get_file_path(conn, invoice_id, "xml") is not None) is kept
        rejected = await record_upload_rejection(conn, invoice_id, "upload", "BR-F30")
    assert rejected is kept


async def test_invalid_ok_on_a_filed_invoice_checks_the_row_before_the_fetch(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-D30: the early row is settled before the accepted comprobante is fetched."""
    profile_id = _profile()
    invoice_id = await _confirm_invalid_invoice(db_pool, profile_id, RULE_ANNULLED)
    async with db_pool.connection() as conn, conn.transaction():
        await set_pending_row(conn, invoice_id, ("key", "flow"))

    async with db_pool.connection() as conn:
        await handle_inbound(
            conn,
            _press(invoice_id, INVALID_OK_ACTION, profile_id),
            max_queued_per_sender=MAX_QUEUED,
            media_max_bytes=MEDIA_MAX_BYTES,
            timezone=TIMEZONE,
        )
        jobs = await _jobs(conn, invoice_id)

    assert jobs == ["file_pending", "fetch"]
