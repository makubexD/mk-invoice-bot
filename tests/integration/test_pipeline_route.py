"""Integration tests for the route handler and its summary (S4.2)."""

from __future__ import annotations

import asyncio
import dataclasses
import hashlib
import itertools
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any, Literal, cast
from uuid import uuid4

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from invoicebot.channels.base import Attachment, InboundMessage
from invoicebot.channels.buttons import button_id
from invoicebot.config.loader import load_config
from invoicebot.config.models import Brand, Config, MediaMaxBytes, Store, StoreDirectory
from invoicebot.extract.buyer_match import match_buyer, neighbour_rucs
from invoicebot.extract.fields import BUYER_NAME, UNCHECKED_BUYER_RUC, Field, Flag, Reading
from invoicebot.extract.qr_payload import INFERRED_CONFIDENCE
from invoicebot.gaps.kinds import fingerprint
from invoicebot.github.issue_text import IssueFields, issue_marker, render_issue
from invoicebot.pipeline.edits import apply_fields, parse_field
from invoicebot.pipeline.extract import ROUTE_STEP
from invoicebot.pipeline.handlers import MEGABYTE
from invoicebot.pipeline.intake import handle_inbound
from invoicebot.pipeline.park import park_stale_questions
from invoicebot.pipeline.route import make_route_handler
from invoicebot.pipeline.steps import CORRECT_ROW_STEP, FETCH_PROGRESS_STEP
from invoicebot.pipeline.summary_post import post_summary
from invoicebot.pipeline.validate import VALIDATE_STEP, make_validate_handler
from invoicebot.queue.jobs import Job, enqueue
from invoicebot.routing.router import CompiledRule
from invoicebot.rules.messages_es import SUMMARY_MOVING, SUMMARY_MOVING_QUIET
from invoicebot.store.flow_b import load_flow_data, merge_flow_data
from invoicebot.store.invoices import (
    FileRecord,
    add_file,
    create_invoice,
    editing_field,
    load_reading,
    save_reading,
    set_pending_row,
    set_state,
)

pytestmark = pytest.mark.asyncio(loop_scope="session")

EXAMPLE = Path(__file__).resolve().parents[2] / "config" / "example.yaml"
#: The owner timezone, for the dates a command prints (S11.4).
TIMEZONE = "America/Lima"
MEDIA_MAX_BYTES = MediaMaxBytes(image=10 * MEGABYTE, pdf=10 * MEGABYTE, xml=MEGABYTE, zip=10 * MEGABYTE)
# Both values come from tests/synthetic_rucs.txt; the unknown buyer fails its check digit.
OWNER_RUC = "20000000001"
WORK_RUC = "51900000000"
UNKNOWN_BUYER_RUC = "20000000002"
DNI_BUYER = "40000001"
#: Buyer RUCs used only by the BR-R06 tests, each failing its check digit (synthetic).
THRICE_BUYER_RUC = "20000000006"
TWICE_BUYER_RUC = "20000000007"
EDITED_BUYER_RUC = "20000000008"
#: A buyer DNI used only by the BR-R06 DNI subject test (synthetic).
THRICE_BUYER_DNI = "40000002"
OWNER_FLOW = "personal_google"
WORK_FLOW = "work_microsoft"
FULL_PROFILE = "yo"
LIMITED_PROFILE = "asistente"
RULES = (
    CompiledRule(id="BR-R01", flow=OWNER_FLOW, when={"num_doc_adq": frozenset({OWNER_RUC})}),
    CompiledRule(id="BR-R02", flow=WORK_FLOW, when={"num_doc_adq": frozenset({WORK_RUC})}),
)
FACTURA = "01"
BOLETA = "03"
OLD_INVOICE_DAYS = 400
#: Each invoice gets its own numero, so one test's natural key never hides another's (D93).
_NEXT_NUMERO = itertools.count(20000)


def _config(profile_id: str, template: str) -> Config:
    """Return the example config with one profile, copied from ``template``, under ``profile_id``."""
    cfg = load_config(EXAMPLE)
    return cfg.model_copy(update={"profiles": {profile_id: cfg.profiles[template]}})


def _config_with_confirm(profile_id: str, template: str, mode: str) -> Config:
    """Return the example config with routing's ``confirm_mode`` replaced (D126)."""
    cfg = _config(profile_id, template)
    return cfg.model_copy(update={"routing": cfg.routing.model_copy(update={"confirm_mode": mode})})


def _field(
    value: str,
    confidence: float = 1.0,
    flag: Flag | None = None,
    source: str = "qr",
) -> Field:
    return Field(value=value, source=source, confidence=confidence, flag=flag)


def _reading(
    fecha: date,
    *,
    buyer: str = WORK_RUC,
    buyer_type: str = "6",
    tipo: str = FACTURA,
    tipo_flag: Flag | None = None,
    total: str = "49.90",
) -> Reading:
    """Build a reading of an invoice to ``buyer`` with its own numero."""
    return Reading(
        fields={
            "ruc_emisor": _field(OWNER_RUC),
            "tipo": _field(tipo, flag=tipo_flag),
            "serie": _field("F001"),
            "numero": _field(str(next(_NEXT_NUMERO))),
            "igv": _field("7.61"),
            "total": _field(total),
            "fecha_emision": _field(fecha.isoformat()),
            "tipo_doc_adq": _field(buyer_type),
            "num_doc_adq": _field(buyer),
        },
        document_url=None,
    )


def _reading_with_name(fecha: date, *, total: str = "49.90") -> Reading:
    """Build a reading whose issuer name came from the padrón (D188)."""
    reading = _reading(fecha, total=total)
    fields = dict(reading.fields)
    fields["razon_social"] = _field("ACME S.A.C.", source="padron")
    return Reading(fields=fields, document_url=None)


def _ocr_buyer_reading(fecha: date, *, buyer: str = WORK_RUC, buyer_type: str = "6") -> Reading:
    """Build a reading whose buyer was read by OCR at confidence 0.5 (BR-R04)."""
    reading = _reading(fecha, buyer=buyer, buyer_type=buyer_type)
    fields = dict(reading.fields)
    fields["num_doc_adq"] = _field(buyer, source="ocr", confidence=0.5)
    return Reading(fields=fields, document_url=None)


async def _today(pool: AsyncConnectionPool[AsyncConnection[Any]]) -> date:
    """Return today in Lima from the database clock, as the handler sees it."""
    async with pool.connection() as conn:
        cur = await conn.execute("SELECT (now() AT TIME ZONE 'America/Lima')::date")
        row = await cur.fetchone()
    assert row is not None
    return cast(date, row[0])


async def _routing_invoice(
    pool: AsyncConnectionPool[AsyncConnection[Any]],
    profile_id: str,
    reading: Reading,
    invoice_id: int | None = None,
    answers: dict[str, Any] | None = None,
) -> int:
    """Save ``reading`` (and stored answers) on an invoice and move it to ROUTING."""
    async with pool.connection() as conn, conn.transaction():
        if invoice_id is None:
            invoice_id = await create_invoice(conn, profile_id, "whatsapp")
        await save_reading(conn, invoice_id, reading)
        if answers:
            await merge_flow_data(conn, invoice_id, {"answers": answers})
        await set_state(conn, invoice_id, "ROUTING")
    return invoice_id


def _press(invoice_id: int, action: str, profile_id: str) -> InboundMessage:
    """Build a canonical button press for the invoice and action."""
    return InboundMessage(
        channel="whatsapp",
        external_id=uuid4().hex,
        profile_id=profile_id,
        sender_role="owner",
        button_id=button_id(invoice_id, action),
        received_at=datetime.now(UTC),
    )


def _text_message(profile_id: str, text: str) -> InboundMessage:
    """Build a canonical text message from the profile."""
    return InboundMessage(
        channel="whatsapp",
        external_id=uuid4().hex,
        profile_id=profile_id,
        sender_role="owner",
        text=text,
        received_at=datetime.now(UTC),
    )


def _job(job_id: int, invoice_id: int, step: str = ROUTE_STEP) -> Job:
    """Build the leased job row a handler receives."""
    return Job(
        id=job_id,
        invoice_id=invoice_id,
        step=step,
        attempts=0,
        crashes=0,
        lease_until=datetime.now(UTC),
    )


async def _run(
    pool: AsyncConnectionPool[AsyncConnection[Any]],
    cfg: Config,
    invoice_id: int,
    directory: StoreDirectory | None = None,
    job: Job | None = None,
) -> None:
    await make_route_handler(pool, cfg, directory or StoreDirectory(stores={}, portals={}), RULES)(
        job or _job(1, invoice_id)
    )


async def _run_validate(
    pool: AsyncConnectionPool[AsyncConnection[Any]], cfg: Config, invoice_id: int
) -> None:
    """Run the validate step with validation off, as the app wires it (D124)."""
    await make_validate_handler(pool, cast(Any, None), None, cfg)(_job(1, invoice_id, VALIDATE_STEP))
    # D206: the fetch step's first attempt posts the summary; stand in for it here
    async with pool.connection() as conn, conn.transaction():
        await post_summary(conn, cfg, invoice_id)


def _store(ruc: str, *comercios: str) -> Store:
    """Build a synthetic store with one brand per ``comercio``."""
    return Store(
        ruc=ruc,
        razon_social="Comercio Sintético",
        tipo="restaurante",
        brands=[Brand(comercio=comercio) for comercio in comercios],
        portal=None,
    )


def _directory(store: Store) -> StoreDirectory:
    """Build a store directory holding only ``store``."""
    return StoreDirectory(stores={store.ruc: store}, portals={})


async def _invoice(conn: AsyncConnection[Any], invoice_id: int) -> tuple[str, str | None, str | None]:
    """Return ``(state, rule_id, flow_id)`` of an invoice."""
    cur = await conn.execute("SELECT state, rule_id, flow_id FROM invoices WHERE id = %s", (invoice_id,))
    row = await cur.fetchone()
    assert row is not None
    return row[0], row[1], row[2]


async def _stored_key(conn: AsyncConnection[Any], invoice_id: int) -> str | None:
    """Return the natural key stored on invoice_id, or None when it holds none (D93)."""
    cur = await conn.execute("SELECT natural_key FROM invoices WHERE id = %s", (invoice_id,))
    row = await cur.fetchone()
    assert row is not None
    return row[0]


async def _jobs(conn: AsyncConnection[Any], invoice_id: int) -> list[str]:
    """Return the steps of the invoice's queued jobs, in insertion order."""
    cur = await conn.execute("SELECT step FROM jobs WHERE invoice_id = %s ORDER BY id", (invoice_id,))
    return [str(step) for (step,) in await cur.fetchall()]


async def _latest_job_id(
    pool: AsyncConnectionPool[AsyncConnection[Any]], invoice_id: int, step: str = ROUTE_STEP
) -> int:
    """Return the id of the invoice's newest queued job for ``step``."""
    async with pool.connection() as conn:
        cur = await conn.execute(
            "SELECT id FROM jobs WHERE invoice_id = %s AND step = %s ORDER BY id DESC LIMIT 1",
            (invoice_id, step),
        )
        row = await cur.fetchone()
    assert row is not None
    return int(row[0])


async def _texts(conn: AsyncConnection[Any], profile_id: str, rule_id: str | None = None) -> list[str]:
    """Return the outbox texts for ``profile_id``, optionally only under ``rule_id``."""
    cur = await conn.execute(
        """
        SELECT payload_json->>'text'
        FROM outbox
        WHERE "to" = %s AND (%s::text IS NULL OR payload_json->>'rule_id' = %s)
        ORDER BY id
        """,
        (profile_id, rule_id, rule_id),
    )
    return [str(text) for (text,) in await cur.fetchall()]


async def _gap(conn: AsyncConnection[Any], buyer: str) -> tuple[str, int, Any] | None:
    """Return ``(kind, count, raised_at)`` of the buyer's UNROUTED_BUYER gap, if any."""
    cur = await conn.execute(
        "SELECT kind, count, raised_at FROM gaps WHERE fingerprint = %s",
        (fingerprint("UNROUTED_BUYER", buyer),),
    )
    return await cur.fetchone()


async def _outbox(conn: AsyncConnection[Any], profile_id: str) -> list[tuple[str, str | None, Any]]:
    """Return the outbox's ``(text, rule_id, buttons)`` rows for ``profile_id``, oldest first."""
    cur = await conn.execute(
        """
        SELECT payload_json->>'text', payload_json->>'rule_id', payload_json->'buttons'
        FROM outbox
        WHERE "to" = %s
        ORDER BY id
        """,
        (profile_id,),
    )
    rows = await cur.fetchall()
    return [(str(text), rule_id, buttons) for text, rule_id, buttons in rows]


async def _route_one(
    pool: AsyncConnectionPool[AsyncConnection[Any]],
    reading: Reading,
    template: str = FULL_PROFILE,
) -> tuple[tuple[str, str | None, str | None], list[str]]:
    """Route one invoice of a fresh profile; return its row and its outbox texts."""
    profile_id = f"{template}-{uuid4().hex}"
    cfg = _config(profile_id, template)
    invoice_id = await _routing_invoice(pool, profile_id, reading)
    await _run(pool, cfg, invoice_id)
    async with pool.connection() as conn:
        return await _invoice(conn, invoice_id), await _texts(conn, profile_id)


async def _route_and_validate_one(
    pool: AsyncConnectionPool[AsyncConnection[Any]],
    reading: Reading,
    template: str = FULL_PROFILE,
    answers: dict[str, Any] | None = None,
) -> tuple[tuple[str, str | None, str | None], list[str]]:
    """Route one invoice of a fresh profile then validate it with validation off (D124)."""
    profile_id = f"{template}-{uuid4().hex}"
    cfg = _config(profile_id, template)
    invoice_id = await _routing_invoice(pool, profile_id, reading, answers=answers)
    await _run(pool, cfg, invoice_id)
    await _run_validate(pool, cfg, invoice_id)
    async with pool.connection() as conn:
        return await _invoice(conn, invoice_id), await _texts(conn, profile_id)


async def test_work_factura_is_routed_to_validating(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-3.1, R-3.4, D124: a factura to the work RUC waits in VALIDATING with no message yet."""
    today = await _today(db_pool)
    reading = _reading(today)

    row, texts = await _route_one(db_pool, reading)

    assert row == ("VALIDATING", "BR-R02", WORK_FLOW)
    assert texts == []


async def test_validate_off_sends_the_routed_summary(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-4.1, D124: route then validate (off) gives the old summary, buttons and one fetch job."""
    profile_id = f"{FULL_PROFILE}-{uuid4().hex}"
    cfg = _config(profile_id, FULL_PROFILE)
    today = await _today(db_pool)
    reading = _reading(today)
    invoice_id = await _routing_invoice(db_pool, profile_id, reading)

    await _run(db_pool, cfg, invoice_id)
    async with db_pool.connection() as conn:
        assert await _invoice(conn, invoice_id) == ("VALIDATING", "BR-R02", WORK_FLOW)
        assert await _jobs(conn, invoice_id) == [VALIDATE_STEP]
        assert await _outbox(conn, profile_id) == []

    await _run_validate(db_pool, cfg, invoice_id)

    async with db_pool.connection() as conn:
        row = await _invoice(conn, invoice_id)
        outbox = await _outbox(conn, profile_id)
        jobs = await _jobs(conn, invoice_id)
    assert row == ("FETCHING_DOCS", "BR-R02", WORK_FLOW)
    assert jobs == [VALIDATE_STEP, "fetch", FETCH_PROGRESS_STEP]
    assert len(outbox) == 1
    text, rule_id, buttons = outbox[0]
    assert rule_id == "BR-R02"
    assert text.startswith(f"🧾 Factura F001-{reading.value('numero')} · {today:%d/%m/%Y}")
    assert "Trabajo (Microsoft)" in text
    assert "Revisa" not in text
    assert "Deducido" not in text
    assert buttons == []  # D189: every required field came from the QR


async def test_happy_path_sends_ack_and_summary(db_pool: AsyncConnectionPool[AsyncConnection[Any]]) -> None:
    """R-3.4, BR-S09, D124: a photo routed end to end leaves exactly the ack and the summary."""
    profile_id = f"{FULL_PROFILE}-{uuid4().hex}"
    cfg = _config(profile_id, FULL_PROFILE)
    msg = InboundMessage(
        channel="whatsapp",
        external_id=uuid4().hex,
        profile_id=profile_id,
        sender_role="owner",
        attachments=[Attachment(kind="photo", media_ref="media-1", mime="image/jpeg", size=1024)],
        received_at=datetime.now(UTC),
    )
    async with db_pool.connection() as conn:
        intake = await handle_inbound(
            conn, msg, max_queued_per_sender=5, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
    assert intake.invoice_id is not None
    await _routing_invoice(db_pool, profile_id, _reading(await _today(db_pool)), intake.invoice_id)

    await _run(db_pool, cfg, intake.invoice_id)
    async with db_pool.connection() as conn:
        assert len(await _texts(conn, profile_id)) == 1

    await _run_validate(db_pool, cfg, intake.invoice_id)

    async with db_pool.connection() as conn:
        texts = await _texts(conn, profile_id)
        summaries = await _texts(conn, profile_id, "BR-R02")
    assert len(texts) == 2
    assert len(summaries) == 1


async def test_boleta_to_work_ruc_is_cancelled(db_pool: AsyncConnectionPool[AsyncConnection[Any]]) -> None:
    """BR-R08: a boleta routed to the facturas-only work flow is cancelled with BR-R08's message."""
    row, texts = await _route_one(db_pool, _reading(await _today(db_pool), tipo=BOLETA))

    assert row == ("CANCELLED", "BR-R08", None)
    assert texts == [
        "Este comprobante es una boleta, y Trabajo (Microsoft) solo acepta facturas. No lo proceso."
    ]


@pytest.mark.parametrize("number", ["00000000000", "0"])
async def test_a_placeholder_buyer_is_not_another_company(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], number: str
) -> None:
    """BR-R11, D246: a buyer of zeros names nobody, so the flow menu is offered."""
    reading = _reading(await _today(db_pool), buyer=number, buyer_type="0", tipo=BOLETA)
    _, profile_id, invoice_id = await _asked(db_pool, reading)

    row, _ = await _sent(db_pool, profile_id, invoice_id)

    assert row[1] != "BR-R11"


@pytest.mark.parametrize("buyer_type", ["6", "0"])
async def test_another_companys_receipt_gets_no_flow_menu(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], buyer_type: str
) -> None:
    """BR-R11, D246: a RUC that is not ours is named, with [Corregir cliente] and [Cancelar] only."""
    reading = _reading(await _today(db_pool), buyer=UNKNOWN_BUYER_RUC, buyer_type=buyer_type)
    _, profile_id, invoice_id = await _asked(db_pool, reading)

    row, sent = await _sent(db_pool, profile_id, invoice_id)

    assert row == ("CONFIRMING", "BR-R11")
    named = "RUC" if buyer_type == "6" else "documento"
    [(text, _, buttons)] = sent
    assert text == (
        f"Este comprobante está a nombre del {named} {UNKNOWN_BUYER_RUC}, que es otra empresa. "
        "Si leí mal el cliente, corrígelo; si no, cancélalo."
    )
    assert buttons == [
        {"id": button_id(invoice_id, "fix_buyer"), "title": "Corregir cliente"},
        {"id": button_id(invoice_id, "cancel"), "title": "Cancelar"},
    ]


async def _park(pool: AsyncConnectionPool[AsyncConnection[Any]], invoice_id: int) -> None:
    """Age the question past the parking limit and park it (R-3.7)."""
    async with pool.connection() as conn:
        await conn.execute(
            "UPDATE invoices SET updated_at = now() - interval '25 hours' WHERE id = %s", (invoice_id,)
        )
    await park_stale_questions(pool, 24)


async def _press_fix_buyer(
    pool: AsyncConnectionPool[AsyncConnection[Any]], profile_id: str, invoice_id: int
) -> None:
    async with pool.connection() as conn:
        press = _press(invoice_id, "fix_buyer", profile_id)
        await handle_inbound(
            conn, press, max_queued_per_sender=5, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )


async def test_corregir_cliente_on_a_parked_invoice_asks_and_routes_our_ruc(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-R11, BR-E09, D94: the press unparks it and asks for the buyer; our RUC then routes."""
    reading = _reading(await _today(db_pool), buyer=UNKNOWN_BUYER_RUC)
    cfg, profile_id, invoice_id = await _asked(db_pool, reading)
    await _park(db_pool, invoice_id)

    await _press_fix_buyer(db_pool, profile_id, invoice_id)

    row, sent = await _sent(db_pool, profile_id, invoice_id)
    assert row == ("CONFIRMING", "BR-R11")
    assert sent[-1][1] == "BR-E09"
    async with db_pool.connection() as conn:
        assert await editing_field(conn, invoice_id) == "num_doc_adq"
        await handle_inbound(
            conn,
            _text_message(profile_id, OWNER_RUC),
            max_queued_per_sender=5,
            media_max_bytes=MEDIA_MAX_BYTES,
            timezone=TIMEZONE,
        )
    await _run(db_pool, cfg, invoice_id, job=_job(await _latest_job_id(db_pool, invoice_id), invoice_id))
    async with db_pool.connection() as conn:
        assert await _invoice(conn, invoice_id) == ("VALIDATING", "BR-R01", OWNER_FLOW)


async def test_yes_on_a_parked_tipo_question_answers_it(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-R12, D94: a press on a parked invoice's tipo question still answers it."""
    reading = _reading(await _today(db_pool), tipo=BOLETA, tipo_flag="inferred")
    cfg, profile_id, invoice_id = await _asked(db_pool, reading)
    await _park(db_pool, invoice_id)

    await _answer(db_pool, cfg, profile_id, invoice_id, "yes")

    row, _ = await _sent(db_pool, profile_id, invoice_id)
    assert row == ("CANCELLED", "BR-R08")


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def _padron_without_the_unknown_buyer(db_pool: AsyncConnectionPool[AsyncConnection[Any]]) -> None:
    """Other modules' tests leave this RUC in the padrón; these texts assume it is not there."""
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM padron WHERE ruc = %s", (int(UNKNOWN_BUYER_RUC),))


async def _named_in_padron(db_pool: AsyncConnectionPool[AsyncConnection[Any]], name: str) -> None:
    async with db_pool.connection() as conn:
        await conn.execute(
            "INSERT INTO padron (ruc, razon_social, estado, condicion) VALUES (%s, %s, 'ACTIVO', 'HABIDO')",
            (int(UNKNOWN_BUYER_RUC), name),
        )


def _inferred_buyer_reading(fecha: date) -> Reading:
    """Build a reading whose buyer OCR inferred (D212): doubtful at any confidence."""
    reading = _reading(fecha, buyer=UNKNOWN_BUYER_RUC)
    fields = dict(reading.fields)
    fields["num_doc_adq"] = _field(UNKNOWN_BUYER_RUC, source="ocr", confidence=1.0, flag="inferred")
    return Reading(fields=fields, document_url=None)


@pytest.mark.parametrize(
    ("kind", "named"),
    [("sure", True), ("ocr below threshold", False), ("inferred", False)],
)
async def test_the_flow_question_names_a_buyer_the_padron_knows(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], kind: str, named: bool
) -> None:
    """BR-R03: the padrón's razón social follows a RUC read with confidence, never a doubtful one."""
    await _named_in_padron(db_pool, "COMERCIAL EJEMPLO S.A.C.")
    today = await _today(db_pool)
    readings = {
        "sure": _reading(today, buyer=UNKNOWN_BUYER_RUC),
        "ocr below threshold": _ocr_buyer_reading(today, buyer=UNKNOWN_BUYER_RUC),
        "inferred": _inferred_buyer_reading(today),
    }

    _, texts = await _route_one(db_pool, readings[kind])

    assert ("(COMERCIAL EJEMPLO S.A.C.)" in texts[0]) is named
    # A doubtful buyer is asked about first (BR-R04), which shows the number and no company.
    assert (f"del RUC {UNKNOWN_BUYER_RUC}" in texts[0]) is named
    assert UNKNOWN_BUYER_RUC in texts[0]


async def test_the_refusal_names_a_buyer_the_padron_knows(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-R07: under ``unmatched: reject`` the refusal also shows the razón social."""
    await _named_in_padron(db_pool, "COMERCIAL EJEMPLO S.A.C.")
    reading = _reading(await _today(db_pool), buyer=UNKNOWN_BUYER_RUC)

    _, profile_id, invoice_id = await _asked(db_pool, reading, "reject")

    row, sent = await _sent(db_pool, profile_id, invoice_id)
    assert row == ("CANCELLED", "BR-R07")
    assert [text for text, _, _ in sent] == [
        f"Este comprobante está a nombre del RUC {UNKNOWN_BUYER_RUC} (COMERCIAL EJEMPLO S.A.C.), "
        "que no corresponde a ninguno de tus flujos, así que no lo proceso."
    ]


async def test_three_unrouted_invoices_raise_one_unrouted_buyer_gap(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-R06: three unrouted invoices with one buyer RUC raise one UNROUTED_BUYER gap."""
    profile_id = f"{FULL_PROFILE}-{uuid4().hex}"
    cfg = _config(profile_id, FULL_PROFILE)
    today = await _today(db_pool)
    invoice_ids: list[int] = []
    for _ in range(3):
        invoice_id = await _routing_invoice(db_pool, profile_id, _reading(today, buyer=THRICE_BUYER_RUC))
        await _run(db_pool, cfg, invoice_id)
        invoice_ids.append(invoice_id)

    async with db_pool.connection() as conn:
        gap = await _gap(conn, THRICE_BUYER_RUC)
        questions = await _texts(conn, profile_id, "BR-R11")
        admins = await _texts(conn, profile_id, "GAP_admin")

    assert len(set(invoice_ids)) == 3
    assert gap is not None
    kind, count, raised_at = gap
    assert kind == "UNROUTED_BUYER"
    assert count == 3
    assert raised_at is not None
    assert len(questions) == 3
    assert all(THRICE_BUYER_RUC in text for text in questions)
    assert admins == []


async def test_an_invoice_routed_again_is_counted_once_toward_the_gap(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-R06: editing one invoice twice does not raise the unknown-buyer count again."""
    profile_id = f"{FULL_PROFILE}-{uuid4().hex}"
    cfg = _config(profile_id, FULL_PROFILE)
    today = await _today(db_pool)
    invoice_id = await _routing_invoice(db_pool, profile_id, _reading(today, buyer=EDITED_BUYER_RUC))
    for _ in range(3):
        async with db_pool.connection() as conn:
            await conn.execute("UPDATE invoices SET state = 'ROUTING' WHERE id = %s", (invoice_id,))
        await _run(db_pool, cfg, invoice_id)

    async with db_pool.connection() as conn:
        gap = await _gap(conn, EDITED_BUYER_RUC)
        questions = await _texts(conn, profile_id, "BR-R11")

    assert gap == ("UNROUTED_BUYER", 1, None)
    assert len(questions) == 3


async def _forget_person_gap(db_pool: AsyncConnectionPool[AsyncConnection[Any]]) -> None:
    """Delete the gap every non-RUC buyer shares, which other tests in this database also feed (D233)."""
    shared = fingerprint("UNROUTED_BUYER", "persona")
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM invoice_gaps WHERE fingerprint = %s", (shared,))
        await conn.execute("DELETE FROM gaps WHERE fingerprint = %s", (shared,))
        await conn.execute("DELETE FROM outbox WHERE payload_json->>'fingerprint' = %s", (shared,))


@pytest.mark.parametrize(
    ("buyer", "buyer_type", "subject"),
    [
        (THRICE_BUYER_RUC, "6", f"RUC {THRICE_BUYER_RUC}"),
        (THRICE_BUYER_DNI, "1", f"DNI {THRICE_BUYER_DNI}"),
        ("10000000001", "6", "RUC 10000000001"),
    ],
)
async def test_unrouted_buyer_gap_subject_names_the_document_type(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], buyer: str, buyer_type: str, subject: str
) -> None:
    """BR-R06, D232, D235: the subject names the document; only a company's RUC enters the fingerprint."""
    profile_id = f"{FULL_PROFILE}-{uuid4().hex}"
    cfg = _config(profile_id, FULL_PROFILE)
    today = await _today(db_pool)
    await _forget_person_gap(db_pool)
    for _ in range(3):
        reading = _reading(today, buyer=buyer, buyer_type=buyer_type, tipo=BOLETA)
        await _run(db_pool, cfg, await _routing_invoice(db_pool, profile_id, reading))

    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT subject, fingerprint FROM gaps WHERE subject = %s", (subject,))
        row = await cur.fetchone()

    assert row is not None
    assert row[0] == subject
    # D233, D235: only a company's RUC stays in the fingerprint; every person shares one.
    assert row[1] == fingerprint("UNROUTED_BUYER", buyer if buyer == THRICE_BUYER_RUC else "persona")


async def test_unrouted_dni_buyers_share_one_gap_without_the_dni(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-11.12, D233: two DNI buyers share one gap, and its issue holds no DNI and no hash of one."""
    profile_id = f"{FULL_PROFILE}-{uuid4().hex}"
    cfg = _config(profile_id, FULL_PROFILE)
    github = cfg.gaps.github.model_copy(update={"enabled": True})
    cfg = cfg.model_copy(update={"gaps": cfg.gaps.model_copy(update={"github": github})})
    today = await _today(db_pool)
    buyers = (DNI_BUYER, DNI_BUYER, THRICE_BUYER_DNI)
    shared = fingerprint("UNROUTED_BUYER", "persona")
    await _forget_person_gap(db_pool)
    for buyer in buyers:
        reading = _reading(today, buyer=buyer, buyer_type="1", tipo=BOLETA)
        await _run(db_pool, cfg, await _routing_invoice(db_pool, profile_id, reading))

    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT count, subject FROM gaps WHERE fingerprint = %s", (shared,))
        counts = await cur.fetchall()
        cur = await conn.execute(
            "SELECT payload_json FROM outbox WHERE channel = 'github' AND payload_json->>'fingerprint' = %s",
            (shared,),
        )
        payloads = [row[0] for row in await cur.fetchall()]

    assert counts == [(len(buyers), f"DNI {THRICE_BUYER_DNI}")]
    assert len(payloads) == 1
    names = [item.name for item in dataclasses.fields(IssueFields)]
    fields = IssueFields(**{name: payloads[0]["fields"][name] for name in names} | {"reasons": ()})
    title, body = render_issue(fields)
    assert title == "gap: UNROUTED_BUYER"
    assert issue_marker(shared) in body
    issue = f"{title}\n{body}\n{payloads[0]}"
    for buyer in set(buyers):
        assert buyer not in issue
        assert hashlib.sha256(buyer.encode()).hexdigest()[:12] not in issue


async def test_two_unrouted_invoices_do_not_raise_the_gap(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-R06: two unrouted invoices with one buyer RUC stay below the gap's threshold."""
    profile_id = f"{FULL_PROFILE}-{uuid4().hex}"
    cfg = _config(profile_id, FULL_PROFILE)
    today = await _today(db_pool)
    for _ in range(2):
        invoice_id = await _routing_invoice(db_pool, profile_id, _reading(today, buyer=TWICE_BUYER_RUC))
        await _run(db_pool, cfg, invoice_id)

    async with db_pool.connection() as conn:
        gap = await _gap(conn, TWICE_BUYER_RUC)
        questions = await _texts(conn, profile_id, "BR-R11")
        admins = await _texts(conn, profile_id, "GAP_admin")

    assert gap is not None
    _kind, count, raised_at = gap
    assert count == 2
    assert raised_at is None
    assert len(questions) == 2
    assert admins == []


async def test_profile_without_the_flow_is_cancelled(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-R05: a profile that may not use the work flow gets BR-R05 naming that flow."""
    row, texts = await _route_one(db_pool, _reading(await _today(db_pool)), LIMITED_PROFILE)

    assert row == ("CANCELLED", "BR-R05", None)
    assert texts == [
        "No tienes permiso para registrar comprobantes de Trabajo (Microsoft). "
        "Pídele al administrador que te habilite."
    ]


async def test_old_date_is_a_warning_line(db_pool: AsyncConnectionPool[AsyncConnection[Any]]) -> None:
    """D80, D126, D215: a date 400 days old routes; the warning line names the date and its value."""
    old = await _today(db_pool) - timedelta(days=OLD_INVOICE_DAYS)

    row, texts = await _route_and_validate_one(db_pool, _reading(old), answers={"confirmed": True})

    assert row == ("FETCHING_DOCS", "BR-R02", WORK_FLOW)
    assert texts[0].splitlines()[-2:] == [f"⚠️ Revisa: fecha {old:%d/%m/%Y}", SUMMARY_MOVING_QUIET]


async def test_conflict_is_a_warning_line(db_pool: AsyncConnectionPool[AsyncConnection[Any]]) -> None:
    """D80, D215: a reading with one conflict still routes, naming that field and its value."""
    base = _reading(await _today(db_pool))
    reading = Reading(
        fields={**base.fields, "numero": _field(base.value("numero") or "", flag="conflict")},
        document_url=None,
    )

    row, texts = await _route_and_validate_one(db_pool, reading)

    assert row == ("FETCHING_DOCS", "BR-R02", WORK_FLOW)
    assert texts[0].splitlines()[-2:] == [f"⚠️ Revisa: número {base.value('numero')}", SUMMARY_MOVING_QUIET]


async def test_inferred_tipo_is_named(db_pool: AsyncConnectionPool[AsyncConnection[Any]]) -> None:
    """D79: a tipo repaired from the serie letter is named on the summary's "Deducido" line."""
    reading = _reading(await _today(db_pool), tipo_flag="inferred")

    row, texts = await _route_and_validate_one(db_pool, reading)

    assert row == ("FETCHING_DOCS", "BR-R02", WORK_FLOW)
    assert texts[0].splitlines()[-2:] == [
        "ℹ️ Deducido del comprobante: tipo de comprobante",
        SUMMARY_MOVING_QUIET,
    ]


async def test_low_confidence_without_flag_is_not_named(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-R04: a field read at confidence 0.9 with no flag gets no "Deducido" line."""
    base = _reading(await _today(db_pool))
    reading = Reading(
        fields={**base.fields, "tipo": _field(FACTURA, INFERRED_CONFIDENCE)},
        document_url=None,
    )

    row, texts = await _route_and_validate_one(db_pool, reading)

    assert row == ("FETCHING_DOCS", "BR-R02", WORK_FLOW)
    assert "Deducido" not in texts[0]


async def test_routed_invoice_enqueues_one_validate_job(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """S4.2, R-4.1, D124: a routed invoice leaves exactly one queued job, the ``validate`` step."""
    profile_id = f"{FULL_PROFILE}-{uuid4().hex}"
    cfg = _config(profile_id, FULL_PROFILE)
    invoice_id = await _routing_invoice(db_pool, profile_id, _reading(await _today(db_pool)))

    await _run(db_pool, cfg, invoice_id)

    async with db_pool.connection() as conn:
        assert await _jobs(conn, invoice_id) == [VALIDATE_STEP]


async def test_refused_invoice_enqueues_no_fetch_job(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """S4.2, R-5.1: a refused invoice is cancelled with no ``fetch`` job queued."""
    profile_id = f"{FULL_PROFILE}-{uuid4().hex}"
    cfg = _config(profile_id, FULL_PROFILE)
    invoice_id = await _routing_invoice(db_pool, profile_id, _reading(await _today(db_pool), tipo=BOLETA))

    await _run(db_pool, cfg, invoice_id)

    async with db_pool.connection() as conn:
        assert "fetch" not in await _jobs(conn, invoice_id)


async def test_second_run_changes_nothing(db_pool: AsyncConnectionPool[AsyncConnection[Any]]) -> None:
    """R-9.4: running the route handler again on a routed invoice sends nothing more."""
    profile_id = f"{FULL_PROFILE}-{uuid4().hex}"
    cfg = _config(profile_id, FULL_PROFILE)
    invoice_id = await _routing_invoice(db_pool, profile_id, _reading(await _today(db_pool)))
    await _run(db_pool, cfg, invoice_id)

    await _run(db_pool, cfg, invoice_id)

    async with db_pool.connection() as conn:
        assert await _invoice(conn, invoice_id) == ("VALIDATING", "BR-R02", WORK_FLOW)
        assert await _texts(conn, profile_id) == []


async def test_total_above_cap_waits_for_confirmation(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-7.13, BR-D06: a total above the cap waits in CONFIRMING with the question and two buttons."""
    profile_id = f"{FULL_PROFILE}-{uuid4().hex}"
    cfg = _config(profile_id, FULL_PROFILE)
    reading = _reading(await _today(db_pool), total="63.50")
    invoice_id = await _routing_invoice(db_pool, profile_id, reading)

    await _run(db_pool, cfg, invoice_id)

    async with db_pool.connection() as conn:
        row = await _invoice(conn, invoice_id)
        outbox = await _outbox(conn, profile_id)
        jobs = await _jobs(conn, invoice_id)
    assert row == ("CONFIRMING", "BR-D06", WORK_FLOW)
    assert jobs == []
    assert len(outbox) == 1
    text, rule_id, buttons = outbox[0]
    assert rule_id == "BR-D06"
    assert text.startswith(f"🧾 Factura F001-{reading.value('numero')}")
    assert text.endswith(
        "Esta factura es de S/ 63.50 y el tope es S/ 50.00: se reembolsarán S/ 50.00. ¿Continúo?"
    )
    assert buttons == [
        {"id": button_id(invoice_id, "continue"), "title": "Continuar"},
        {"id": button_id(invoice_id, "cancel"), "title": "Cancelar"},
    ]


async def test_total_at_cap_routes_without_a_question(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-7.13, BR-D06: a total at the cap routes normally, with no question and its fetch job."""
    profile_id = f"{FULL_PROFILE}-{uuid4().hex}"
    cfg = _config(profile_id, FULL_PROFILE)
    invoice_id = await _routing_invoice(db_pool, profile_id, _reading(await _today(db_pool), total="50.00"))

    await _run(db_pool, cfg, invoice_id)
    await _run_validate(db_pool, cfg, invoice_id)

    async with db_pool.connection() as conn:
        row = await _invoice(conn, invoice_id)
        outbox = await _outbox(conn, profile_id)
        jobs = await _jobs(conn, invoice_id)
    assert row == ("FETCHING_DOCS", "BR-R02", WORK_FLOW)
    assert jobs == [VALIDATE_STEP, "fetch", FETCH_PROGRESS_STEP]
    assert len(outbox) == 1
    assert "¿Continúo?" not in outbox[0][0]
    assert outbox[0][2] == []  # D189: every required field came from the QR


async def test_flow_without_reimbursement_is_not_asked(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-7.13, BR-D06: a flow with no reimbursement asks nothing, even above the other flow's cap."""
    profile_id = f"{FULL_PROFILE}-{uuid4().hex}"
    cfg = _config(profile_id, FULL_PROFILE)
    invoice_id = await _routing_invoice(
        db_pool, profile_id, _reading(await _today(db_pool), buyer=OWNER_RUC, total="63.50")
    )

    await _run(db_pool, cfg, invoice_id)
    await _run_validate(db_pool, cfg, invoice_id)

    async with db_pool.connection() as conn:
        row = await _invoice(conn, invoice_id)
        outbox = await _outbox(conn, profile_id)
        jobs = await _jobs(conn, invoice_id)
    assert row == ("FETCHING_DOCS", "BR-R01", OWNER_FLOW)
    assert jobs == [VALIDATE_STEP, "fetch", FETCH_PROGRESS_STEP]
    assert len(outbox) == 1
    assert "¿Continúo?" not in outbox[0][0]
    assert outbox[0][2] == []  # D189: every required field came from the QR


async def test_routed_summary_from_qr_has_no_buttons(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-3.4, D189: a summary whose required fields all came from the QR carries no buttons."""
    profile_id = f"{FULL_PROFILE}-{uuid4().hex}"
    cfg = _config(profile_id, FULL_PROFILE)
    invoice_id = await _routing_invoice(db_pool, profile_id, _reading(await _today(db_pool)))

    await _run(db_pool, cfg, invoice_id)
    await _run_validate(db_pool, cfg, invoice_id)

    async with db_pool.connection() as conn:
        outbox = await _outbox(conn, profile_id)
    assert len(outbox) == 1
    assert outbox[0][2] == []  # D189: every required field came from the QR


async def test_dni_buyer_asks_which_flow(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-R03: an unmatched DNI buyer gets one question with a button per candidate flow plus cancel."""
    profile_id = f"{FULL_PROFILE}-{uuid4().hex}"
    cfg = _config(profile_id, FULL_PROFILE)
    invoice_id = await _routing_invoice(
        db_pool, profile_id, _reading(await _today(db_pool), buyer=DNI_BUYER, buyer_type="1")
    )

    await _run(db_pool, cfg, invoice_id)

    async with db_pool.connection() as conn:
        row = await _invoice(conn, invoice_id)
        outbox = await _outbox(conn, profile_id)
        jobs = await _jobs(conn, invoice_id)
        flow_data = await load_flow_data(conn, invoice_id)
    assert row == ("CONFIRMING", "BR-R03", None)
    assert jobs == []
    assert len(outbox) == 1
    text, rule_id, buttons = outbox[0]
    assert rule_id == "BR-R03"
    assert "del DNI 40000001" in text
    assert buttons == [
        {"id": button_id(invoice_id, "pick", 0, 0), "title": "Mi empresa (Google)"},
        {"id": button_id(invoice_id, "pick", 1, 0), "title": "Trabajo (Microsoft)"},
        {"id": button_id(invoice_id, "cancel"), "title": "Cancelar"},
    ]
    assert flow_data["choices"] == [OWNER_FLOW, WORK_FLOW]
    assert flow_data["menu"] == 0


async def test_answered_flow_is_routed_to_summary(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-R03: a stored answers.flow that is still a candidate routes straight to the summary."""
    profile_id = f"{FULL_PROFILE}-{uuid4().hex}"
    cfg = _config(profile_id, FULL_PROFILE)
    invoice_id = await _routing_invoice(
        db_pool,
        profile_id,
        _reading(await _today(db_pool), buyer=DNI_BUYER, buyer_type="1"),
        answers={"flow": WORK_FLOW},
    )

    await _run(db_pool, cfg, invoice_id)
    await _run_validate(db_pool, cfg, invoice_id)

    async with db_pool.connection() as conn:
        row = await _invoice(conn, invoice_id)
        texts = await _texts(conn, profile_id)
        jobs = await _jobs(conn, invoice_id)
        flow_data = await load_flow_data(conn, invoice_id)
    assert row == ("FETCHING_DOCS", "BR-R03", WORK_FLOW)
    assert jobs == [VALIDATE_STEP, "fetch", FETCH_PROGRESS_STEP]
    assert len(texts) == 1
    assert "➡️ Trabajo (Microsoft)" in texts[0]
    assert "choices" not in flow_data


async def test_no_candidate_for_the_tipo_is_cancelled(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-R07: an unmatched buyer whose tipo no flow accepts is cancelled with BR-R07."""
    row, texts = await _route_one(
        db_pool, _reading(await _today(db_pool), buyer=DNI_BUYER, buyer_type="1", tipo="07")
    )

    assert row == ("CANCELLED", "BR-R07", None)
    assert texts == [
        f"Este comprobante está a nombre del DNI {DNI_BUYER}, que no corresponde a ninguno "
        "de tus flujos, así que no lo proceso."
    ]


async def test_doubtful_ocr_buyer_asks_confirmation(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-R04, D226: an OCR buyer below the review threshold asks with three buttons; [Sí] and [Cambiar]
    carry the first menu number."""
    profile_id = f"{FULL_PROFILE}-{uuid4().hex}"
    cfg = _config(profile_id, FULL_PROFILE)
    invoice_id = await _routing_invoice(
        db_pool,
        profile_id,
        _ocr_buyer_reading(await _today(db_pool)),
    )

    await _run(db_pool, cfg, invoice_id)

    async with db_pool.connection() as conn:
        row = await _invoice(conn, invoice_id)
        outbox = await _outbox(conn, profile_id)
        jobs = await _jobs(conn, invoice_id)
    assert row == ("CONFIRMING", "BR-R04", WORK_FLOW)
    assert jobs == []
    assert len(outbox) == 1
    text, rule_id, buttons = outbox[0]
    assert rule_id == "BR-R04"
    assert WORK_RUC in text
    assert "Trabajo (Microsoft)" in text
    assert buttons == [
        {"id": button_id(invoice_id, "yes", 0, 0), "title": "Sí"},
        {"id": button_id(invoice_id, "change", 0, 0), "title": "Cambiar"},
        {"id": button_id(invoice_id, "cancel"), "title": "Cancelar"},
    ]


async def test_inferred_ocr_buyer_asks_confirmation_at_high_confidence(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D213: an inferred OCR buyer at confidence 0.95 asks BR-R04 with the owner flow pre-selected."""
    profile_id = f"{FULL_PROFILE}-{uuid4().hex}"
    cfg = _config(profile_id, FULL_PROFILE)
    reading = _reading(await _today(db_pool), buyer=OWNER_RUC)
    fields = dict(reading.fields)
    fields["num_doc_adq"] = _field(OWNER_RUC, source="ocr", confidence=0.95, flag="inferred")
    invoice_id = await _routing_invoice(db_pool, profile_id, Reading(fields=fields, document_url=None))

    await _run(db_pool, cfg, invoice_id)

    async with db_pool.connection() as conn:
        row = await _invoice(conn, invoice_id)
        outbox = await _outbox(conn, profile_id)
    assert row == ("CONFIRMING", "BR-R04", OWNER_FLOW)
    assert [rule_id for _, rule_id, _ in outbox] == ["BR-R04"]


async def test_inferred_qr_buyer_asks_confirmation_at_full_confidence(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D217: a buyer from a QR URL host not in qr_url_hosts is inferred, so it asks BR-R04 like an OCR one."""
    profile_id = f"{FULL_PROFILE}-{uuid4().hex}"
    cfg = _config(profile_id, FULL_PROFILE)
    reading = _reading(await _today(db_pool), buyer=OWNER_RUC)
    fields = dict(reading.fields)
    fields["num_doc_adq"] = _field(OWNER_RUC, source="qr", confidence=0.9, flag="inferred")
    invoice_id = await _routing_invoice(db_pool, profile_id, Reading(fields=fields, document_url=None))

    await _run(db_pool, cfg, invoice_id)

    async with db_pool.connection() as conn:
        row = await _invoice(conn, invoice_id)
        outbox = await _outbox(conn, profile_id)
    assert row == ("CONFIRMING", "BR-R04", OWNER_FLOW)
    assert [rule_id for _, rule_id, _ in outbox] == ["BR-R04"]


async def test_trusted_qr_buyer_routes_without_a_buyer_question(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D217: a QR buyer that is not inferred routes silently (BR-R01), as before."""
    profile_id = f"{FULL_PROFILE}-{uuid4().hex}"
    cfg = _config(profile_id, FULL_PROFILE)
    invoice_id = await _routing_invoice(db_pool, profile_id, _reading(await _today(db_pool), buyer=OWNER_RUC))

    await _run(db_pool, cfg, invoice_id)

    async with db_pool.connection() as conn:
        row = await _invoice(conn, invoice_id)
        outbox = await _outbox(conn, profile_id)
    assert row[0] != "CONFIRMING"
    assert row[1] == "BR-R01"
    assert all(rule_id != "BR-R04" for _, rule_id, _ in outbox)


#: The owner's padrón name and the RUC read for it, 2 digits off and failing its check digit, as in live #63.
OWN_NAME = "PERSONA DE EJEMPLO"
OWNER_HINT = "20000300301"
#: An issuer that is neither the owner nor near the hint (tests/synthetic_rucs.txt).
OTHER_ISSUER_RUC = "20000000010"


def _own_buyer_reading(fecha: date, read_name: str, rival_name: str) -> Reading:
    """Return a reading whose buyer ``match_buyer`` took from ``OWNER_HINT`` (D216).

    Every valid RUC within 2 digits of the hint carries ``rival_name`` in the padrón, so the
    owner's name margin is its ratio minus the rival's.
    """
    reading = _reading(fecha)
    fields = {
        name: field for name, field in reading.fields.items() if name not in ("num_doc_adq", "tipo_doc_adq")
    }
    fields["ruc_emisor"] = _field(OTHER_ISSUER_RUC)
    fields[UNCHECKED_BUYER_RUC] = _field(OWNER_HINT, confidence=0.9, flag="inferred", source="ocr")
    fields[BUYER_NAME] = _field(read_name, confidence=0.9, flag="inferred", source="ocr")
    neighbours = dict.fromkeys(neighbour_rucs(OWNER_HINT, 2), rival_name)
    return match_buyer(
        Reading(fields=fields, document_url=None), {OWNER_RUC: OWN_NAME}, OWNER_RUC, neighbours
    )


async def test_own_buyer_taken_by_its_name_margin_routes_without_asking(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D216: the #63 shape, owner.ruc read 2 digits off at margin 0.475, routes to the summary with no BR-R04.

    Under D215 this test stored a padrón-sourced buyer by hand; D216 builds it through the margin rule.
    """
    profile_id = f"{FULL_PROFILE}-{uuid4().hex}"
    cfg = _config(profile_id, FULL_PROFILE)
    reading = _own_buyer_reading(await _today(db_pool), "PERS0NA DE EJEMPL0", "PEREZ DE OLMOS SAC")
    assert reading.fields["num_doc_adq"].source == "padron"
    invoice_id = await _routing_invoice(db_pool, profile_id, reading)

    await _run(db_pool, cfg, invoice_id)

    async with db_pool.connection() as conn:
        row = await _invoice(conn, invoice_id)
        outbox = await _outbox(conn, profile_id)
    assert row[0] != "CONFIRMING"
    assert row[1] == "BR-R01"
    assert row[2] == OWNER_FLOW
    assert "BR-R04" not in [rule_id for _, rule_id, _ in outbox]


async def test_own_buyer_under_the_name_margin_asks_confirmation(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D216: owner.ruc read 2 digits off at margin 0.1 over a padrón neighbour asks BR-R04."""
    profile_id = f"{FULL_PROFILE}-{uuid4().hex}"
    cfg = _config(profile_id, FULL_PROFILE)
    reading = _own_buyer_reading(await _today(db_pool), "PERSONA DE EJEMPL0", "PERSONAL DE EJEMPLO SAC")
    invoice_id = await _routing_invoice(db_pool, profile_id, reading)

    await _run(db_pool, cfg, invoice_id)

    async with db_pool.connection() as conn:
        row = await _invoice(conn, invoice_id)
        outbox = await _outbox(conn, profile_id)
    assert row == ("CONFIRMING", "BR-R04", OWNER_FLOW)
    assert [rule_id for _, rule_id, _ in outbox] == ["BR-R04"]


async def test_uninferred_ocr_buyer_at_high_confidence_routes_silently(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D213: an OCR buyer with no inferred flag at confidence 0.95 still routes silently (BR-R01)."""
    profile_id = f"{FULL_PROFILE}-{uuid4().hex}"
    cfg = _config(profile_id, FULL_PROFILE)
    reading = _reading(await _today(db_pool), buyer=OWNER_RUC)
    fields = dict(reading.fields)
    fields["num_doc_adq"] = _field(OWNER_RUC, source="ocr", confidence=0.95)
    invoice_id = await _routing_invoice(db_pool, profile_id, Reading(fields=fields, document_url=None))

    await _run(db_pool, cfg, invoice_id)

    async with db_pool.connection() as conn:
        row = await _invoice(conn, invoice_id)
        outbox = await _outbox(conn, profile_id)
    assert row[0] != "CONFIRMING"
    assert row[1] == "BR-R01"
    assert row[2] == OWNER_FLOW
    assert all(rule_id != "BR-R04" for _, rule_id, _ in outbox)


async def test_buyer_ok_true_continues_to_summary(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-R04: a confirmed doubtful buyer goes on to the summary and fetch."""
    profile_id = f"{FULL_PROFILE}-{uuid4().hex}"
    cfg = _config(profile_id, FULL_PROFILE)
    invoice_id = await _routing_invoice(
        db_pool,
        profile_id,
        _ocr_buyer_reading(await _today(db_pool)),
        answers={"buyer_ok": True},
    )

    await _run(db_pool, cfg, invoice_id)
    await _run_validate(db_pool, cfg, invoice_id)

    async with db_pool.connection() as conn:
        row = await _invoice(conn, invoice_id)
        jobs = await _jobs(conn, invoice_id)
        texts = await _texts(conn, profile_id)
    assert row == ("FETCHING_DOCS", "BR-R02", WORK_FLOW)
    assert jobs == [VALIDATE_STEP, "fetch", FETCH_PROGRESS_STEP]
    assert len(texts) == 1
    assert "¿Correcto?" not in texts[0]


async def test_buyer_ok_false_asks_which_flow(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-R03: a doubtful buyer the sender refused is asked to pick the flow instead."""
    profile_id = f"{FULL_PROFILE}-{uuid4().hex}"
    cfg = _config(profile_id, FULL_PROFILE)
    invoice_id = await _routing_invoice(
        db_pool,
        profile_id,
        _ocr_buyer_reading(await _today(db_pool)),
        answers={"buyer_ok": False},
    )

    await _run(db_pool, cfg, invoice_id)

    async with db_pool.connection() as conn:
        row = await _invoice(conn, invoice_id)
        outbox = await _outbox(conn, profile_id)
    assert row == ("CONFIRMING", "BR-R03", None)
    text, rule_id, buttons = outbox[0]
    assert rule_id == "BR-R03"
    assert "¿En qué flujo lo registro?" in text
    assert len(buttons) == 3


async def test_flow_picked_after_buyer_refused_routes_on(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-R03, D92: a flow picked after [Cambiar] routes on; neither question is asked again."""
    profile_id = f"{FULL_PROFILE}-{uuid4().hex}"
    cfg = _config(profile_id, FULL_PROFILE)
    invoice_id = await _routing_invoice(
        db_pool,
        profile_id,
        _ocr_buyer_reading(await _today(db_pool)),
        answers={"buyer_ok": False, "flow": WORK_FLOW},
    )

    await _run(db_pool, cfg, invoice_id)

    async with db_pool.connection() as conn:
        row = await _invoice(conn, invoice_id)
        jobs = await _jobs(conn, invoice_id)
    assert row == ("VALIDATING", "BR-R03", WORK_FLOW)
    assert jobs == [VALIDATE_STEP]


async def test_two_brand_store_with_unknown_serie_asks_brand(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-R09: a two-brand store whose serie matches no prefix asks which local."""
    profile_id = f"{FULL_PROFILE}-{uuid4().hex}"
    cfg = _config(profile_id, FULL_PROFILE)
    directory = _directory(_store(OWNER_RUC, "Local Uno", "Local Dos"))
    invoice_id = await _routing_invoice(db_pool, profile_id, _reading(await _today(db_pool)))

    await _run(db_pool, cfg, invoice_id, directory)

    async with db_pool.connection() as conn:
        row = await _invoice(conn, invoice_id)
        outbox = await _outbox(conn, profile_id)
        jobs = await _jobs(conn, invoice_id)
        flow_data = await load_flow_data(conn, invoice_id)
    assert row == ("CONFIRMING", "BR-R09", WORK_FLOW)
    assert jobs == []
    assert len(outbox) == 1
    text, rule_id, buttons = outbox[0]
    assert rule_id == "BR-R09"
    assert "Comercio Sintético" in text
    assert buttons == [
        {"id": button_id(invoice_id, "brand", 0, 0), "title": "Local Uno"},
        {"id": button_id(invoice_id, "brand", 1, 0), "title": "Local Dos"},
        {"id": button_id(invoice_id, "cancel"), "title": "Cancelar"},
    ]
    assert flow_data["choices"] == ["Local Uno", "Local Dos"]
    assert flow_data["menu"] == 0


async def test_answered_comercio_skips_the_brand_question(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-R09: a stored answers.comercio that is a brand routes to the summary."""
    profile_id = f"{FULL_PROFILE}-{uuid4().hex}"
    cfg = _config(profile_id, FULL_PROFILE)
    directory = _directory(_store(OWNER_RUC, "Local Uno", "Local Dos"))
    invoice_id = await _routing_invoice(
        db_pool,
        profile_id,
        _reading(await _today(db_pool)),
        answers={"comercio": "Local Dos"},
    )

    await _run(db_pool, cfg, invoice_id, directory)
    await _run_validate(db_pool, cfg, invoice_id)

    async with db_pool.connection() as conn:
        row = await _invoice(conn, invoice_id)
        jobs = await _jobs(conn, invoice_id)
        texts = await _texts(conn, profile_id)
    assert row == ("FETCHING_DOCS", "BR-R02", WORK_FLOW)
    assert jobs == [VALIDATE_STEP, "fetch", FETCH_PROGRESS_STEP]
    assert len(texts) == 1
    assert "¿De qué local" not in texts[0]


async def test_one_brand_store_is_not_asked(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-R09: a store with a single brand resolves it and never asks."""
    profile_id = f"{FULL_PROFILE}-{uuid4().hex}"
    cfg = _config(profile_id, FULL_PROFILE)
    directory = _directory(_store(OWNER_RUC, "Local Único"))
    invoice_id = await _routing_invoice(db_pool, profile_id, _reading(await _today(db_pool)))

    await _run(db_pool, cfg, invoice_id, directory)
    await _run_validate(db_pool, cfg, invoice_id)

    async with db_pool.connection() as conn:
        row = await _invoice(conn, invoice_id)
        jobs = await _jobs(conn, invoice_id)
        texts = await _texts(conn, profile_id)
    assert row == ("FETCHING_DOCS", "BR-R02", WORK_FLOW)
    assert jobs == [VALIDATE_STEP, "fetch", FETCH_PROGRESS_STEP]
    assert len(texts) == 1
    assert "¿De qué local" not in texts[0]


async def test_stale_answered_flow_is_dropped_and_reasked(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-R03: a stored answers.flow that is no longer a candidate is dropped and re-asked."""
    profile_id = f"{FULL_PROFILE}-{uuid4().hex}"
    cfg = _config(profile_id, FULL_PROFILE)
    # A boleta's candidates are personal_google and personal_dni (D143), so the stored
    # work flow (facturas only) is stale.
    invoice_id = await _routing_invoice(
        db_pool,
        profile_id,
        _reading(await _today(db_pool), buyer=DNI_BUYER, buyer_type="1", tipo=BOLETA),
        answers={"flow": WORK_FLOW},
    )

    await _run(db_pool, cfg, invoice_id)

    async with db_pool.connection() as conn:
        row = await _invoice(conn, invoice_id)
        outbox = await _outbox(conn, profile_id)
    assert row == ("CONFIRMING", "BR-R03", None)
    _text, rule_id, buttons = outbox[0]
    assert rule_id == "BR-R03"
    assert buttons == [
        {"id": button_id(invoice_id, "pick", 0, 0), "title": "Mi empresa (Google)"},
        {"id": button_id(invoice_id, "pick", 1, 0), "title": "Boletas a mi DNI"},
        {"id": button_id(invoice_id, "cancel"), "title": "Cancelar"},
    ]


async def test_stale_comercio_is_dropped_and_reasked(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-R09: a stored answers.comercio that is not a brand is dropped and re-asked."""
    profile_id = f"{FULL_PROFILE}-{uuid4().hex}"
    cfg = _config(profile_id, FULL_PROFILE)
    directory = _directory(_store(OWNER_RUC, "Local Uno", "Local Dos"))
    invoice_id = await _routing_invoice(
        db_pool,
        profile_id,
        _reading(await _today(db_pool)),
        answers={"comercio": "Otro Local"},
    )

    await _run(db_pool, cfg, invoice_id, directory)

    async with db_pool.connection() as conn:
        row = await _invoice(conn, invoice_id)
        outbox = await _outbox(conn, profile_id)
    assert row == ("CONFIRMING", "BR-R09", WORK_FLOW)
    _text, rule_id, buttons = outbox[0]
    assert rule_id == "BR-R09"
    assert [button["title"] for button in buttons] == ["Local Uno", "Local Dos", "Cancelar"]


async def test_second_invoice_with_a_done_key_is_cancelled(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-E04: a second invoice whose key a non-terminal invoice holds is cancelled (D188)."""
    profile_id = f"{FULL_PROFILE}-{uuid4().hex}"
    cfg = _config(profile_id, FULL_PROFILE)
    reading = _reading(await _today(db_pool))
    first = await _routing_invoice(db_pool, profile_id, reading)
    await _run(db_pool, cfg, first)
    async with db_pool.connection() as conn, conn.transaction():
        await set_state(conn, first, "DONE")

    second = await _routing_invoice(db_pool, profile_id, reading)
    await _run(db_pool, cfg, second)

    async with db_pool.connection() as conn:
        row = await _invoice(conn, second)
        outbox = await _outbox(conn, profile_id)
        jobs = await _jobs(conn, second)
        second_key = await _stored_key(conn, second)
    assert row == ("CANCELLED", "BR-E04", None)
    assert jobs == []
    assert second_key is None
    assert len(outbox) == 1
    text, rule_id, buttons = outbox[0]
    assert rule_id == "BR-E04"
    assert f"(#{first})" in text
    assert f"RUC {OWNER_RUC}, S/ 49.90" in text
    assert buttons == [{"id": button_id(first, "status"), "title": f"Ver #{first}"}]


def _with_amounts(reading: Reading, **amounts: str) -> Reading:
    """Return ``reading`` with amount fields read from a PDF (D264)."""
    fields = dict(reading.fields)
    fields.update({name: _field(value, source="pdf") for name, value in amounts.items()})
    return Reading(fields=fields, document_url=None)


async def _done_receipt(
    pool: AsyncConnectionPool[AsyncConnection[Any]], profile_id: str, cfg: Config, reading: Reading
) -> int:
    """Route ``reading`` to flow A, mark it DONE and return its id."""
    receipt = await _routing_invoice(pool, profile_id, reading)
    await _run(pool, cfg, receipt)
    async with pool.connection() as conn, conn.transaction():
        await set_state(conn, receipt, "DONE")
    return receipt


async def _resend(
    pool: AsyncConnectionPool[AsyncConnection[Any]],
    cfg: Config,
    profile_id: str,
    reading: Reading,
    *,
    pdf: bool = True,
) -> int:
    """Send ``reading`` again, as a PDF unless ``pdf`` is false, and route it."""
    resent = await _routing_invoice(pool, profile_id, reading)
    if pdf:
        async with pool.connection() as conn, conn.transaction():
            await add_file(conn, resent, FileRecord("pdf", "resent.pdf", None, uuid4().hex, 10))
    await _run(pool, cfg, resent)
    return resent


async def test_resent_pdf_with_a_missing_amount_corrects_the_receipt(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D264, BR-E04: a resent PDF that reads a base the filed receipt lacks fills it in."""
    profile_id = f"{FULL_PROFILE}-{uuid4().hex}"
    cfg = _config(profile_id, FULL_PROFILE)
    reading = _reading(await _today(db_pool), buyer=OWNER_RUC)
    first = await _done_receipt(db_pool, profile_id, cfg, reading)

    second = await _resend(db_pool, cfg, profile_id, _with_amounts(reading, base="42.29"))

    async with db_pool.connection() as conn:
        row = await _invoice(conn, second)
        stored = await load_reading(conn, first)
        texts = await _texts(conn, profile_id, "BR-E04")
        jobs = await _jobs(conn, second)
        first_state = await _invoice(conn, first)
    assert row == ("CANCELLED", "BR-E04", None)
    assert first_state[0] == "DONE"
    assert stored is not None
    assert stored.value("base") == "42.29"
    assert stored.value("igv") == "7.61"
    assert texts == [f"Ya lo tenía (#{first}). Corregí la base: S/ 42.29."]
    assert jobs == [CORRECT_ROW_STEP]


async def test_resent_pdf_with_a_changed_amount_names_it_in_the_reply(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D264: an amount held differently is replaced and the reply names every change."""
    profile_id = f"{FULL_PROFILE}-{uuid4().hex}"
    cfg = _config(profile_id, FULL_PROFILE)
    reading = _with_amounts(_reading(await _today(db_pool), buyer=OWNER_RUC), icbper="1.00")
    first = await _done_receipt(db_pool, profile_id, cfg, reading)

    await _resend(db_pool, cfg, profile_id, _with_amounts(reading, icbper="0.00", base="42.29"))

    async with db_pool.connection() as conn:
        stored = await load_reading(conn, first)
        texts = await _texts(conn, profile_id, "BR-E04")
    assert stored is not None
    assert (stored.value("icbper"), stored.value("base")) == ("0.00", "42.29")
    assert texts == [f"Ya lo tenía (#{first}). Corregí la base: S/ 42.29 y el ICBPER: S/ 0.00."]


async def test_resent_pdf_that_differs_nowhere_is_a_plain_duplicate(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D264, BR-E04: the same amounts leave BR-E04 as before, nothing queued."""
    profile_id = f"{FULL_PROFILE}-{uuid4().hex}"
    cfg = _config(profile_id, FULL_PROFILE)
    reading = _with_amounts(_reading(await _today(db_pool), buyer=OWNER_RUC), base="42.29")
    first = await _done_receipt(db_pool, profile_id, cfg, reading)

    second = await _resend(db_pool, cfg, profile_id, reading)

    async with db_pool.connection() as conn:
        texts = await _texts(conn, profile_id, "BR-E04")
        jobs = await _jobs(conn, second)
    assert len(texts) == 1
    assert texts[0].startswith("Este comprobante ya lo registré")
    assert f"(#{first})" in texts[0]
    assert jobs == []


async def test_resent_pdf_with_another_total_changes_nothing(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D264, BR-E04: a differing total is another document; the receipt keeps its values."""
    profile_id = f"{FULL_PROFILE}-{uuid4().hex}"
    cfg = _config(profile_id, FULL_PROFILE)
    reading = _reading(await _today(db_pool), buyer=OWNER_RUC)
    first = await _done_receipt(db_pool, profile_id, cfg, reading)

    second = await _resend(db_pool, cfg, profile_id, _with_amounts(reading, base="1.00", total="99.00"))

    async with db_pool.connection() as conn:
        stored = await load_reading(conn, first)
        texts = await _texts(conn, profile_id, "BR-E04")
        jobs = await _jobs(conn, second)
    assert stored is not None
    assert stored.value("base") is None
    assert texts[0].startswith("Este comprobante ya lo registré")
    assert jobs == []


async def test_resent_pdf_with_another_key_field_is_not_a_correction(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D264, D222: the same file under another número is a plain duplicate, nothing overwritten."""
    profile_id = f"{FULL_PROFILE}-{uuid4().hex}"
    cfg = _config(profile_id, FULL_PROFILE)
    reading = _reading(await _today(db_pool), buyer=OWNER_RUC)
    first = await _done_receipt(db_pool, profile_id, cfg, reading)
    digest = hashlib.sha256(uuid4().bytes).hexdigest()
    async with db_pool.connection() as conn, conn.transaction():
        await add_file(conn, first, FileRecord("pdf", "first.pdf", None, digest, 10))
    other = _with_amounts(_reading(await _today(db_pool), buyer=OWNER_RUC), base="42.29")
    second = await _routing_invoice(db_pool, profile_id, other)
    async with db_pool.connection() as conn, conn.transaction():
        await add_file(conn, second, FileRecord("pdf", "second.pdf", None, digest, 10))
    await _run(db_pool, cfg, second)

    async with db_pool.connection() as conn:
        stored = await load_reading(conn, first)
        texts = await _texts(conn, profile_id, "BR-E04")
        jobs = await _jobs(conn, second)
    assert stored is not None
    assert stored.value("base") is None
    assert texts[0].startswith("Este comprobante ya lo registré")
    assert jobs == []


async def test_byte_identical_resend_corrects_the_receipt_found_by_its_file(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D264, D222: the same PDF bytes find the receipt by hash, and its new read corrects it."""
    profile_id = f"{FULL_PROFILE}-{uuid4().hex}"
    cfg = _config(profile_id, FULL_PROFILE)
    reading = _reading(await _today(db_pool), buyer=OWNER_RUC)
    first = await _done_receipt(db_pool, profile_id, cfg, reading)
    digest = hashlib.sha256(uuid4().bytes).hexdigest()
    async with db_pool.connection() as conn, conn.transaction():
        await add_file(conn, first, FileRecord("pdf", "first.pdf", None, digest, 10))
    second = await _routing_invoice(db_pool, profile_id, _with_amounts(reading, base="42.29"))
    async with db_pool.connection() as conn, conn.transaction():
        await add_file(conn, second, FileRecord("pdf", "second.pdf", None, digest, 10))
    await _run(db_pool, cfg, second)

    async with db_pool.connection() as conn:
        stored = await load_reading(conn, first)
        jobs = await _jobs(conn, second)
        data = await load_flow_data(conn, second)
    assert stored is not None
    assert stored.value("base") == "42.29"
    assert jobs == [CORRECT_ROW_STEP]
    assert data["correct_row"] == {"receipt": first, "changed": ["base"], "before": {"base": None}}


async def test_resend_keeps_the_replaced_amount_in_the_copys_flow_data(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D264: a replaced base is kept in correct_row.before, so a wrong fix can be undone by hand."""
    profile_id = f"{FULL_PROFILE}-{uuid4().hex}"
    cfg = _config(profile_id, FULL_PROFILE)
    reading = _reading(await _today(db_pool), buyer=OWNER_RUC)
    first = await _done_receipt(db_pool, profile_id, cfg, _with_amounts(reading, base="40.00"))

    second = await _resend(db_pool, cfg, profile_id, _with_amounts(reading, base="42.29"))

    async with db_pool.connection() as conn:
        data = await load_flow_data(conn, second)
    assert data["correct_row"] == {"receipt": first, "changed": ["base"], "before": {"base": "40.00"}}


async def test_resend_of_a_receipt_that_had_an_xml_is_not_a_correction(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D264: the row's amounts may come from an XML this reading never saw, so BR-E04 stands."""
    profile_id = f"{FULL_PROFILE}-{uuid4().hex}"
    cfg = _config(profile_id, FULL_PROFILE)
    reading = _reading(await _today(db_pool), buyer=OWNER_RUC)
    first = await _done_receipt(db_pool, profile_id, cfg, reading)
    async with db_pool.connection() as conn, conn.transaction():
        await add_file(conn, first, FileRecord("xml", "first.xml", None, uuid4().hex, 10))

    second = await _resend(db_pool, cfg, profile_id, _with_amounts(reading, base="42.29"))

    async with db_pool.connection() as conn:
        stored = await load_reading(conn, first)
        jobs = await _jobs(conn, second)
    assert stored is not None
    assert stored.value("base") is None
    assert jobs == []


async def test_resent_photo_does_not_correct_the_receipt(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D264: only a PDF corrects; a resend with no PDF is a plain BR-E04."""
    profile_id = f"{FULL_PROFILE}-{uuid4().hex}"
    cfg = _config(profile_id, FULL_PROFILE)
    reading = _reading(await _today(db_pool), buyer=OWNER_RUC)
    first = await _done_receipt(db_pool, profile_id, cfg, reading)

    second = await _resend(db_pool, cfg, profile_id, _with_amounts(reading, base="42.29"), pdf=False)

    async with db_pool.connection() as conn:
        stored = await load_reading(conn, first)
        jobs = await _jobs(conn, second)
    assert stored is not None
    assert stored.value("base") is None
    assert jobs == []


async def test_resend_of_a_receipt_still_in_progress_is_not_a_correction(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D264: a receipt that is not DONE keeps its reading; the copy is a plain duplicate."""
    profile_id = f"{FULL_PROFILE}-{uuid4().hex}"
    cfg = _config(profile_id, FULL_PROFILE)
    reading = _reading(await _today(db_pool), buyer=OWNER_RUC)
    first = await _routing_invoice(db_pool, profile_id, reading)
    await _run(db_pool, cfg, first)

    second = await _resend(db_pool, cfg, profile_id, _with_amounts(reading, base="42.29"))

    async with db_pool.connection() as conn:
        stored = await load_reading(conn, first)
        jobs = await _jobs(conn, second)
    assert stored is not None
    assert stored.value("base") is None
    assert jobs == []


async def test_resend_of_a_flow_b_receipt_is_not_a_correction(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D264: a flow with no Sheets sink (OneDrive) has no row to rewrite, so BR-E04 stands."""
    profile_id = f"{FULL_PROFILE}-{uuid4().hex}"
    cfg = _config(profile_id, FULL_PROFILE)
    reading = _reading(await _today(db_pool))
    first = await _done_receipt(db_pool, profile_id, cfg, reading)

    second = await _resend(db_pool, cfg, profile_id, _with_amounts(reading, base="42.29"))

    async with db_pool.connection() as conn:
        stored = await load_reading(conn, first)
        jobs = await _jobs(conn, second)
    assert stored is not None
    assert stored.value("base") is None
    assert jobs == []


async def test_duplicate_names_the_issuer_when_the_padron_gave_it(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D188, BR-E04: BR-E04 names the original's issuer and total and offers [Ver #{id}]."""
    profile_id = f"{FULL_PROFILE}-{uuid4().hex}"
    cfg = _config(profile_id, FULL_PROFILE)
    reading = _reading_with_name(await _today(db_pool), total="30.90")
    first = await _routing_invoice(db_pool, profile_id, reading)
    await _run(db_pool, cfg, first)
    async with db_pool.connection() as conn, conn.transaction():
        await set_state(conn, first, "DONE")

    second = await _routing_invoice(db_pool, profile_id, reading)
    await _run(db_pool, cfg, second)

    async with db_pool.connection() as conn:
        texts = await _texts(conn, profile_id, "BR-E04")
        outbox = await _outbox(conn, profile_id)
    assert len(texts) == 1
    assert "ACME S.A.C. (RUC 20000000001)" in texts[0]
    assert "S/ 30.90" in texts[0]
    assert f"(#{first})" in texts[0]
    _text, rule_id, buttons = outbox[-1]
    assert rule_id == "BR-E04"
    assert buttons == [{"id": button_id(first, "status"), "title": f"Ver #{first}"}]


async def test_same_reading_from_two_profiles_is_not_a_duplicate(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D93, BR-E04, R-10.1: the natural key is per profile, so two profiles may hold it."""
    first_profile = f"{FULL_PROFILE}-{uuid4().hex}"
    second_profile = f"{FULL_PROFILE}-{uuid4().hex}"
    first_cfg = _config(first_profile, FULL_PROFILE)
    second_cfg = _config(second_profile, FULL_PROFILE)
    reading = _reading(await _today(db_pool))
    first = await _routing_invoice(db_pool, first_profile, reading)
    await _run(db_pool, first_cfg, first)
    async with db_pool.connection() as conn, conn.transaction():
        await set_state(conn, first, "DONE")

    second = await _routing_invoice(db_pool, second_profile, reading)
    await _run(db_pool, second_cfg, second)

    async with db_pool.connection() as conn:
        row = await _invoice(conn, second)
        first_duplicates = await _texts(conn, first_profile, "BR-E04")
        second_duplicates = await _texts(conn, second_profile, "BR-E04")
        first_key = await _stored_key(conn, first)
        second_key = await _stored_key(conn, second)
    assert row == ("VALIDATING", "BR-R02", WORK_FLOW)
    assert first_duplicates == []
    assert second_duplicates == []
    assert first_key is not None
    assert first_key.startswith(f"{first_profile}|")
    assert second_key is not None
    assert second_key.startswith(f"{second_profile}|")


async def test_failed_holder_gives_the_key_up(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D93: a FAILED holder releases the key, so the next invoice routes and holds it."""
    profile_id = f"{FULL_PROFILE}-{uuid4().hex}"
    cfg = _config(profile_id, FULL_PROFILE)
    reading = _reading(await _today(db_pool))
    first = await _routing_invoice(db_pool, profile_id, reading)
    await _run(db_pool, cfg, first)
    async with db_pool.connection() as conn, conn.transaction():
        await set_state(conn, first, "FAILED", rule_id="BR-E07")

    second = await _routing_invoice(db_pool, profile_id, reading)
    await _run(db_pool, cfg, second)

    key = f"{profile_id}|{OWNER_RUC}|{FACTURA}|F001|{reading.value('numero')}"
    async with db_pool.connection() as conn:
        row = await _invoice(conn, second)
        first_key = await _stored_key(conn, first)
        second_key = await _stored_key(conn, second)
    assert row == ("VALIDATING", "BR-R02", WORK_FLOW)
    assert first_key is None
    assert second_key == key


async def test_rerouted_invoice_is_not_its_own_duplicate(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D93: an invoice re-routed after an answer keeps its key and is not its own duplicate."""
    profile_id = f"{FULL_PROFILE}-{uuid4().hex}"
    cfg = _config(profile_id, FULL_PROFILE)
    reading = _reading(await _today(db_pool), buyer=DNI_BUYER, buyer_type="1")
    invoice_id = await _routing_invoice(db_pool, profile_id, reading)
    await _run(db_pool, cfg, invoice_id)
    invoice_id = await _routing_invoice(
        db_pool, profile_id, reading, invoice_id=invoice_id, answers={"flow": WORK_FLOW}
    )

    await _run(db_pool, cfg, invoice_id)

    async with db_pool.connection() as conn:
        row = await _invoice(conn, invoice_id)
        duplicates = await _texts(conn, profile_id, "BR-E04")
        stored = await _stored_key(conn, invoice_id)
    assert row == ("VALIDATING", "BR-R03", WORK_FLOW)
    assert duplicates == []
    assert stored == f"{profile_id}|{OWNER_RUC}|{FACTURA}|F001|{reading.value('numero')}"


async def test_edited_numero_changes_the_stored_key(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D93: an edited numero makes the invoice's re-route store the new natural key."""
    profile_id = f"{FULL_PROFILE}-{uuid4().hex}"
    cfg = _config(profile_id, FULL_PROFILE)
    invoice_id = await _routing_invoice(db_pool, profile_id, _reading(await _today(db_pool)))
    await _run(db_pool, cfg, invoice_id)
    edited = _reading(await _today(db_pool))
    await _routing_invoice(db_pool, profile_id, edited, invoice_id=invoice_id)

    await _run(db_pool, cfg, invoice_id)

    async with db_pool.connection() as conn:
        row = await _invoice(conn, invoice_id)
        stored = await _stored_key(conn, invoice_id)
    assert row == ("VALIDATING", "BR-R02", WORK_FLOW)
    assert stored == f"{profile_id}|{OWNER_RUC}|{FACTURA}|F001|{edited.value('numero')}"


async def test_edit_during_routing_wins(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D95: a route job superseded by an edit's own job writes nothing; the edit's job routes."""
    profile_id = f"{FULL_PROFILE}-{uuid4().hex}"
    cfg = _config(profile_id, FULL_PROFILE)
    invoice_id = await _routing_invoice(db_pool, profile_id, _reading(await _today(db_pool)))
    async with db_pool.connection() as conn, conn.transaction():
        first_id = await enqueue(conn, invoice_id, ROUTE_STEP)

    edited = _reading(await _today(db_pool))
    async with db_pool.connection() as conn, conn.transaction():
        await save_reading(conn, invoice_id, edited)
        second_id = await enqueue(conn, invoice_id, ROUTE_STEP)

    await _run(db_pool, cfg, invoice_id, job=_job(first_id, invoice_id))
    async with db_pool.connection() as conn:
        assert await _invoice(conn, invoice_id) == ("ROUTING", None, None)
        assert await _outbox(conn, profile_id) == []
        assert await _stored_key(conn, invoice_id) is None

    await _run(db_pool, cfg, invoice_id, job=_job(second_id, invoice_id))

    async with db_pool.connection() as conn:
        row = await _invoice(conn, invoice_id)
        stored = await _stored_key(conn, invoice_id)
    assert row == ("VALIDATING", "BR-R02", WORK_FLOW)
    assert stored == f"{profile_id}|{OWNER_RUC}|{FACTURA}|F001|{edited.value('numero')}"


async def test_route_waits_for_an_uncommitted_edit_and_yields_to_it(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D95: a route job blocks on the invoice row while an edit is open, then sees the edit's job."""
    profile_id = f"{FULL_PROFILE}-{uuid4().hex}"
    cfg = _config(profile_id, FULL_PROFILE)
    invoice_id = await _routing_invoice(db_pool, profile_id, _reading(await _today(db_pool)))
    async with db_pool.connection() as conn, conn.transaction():
        first_id = await enqueue(conn, invoice_id, ROUTE_STEP)

    async with db_pool.connection() as edit_conn:
        async with edit_conn.transaction():
            await save_reading(edit_conn, invoice_id, _reading(await _today(db_pool)))
            await enqueue(edit_conn, invoice_id, ROUTE_STEP)
            route = asyncio.create_task(_run(db_pool, cfg, invoice_id, job=_job(first_id, invoice_id)))
            await asyncio.sleep(0.3)
            assert not route.done()
        await route

    async with db_pool.connection() as conn:
        assert await _invoice(conn, invoice_id) == ("ROUTING", None, None)
        assert await _outbox(conn, profile_id) == []
        assert await _stored_key(conn, invoice_id) is None


async def test_confirm_mode_always_asks_once_then_confirm_routes(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-3.4, D126: confirm_mode always asks once; [Confirmar] sends the invoice to VALIDATING."""
    profile_id = f"{FULL_PROFILE}-{uuid4().hex}"
    cfg = _config_with_confirm(profile_id, FULL_PROFILE, "always")
    invoice_id = await _routing_invoice(db_pool, profile_id, _reading(await _today(db_pool)))

    await _run(db_pool, cfg, invoice_id)

    async with db_pool.connection() as conn:
        assert await _invoice(conn, invoice_id) == ("CONFIRMING", "BR-S10", None)
        assert await _jobs(conn, invoice_id) == []
        outbox = await _outbox(conn, profile_id)
    assert len(outbox) == 1
    text, rule_id, buttons = outbox[0]
    assert rule_id == "BR-S10"
    assert text.endswith("¿Está todo bien?")
    assert buttons == [
        {"id": button_id(invoice_id, "confirm"), "title": "Confirmar"},
        {"id": button_id(invoice_id, "edit"), "title": "Editar"},
        {"id": button_id(invoice_id, "cancel"), "title": "Cancelar"},
    ]

    async with db_pool.connection() as conn:
        await handle_inbound(
            conn,
            _press(invoice_id, "confirm", profile_id),
            max_queued_per_sender=5,
            media_max_bytes=MEDIA_MAX_BYTES,
            timezone=TIMEZONE,
        )

    await _run(db_pool, cfg, invoice_id, job=_job(await _latest_job_id(db_pool, invoice_id), invoice_id))

    async with db_pool.connection() as conn:
        assert await _invoice(conn, invoice_id) == ("VALIDATING", "BR-R02", WORK_FLOW)
        assert await _jobs(conn, invoice_id) == [ROUTE_STEP, VALIDATE_STEP]
        assert len(await _texts(conn, profile_id, "BR-S10")) == 1


async def test_auto_with_a_good_date_routes_without_the_confirm_question(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-3.4, D126: confirm_mode auto with a good date goes straight to VALIDATING."""
    profile_id = f"{FULL_PROFILE}-{uuid4().hex}"
    cfg = _config_with_confirm(profile_id, FULL_PROFILE, "auto")
    invoice_id = await _routing_invoice(db_pool, profile_id, _reading(await _today(db_pool)))

    await _run(db_pool, cfg, invoice_id)

    async with db_pool.connection() as conn:
        assert await _invoice(conn, invoice_id) == ("VALIDATING", "BR-R02", WORK_FLOW)
        assert await _jobs(conn, invoice_id) == [VALIDATE_STEP]
        assert await _outbox(conn, profile_id) == []


async def test_date_one_year_and_a_day_old_asks_with_br_e03(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-E03, D126: a date one year and a day old asks in CONFIRMING with BR-E03's text first."""
    profile_id = f"{FULL_PROFILE}-{uuid4().hex}"
    cfg = _config(profile_id, FULL_PROFILE)
    old = await _today(db_pool) - timedelta(days=366)
    invoice_id = await _routing_invoice(db_pool, profile_id, _reading(old))

    await _run(db_pool, cfg, invoice_id)

    async with db_pool.connection() as conn:
        assert await _invoice(conn, invoice_id) == ("CONFIRMING", "BR-E03", None)
        outbox = await _outbox(conn, profile_id)
    assert len(outbox) == 1
    text, rule_id, buttons = outbox[0]
    assert rule_id == "BR-E03"
    assert text.splitlines()[0] == (
        f"La fecha {old:%d/%m/%Y} parece incorrecta. ¿La corrijo? fecha=dd/mm/aaaa"
    )
    assert text.endswith("¿Está todo bien?")
    assert buttons[0] == {"id": button_id(invoice_id, "confirm"), "title": "Confirmar"}
    assert [button["title"] for button in buttons] == ["Confirmar", "Editar", "Cancelar"]
    assert SUMMARY_MOVING not in text  # D188: the bot waits here


async def test_edit_of_the_bad_date_routes_on(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-E03, D126: editing the date re-enters ROUTING and, with a good date, routes on."""
    profile_id = f"{FULL_PROFILE}-{uuid4().hex}"
    cfg = _config(profile_id, FULL_PROFILE)
    today = await _today(db_pool)
    invoice_id = await _routing_invoice(db_pool, profile_id, _reading(today - timedelta(days=366)))
    await _run(db_pool, cfg, invoice_id)

    async with db_pool.connection() as conn:
        await handle_inbound(
            conn,
            _press(invoice_id, "edit", profile_id),
            max_queued_per_sender=5,
            media_max_bytes=MEDIA_MAX_BYTES,
            timezone=TIMEZONE,
        )
    async with db_pool.connection() as conn:
        await handle_inbound(
            conn,
            _text_message(profile_id, f"fecha={today:%d/%m/%Y}"),
            max_queued_per_sender=5,
            media_max_bytes=MEDIA_MAX_BYTES,
            timezone=TIMEZONE,
        )
    async with db_pool.connection() as conn:
        assert await _invoice(conn, invoice_id) == ("ROUTING", None, None)

    await _run(db_pool, cfg, invoice_id, job=_job(await _latest_job_id(db_pool, invoice_id), invoice_id))

    async with db_pool.connection() as conn:
        assert await _invoice(conn, invoice_id) == ("VALIDATING", "BR-R02", WORK_FLOW)
        assert len(await _texts(conn, profile_id, "BR-E03")) == 1


async def test_one_llm_field_asks_even_with_auto(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-2.11, D126: a reading with one llm-sourced field asks for confirmation even with auto."""
    profile_id = f"{FULL_PROFILE}-{uuid4().hex}"
    cfg = _config(profile_id, FULL_PROFILE)
    base = _reading(await _today(db_pool))
    reading = Reading(
        fields={**base.fields, "total": _field(base.value("total") or "", source="llm")},
        document_url=None,
    )
    invoice_id = await _routing_invoice(db_pool, profile_id, reading)

    await _run(db_pool, cfg, invoice_id)

    async with db_pool.connection() as conn:
        assert await _invoice(conn, invoice_id) == ("CONFIRMING", "BR-S10", None)
        outbox = await _outbox(conn, profile_id)
    assert len(outbox) == 1
    text, rule_id, buttons = outbox[0]
    assert rule_id == "BR-S10"
    assert text.endswith("¿Está todo bien?")
    assert [button["title"] for button in buttons] == ["Confirmar", "Editar", "Cancelar"]
    assert SUMMARY_MOVING not in text  # D188: the bot waits here


async def test_inferred_unrouted_buyer_asks_but_counts_no_gap(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D213, D246: an inferred buyer no rule names asks BR-R04 and is no UNROUTED_BUYER sighting."""
    profile_id = f"{FULL_PROFILE}-{uuid4().hex}"
    cfg = _config(profile_id, FULL_PROFILE)
    buyer = "20000000079"
    reading = _reading(await _today(db_pool), buyer=buyer)
    fields = dict(reading.fields)
    fields["num_doc_adq"] = _field(buyer, source="ocr", confidence=0.95, flag="inferred")
    invoice_id = await _routing_invoice(db_pool, profile_id, Reading(fields=fields, document_url=None))

    await _run(db_pool, cfg, invoice_id)

    async with db_pool.connection() as conn:
        row = await _invoice(conn, invoice_id)
        gap = await _gap(conn, buyer)
    assert row[:2] == ("CONFIRMING", "BR-R04")
    assert gap is None


async def _attach(
    pool: AsyncConnectionPool[AsyncConnection[Any]],
    invoice_id: int,
    kind: Literal["photo", "xml"],
    sha256: str,
) -> None:
    """Attach a file of ``kind`` with the given hash to the invoice."""
    async with pool.connection() as conn, conn.transaction():
        await add_file(conn, invoice_id, FileRecord(kind, None, None, sha256, 10))


async def _same_file_second(
    pool: AsyncConnectionPool[AsyncConnection[Any]],
    first_kind: Literal["photo", "xml"] = "photo",
    first_state: str = "VALIDATING",
    second_profile_differs: bool = False,
) -> tuple[int, int, str]:
    """Route invoice A, then B with A's hash and another numero; return both ids and B's profile."""
    profile_id = f"{FULL_PROFILE}-{uuid4().hex}"
    cfg = _config(profile_id, FULL_PROFILE)
    today = await _today(pool)
    sha = uuid4().hex
    first = await _routing_invoice(pool, profile_id, _reading(today))
    await _attach(pool, first, first_kind, sha)
    await _run(pool, cfg, first)
    async with pool.connection() as conn, conn.transaction():
        await set_state(conn, first, first_state, rule_id="BR-E07" if first_state == "CANCELLED" else None)
    second_profile = f"{FULL_PROFILE}-{uuid4().hex}" if second_profile_differs else profile_id
    second = await _routing_invoice(pool, second_profile, _reading(today))
    await _attach(pool, second, "photo", sha)
    await _run(pool, _config(second_profile, FULL_PROFILE), second)
    return first, second, second_profile


async def test_same_photo_under_another_numero_is_a_duplicate(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D222, BR-E04: the same photo bytes under a different numero cancel the later invoice."""
    first, second, profile_id = await _same_file_second(db_pool)

    async with db_pool.connection() as conn:
        row = await _invoice(conn, second)
        texts = await _texts(conn, profile_id, "BR-E04")
    assert row == ("CANCELLED", "BR-E04", None)
    assert len(texts) == 1
    assert f"(#{first})" in texts[0]


async def test_a_younger_resend_in_flight_does_not_cancel_the_older_invoice(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D222, BR-E04: A routes while B, a younger invoice with A's photo, still waits in ROUTING."""
    profile_id = f"{FULL_PROFILE}-{uuid4().hex}"
    cfg = _config(profile_id, FULL_PROFILE)
    today = await _today(db_pool)
    sha = uuid4().hex
    first = await _routing_invoice(db_pool, profile_id, _reading(today))
    await _attach(db_pool, first, "photo", sha)
    second = await _routing_invoice(db_pool, profile_id, _reading(today))
    await _attach(db_pool, second, "photo", sha)
    await _run(db_pool, cfg, first)

    async with db_pool.connection() as conn:
        row = await _invoice(conn, first)
    assert row[0] != "CANCELLED"


async def test_same_photo_of_a_cancelled_invoice_is_not_a_duplicate(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D222, BR-E04: a CANCELLED holder of the same photo does not make a duplicate."""
    _first, second, _profile = await _same_file_second(db_pool, first_state="CANCELLED")

    async with db_pool.connection() as conn:
        row = await _invoice(conn, second)
    assert row[0] != "CANCELLED"


async def test_same_photo_in_another_profile_is_not_a_duplicate(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D222, BR-E04: the file check is scoped to the profile, as the natural key is."""
    _first, second, _profile = await _same_file_second(db_pool, second_profile_differs=True)

    async with db_pool.connection() as conn:
        row = await _invoice(conn, second)
    assert row[0] != "CANCELLED"


async def test_same_hash_as_an_xml_file_is_not_a_duplicate(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D222, BR-E04: only photo and PDF files count, so an XML with the same hash does not."""
    _first, second, _profile = await _same_file_second(db_pool, first_kind="xml")

    async with db_pool.connection() as conn:
        row = await _invoice(conn, second)
    assert row[0] != "CANCELLED"


async def test_edit_after_confirm_asks_about_the_new_bad_date(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-E03, D126: an edit drops the earlier [Confirmar], so a new bad date is asked about."""
    profile_id = f"{FULL_PROFILE}-{uuid4().hex}"
    cfg = _config(profile_id, FULL_PROFILE)
    reading = _reading(await _today(db_pool))
    invoice_id = await _routing_invoice(db_pool, profile_id, reading, answers={"confirmed": True})
    await _run(db_pool, cfg, invoice_id)
    async with db_pool.connection() as conn, conn.transaction():
        await set_state(conn, invoice_id, "FETCHING_DOCS")

    async with db_pool.connection() as conn:
        await handle_inbound(
            conn,
            _text_message(profile_id, "fecha=01/01/2030"),
            max_queued_per_sender=5,
            media_max_bytes=MEDIA_MAX_BYTES,
            timezone=TIMEZONE,
        )
    await _run(db_pool, cfg, invoice_id, job=_job(await _latest_job_id(db_pool, invoice_id), invoice_id))

    async with db_pool.connection() as conn:
        assert (await _invoice(conn, invoice_id))[:2] == ("CONFIRMING", "BR-E03")


async def test_typed_owner_dni_routes_to_the_dni_flow(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-R10: a typed owner DNI gets document type 1, so it matches the personal_dni rule."""
    profile_id = f"{FULL_PROFILE}-{uuid4().hex}"
    cfg = _config(profile_id, FULL_PROFILE)
    invoice_id = await _routing_invoice(db_pool, profile_id, _reading(await _today(db_pool), tipo=BOLETA))
    await _run(db_pool, cfg, invoice_id)
    async with db_pool.connection() as conn, conn.transaction():
        await set_state(conn, invoice_id, "FETCHING_DOCS")

    async with db_pool.connection() as conn:
        await handle_inbound(
            conn,
            _text_message(profile_id, f"cliente={DNI_BUYER}"),
            max_queued_per_sender=5,
            media_max_bytes=MEDIA_MAX_BYTES,
            timezone=TIMEZONE,
        )
    dni_rule = CompiledRule(
        id="BR-R10",
        flow="personal_dni",
        when={"num_doc_adq": frozenset({DNI_BUYER}), "tipo_doc_adq": frozenset({"1"})},
    )
    directory = StoreDirectory(stores={}, portals={})
    handler = make_route_handler(db_pool, cfg, directory, (*RULES, dni_rule))
    await handler(_job(await _latest_job_id(db_pool, invoice_id), invoice_id))

    async with db_pool.connection() as conn:
        assert await _invoice(conn, invoice_id) == ("VALIDATING", "BR-R10", "personal_dni")


async def test_the_same_total_typed_with_fewer_decimals_confirms_it(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-E09: 45.5 typed on a stored 45.50 is the stored value, so nothing re-routes."""
    profile_id = f"{FULL_PROFILE}-{uuid4().hex}"
    cfg = _config(profile_id, FULL_PROFILE)
    reading = _reading(await _today(db_pool), total="45.50")
    invoice_id = await _routing_invoice(db_pool, profile_id, reading)
    await _run(db_pool, cfg, invoice_id)
    async with db_pool.connection() as conn, conn.transaction():
        await set_state(conn, invoice_id, "FETCHING_DOCS")

    async with db_pool.connection() as conn:
        await handle_inbound(
            conn,
            _text_message(profile_id, "total=45.5"),
            max_queued_per_sender=5,
            media_max_bytes=MEDIA_MAX_BYTES,
            timezone=TIMEZONE,
        )

    async with db_pool.connection() as conn:
        assert (await _invoice(conn, invoice_id))[0] == "FETCHING_DOCS"
        assert len(await _texts(conn, profile_id, "BR-E09_ok")) == 1
        stored = await load_reading(conn, invoice_id)
        assert stored is not None
        assert stored.value("total") == "45.50"


# D246: ask before refusing on a value that was not read as printed.


async def _asked(
    pool: AsyncConnectionPool[AsyncConnection[Any]], reading: Reading, unmatched: str = "ask"
) -> tuple[Config, str, int]:
    """Route one invoice of a fresh profile under ``unmatched`` and return its config, profile and id."""
    profile_id = f"{FULL_PROFILE}-{uuid4().hex}"
    cfg = _config(profile_id, FULL_PROFILE)
    cfg = cfg.model_copy(update={"routing": cfg.routing.model_copy(update={"unmatched": unmatched})})
    invoice_id = await _routing_invoice(pool, profile_id, reading)
    await _run(pool, cfg, invoice_id)
    return cfg, profile_id, invoice_id


async def _answer(
    pool: AsyncConnectionPool[AsyncConnection[Any]],
    cfg: Config,
    profile_id: str,
    invoice_id: int,
    action: str,
    *,
    other: bool = False,
) -> None:
    """Press ``action`` on the current question and route again, or press it with ``other``'s menu."""
    async with pool.connection() as conn:
        menu = (await load_flow_data(conn, invoice_id))["menu"] + int(other)
        press = _press(invoice_id, action, profile_id)
        await handle_inbound(
            conn,
            press.model_copy(update={"button_id": button_id(invoice_id, action, 0, menu)}),
            max_queued_per_sender=5,
            media_max_bytes=MEDIA_MAX_BYTES,
            timezone=TIMEZONE,
        )
    if other:  # a stale press queues no route job
        return
    job_id = await _latest_job_id(pool, invoice_id)
    await _run(pool, cfg, invoice_id, job=_job(job_id, invoice_id))


async def _sent(
    pool: AsyncConnectionPool[AsyncConnection[Any]], profile_id: str, invoice_id: int
) -> tuple[tuple[str, str | None], list[tuple[str, str | None, Any]]]:
    """Return the invoice's state and rule, and everything sent to the sender."""
    async with pool.connection() as conn:
        state, rule_id, _ = await _invoice(conn, invoice_id)
        return (state, rule_id), await _outbox(conn, profile_id)


def _titles(buttons: list[dict[str, str]]) -> list[str]:
    return [button["title"] for button in buttons]


@pytest.mark.parametrize(
    ("buyer", "tipo", "unmatched", "refusal"),
    [
        (WORK_RUC, BOLETA, "ask", "BR-R08"),
        (UNKNOWN_BUYER_RUC, FACTURA, "reject", "BR-R07"),
    ],
    ids=["refused_tipo", "reject"],
)
async def test_a_doubtful_buyer_is_asked_before_a_refusal(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], buyer: str, tipo: str, unmatched: str, refusal: str
) -> None:
    """BR-R04, D246: a doubtful buyer gets a question naming no flow, and [Sí] then applies the refusal."""
    reading = _ocr_buyer_reading(await _today(db_pool), buyer=buyer)
    reading = Reading(fields={**reading.fields, "tipo": _field(tipo)}, document_url=None)
    cfg, profile_id, invoice_id = await _asked(db_pool, reading, unmatched)

    row, sent = await _sent(db_pool, profile_id, invoice_id)
    assert row == ("CONFIRMING", "BR-R04")
    assert "Lo registro" not in sent[-1][0]
    assert _titles(sent[-1][2]) == ["Sí", "Cambiar", "Cancelar"]

    await _answer(db_pool, cfg, profile_id, invoice_id, "yes")

    row, _ = await _sent(db_pool, profile_id, invoice_id)
    assert row == ("CANCELLED", refusal)


async def test_change_on_the_buyer_only_question_asks_for_the_document_once(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-R04, BR-E09: [Cambiar] asks for the buyer's document and never BR-R04 again."""
    reading = _ocr_buyer_reading(await _today(db_pool), buyer=UNKNOWN_BUYER_RUC)
    cfg, profile_id, invoice_id = await _asked(db_pool, reading)

    await _answer(db_pool, cfg, profile_id, invoice_id, "change")

    row, sent = await _sent(db_pool, profile_id, invoice_id)
    assert row == ("CONFIRMING", "BR-R04")
    assert [rule_id for _, rule_id, _ in sent] == ["BR-R04", "BR-E09"]
    async with db_pool.connection() as conn:
        assert await editing_field(conn, invoice_id) == "num_doc_adq"


@pytest.mark.parametrize(
    ("buyer", "buyer_type", "tipo", "refusal"),
    [(WORK_RUC, "6", BOLETA, "BR-R08"), (DNI_BUYER, "1", "07", "BR-R07")],
    ids=["wrong_tipo_for_flow", "no_flow_takes_tipo"],
)
@pytest.mark.parametrize("flag", ["inferred", "conflict"])
async def test_an_inferred_tipo_is_asked_before_it_refuses(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
    buyer: str,
    buyer_type: str,
    tipo: str,
    refusal: str,
    flag: str,
) -> None:
    """BR-R12: a doubtful tipo is asked; [Sí] stores it as the sender's and the refusal applies."""
    reading = _reading(await _today(db_pool), buyer=buyer, buyer_type=buyer_type, tipo=tipo, tipo_flag=flag)
    cfg, profile_id, invoice_id = await _asked(db_pool, reading)

    row, sent = await _sent(db_pool, profile_id, invoice_id)
    assert row == ("CONFIRMING", "BR-R12")
    assert sent[-1][0].startswith("¿Es ")
    assert _titles(sent[-1][2]) == ["Sí", "Cambiar", "Cancelar"]

    await _answer(db_pool, cfg, profile_id, invoice_id, "yes")

    row, _ = await _sent(db_pool, profile_id, invoice_id)
    async with db_pool.connection() as conn:
        stored = await load_reading(conn, invoice_id)
    assert row == ("CANCELLED", refusal)
    assert stored is not None
    assert stored.fields["tipo"].source == "user"


async def test_change_on_an_inferred_tipo_asks_for_the_tipo(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-R12, BR-E09: [Cambiar] asks for the tipo."""
    reading = _reading(await _today(db_pool), tipo=BOLETA, tipo_flag="inferred")
    cfg, profile_id, invoice_id = await _asked(db_pool, reading)

    await _answer(db_pool, cfg, profile_id, invoice_id, "change")

    row, sent = await _sent(db_pool, profile_id, invoice_id)
    assert row == ("CONFIRMING", "BR-R12")
    assert [rule_id for _, rule_id, _ in sent] == ["BR-R12", "BR-E09"]
    async with db_pool.connection() as conn:
        assert await editing_field(conn, invoice_id) == "tipo"


@pytest.mark.parametrize("field", ["num_doc_adq", "tipo"])
async def test_answering_a_doubt_with_the_value_read_routes_again(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], field: str
) -> None:
    """BR-E09, D246: after [Cambiar], giving the value already read is an answer, not a dead end."""
    today = await _today(db_pool)
    reading = (
        _ocr_buyer_reading(today, buyer=UNKNOWN_BUYER_RUC)
        if field == "num_doc_adq"
        else _reading(today, tipo=BOLETA, tipo_flag="inferred")
    )
    cfg, profile_id, invoice_id = await _asked(db_pool, reading)
    await _answer(db_pool, cfg, profile_id, invoice_id, "change")

    async with db_pool.connection() as conn, conn.transaction():
        await apply_fields(
            conn,
            _press(invoice_id, "cancel", profile_id),
            invoice_id,
            parse_field(field, reading.fields[field].value),
        )

    async with db_pool.connection() as conn:
        assert await _invoice(conn, invoice_id) == ("ROUTING", None, None)
        assert await _jobs(conn, invoice_id) == ["route", "route"]


async def test_a_press_from_another_menu_of_the_tipo_question_is_stale(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-R12, BR-S02: [Sí] carrying another menu number changes nothing."""
    reading = _reading(await _today(db_pool), tipo=BOLETA, tipo_flag="inferred")
    cfg, profile_id, invoice_id = await _asked(db_pool, reading)

    await _answer(db_pool, cfg, profile_id, invoice_id, "yes", other=True)

    row, sent = await _sent(db_pool, profile_id, invoice_id)
    assert row == ("CONFIRMING", "BR-R12")
    assert sent[-1][1] == "BR-S02"


@pytest.mark.parametrize("dropped", [("tipo_doc_adq", "num_doc_adq"), ("num_doc_adq",)])
async def test_a_boleta_with_no_buyer_is_always_asked(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], dropped: tuple[str, ...]
) -> None:
    """BR-R03, D246: a boleta with no buyer is asked, even from an issuer filed before."""
    profile_id = f"{FULL_PROFILE}-{uuid4().hex}"
    cfg = _config(profile_id, FULL_PROFILE)
    today = await _today(db_pool)
    for _ in range(2):
        earlier = await _routing_invoice(db_pool, profile_id, _reading(today, buyer=OWNER_RUC))
        await _run(db_pool, cfg, earlier)
        async with db_pool.connection() as conn, conn.transaction():
            await set_state(conn, earlier, "DONE")
    fields = dict(_reading(today, tipo=BOLETA).fields)
    for name in dropped:
        del fields[name]

    invoice_id = await _routing_invoice(db_pool, profile_id, Reading(fields=fields, document_url=None))
    await _run(db_pool, cfg, invoice_id)

    async with db_pool.connection() as conn:
        row = await _invoice(conn, invoice_id)
        outbox = await _outbox(conn, profile_id)
        jobs = await _jobs(conn, invoice_id)
    assert row == ("CONFIRMING", "BR-R03", None)
    assert jobs == []
    _, rule_id, buttons = outbox[-1]
    assert rule_id == "BR-R03"
    assert buttons == [
        {"id": button_id(invoice_id, "pick", 0, 0), "title": "Mi empresa (Google)"},
        {"id": button_id(invoice_id, "pick", 1, 0), "title": "Boletas a mi DNI"},
        {"id": button_id(invoice_id, "cancel"), "title": "Cancelar"},
    ]


@pytest.mark.parametrize("refusal", ["duplicate", "boleta"])
async def test_a_routing_cancel_after_filing_queues_the_row_check(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], refusal: str
) -> None:
    """BR-D30: a BR-E04 or routing refusal of an invoice with an early row queues the check."""
    profile_id = f"{FULL_PROFILE}-{uuid4().hex}"
    cfg = _config(profile_id, FULL_PROFILE)
    today = await _today(db_pool)
    reading = _reading(today, tipo=BOLETA) if refusal == "boleta" else _reading(today)
    if refusal == "duplicate":
        first = await _routing_invoice(db_pool, profile_id, reading)
        await _run(db_pool, cfg, first)
    invoice_id = await _routing_invoice(db_pool, profile_id, reading)
    async with db_pool.connection() as conn, conn.transaction():
        await set_pending_row(conn, invoice_id, ("key", OWNER_FLOW))

    await _run(db_pool, cfg, invoice_id)

    async with db_pool.connection() as conn:
        row = await _invoice(conn, invoice_id)
        jobs = await _jobs(conn, invoice_id)
    assert row[0] == "CANCELLED"
    assert jobs == ["file_pending"]


async def _bare_pdf_invoice(
    pool: AsyncConnectionPool[AsyncConnection[Any]], profile_id: str, reading: Reading
) -> tuple[int, str]:
    """Return a routing invoice started by a bare PDF and the external id of its message (D262)."""
    invoice_id = await _routing_invoice(pool, profile_id, reading)
    external_id = f"pdf-{uuid4().hex}"
    async with pool.connection() as conn, conn.transaction():
        await conn.execute(
            "INSERT INTO messages"
            " (channel, external_id, profile_id, kind, received_at, payload_json, invoice_id)"
            " VALUES ('whatsapp', %s, %s, 'document', now(), '{}', %s)",
            (external_id, profile_id, invoice_id),
        )
        await conn.execute(
            "UPDATE invoices SET flow_data_json = flow_data_json || '{\"bare_pdf\": true}' WHERE id = %s",
            (invoice_id,),
        )
    return invoice_id, external_id


async def test_bare_pdf_with_a_waiting_receipts_key_becomes_its_file(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D262, R-1.5: a bare PDF whose key a MANUAL_REQUIRED receipt holds is that receipt's file, no BR-E04."""
    profile_id = f"{FULL_PROFILE}-{uuid4().hex}"
    cfg = _config(profile_id, FULL_PROFILE)
    reading = _reading(await _today(db_pool))
    waiting = await _routing_invoice(db_pool, profile_id, reading)
    await _run(db_pool, cfg, waiting)
    async with db_pool.connection() as conn, conn.transaction():
        await set_state(conn, waiting, "MANUAL_REQUIRED", rule_id="BR-F07")
    bare, external_id = await _bare_pdf_invoice(db_pool, profile_id, reading)

    await _run(db_pool, cfg, bare)

    async with db_pool.connection() as conn:
        bare_row = await _invoice(conn, bare)
        waiting_row = await _invoice(conn, waiting)
        outbox = await _outbox(conn, profile_id)
        jobs = await _jobs(conn, waiting)
        cur = await conn.execute("SELECT invoice_id FROM messages WHERE external_id = %s", (external_id,))
        linked = await cur.fetchall()
    assert bare_row[0] == "CANCELLED"
    assert waiting_row[0] == "MANUAL_REQUIRED"
    assert linked == [(waiting,)]
    assert jobs[-1] == "attach_upload"
    assert [rule for _, rule, _ in outbox if rule == "BR-E04"] == []


async def test_bare_pdf_of_another_invoice_is_a_new_receipt_and_leaves_the_waiting_one(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D262: a bare PDF with another key routes as a new receipt; the waiting receipt is untouched."""
    profile_id = f"{FULL_PROFILE}-{uuid4().hex}"
    cfg = _config(profile_id, FULL_PROFILE)
    waiting_reading = _reading(await _today(db_pool))
    waiting = await _routing_invoice(db_pool, profile_id, waiting_reading)
    await _run(db_pool, cfg, waiting)
    async with db_pool.connection() as conn, conn.transaction():
        await set_state(conn, waiting, "MANUAL_REQUIRED", rule_id="BR-F07")
    jobs_before = await _jobs_of(db_pool, waiting)
    other_reading = dataclasses.replace(
        waiting_reading,
        fields={**waiting_reading.fields, "numero": _field("99999")},
    )
    bare, _ = await _bare_pdf_invoice(db_pool, profile_id, other_reading)

    await _run(db_pool, cfg, bare)

    async with db_pool.connection() as conn:
        bare_row = await _invoice(conn, bare)
        waiting_row = await _invoice(conn, waiting)
        outbox = await _outbox(conn, profile_id)
    assert bare_row[:2] == ("VALIDATING", "BR-R02")
    assert waiting_row[0] == "MANUAL_REQUIRED"
    assert await _jobs_of(db_pool, waiting) == jobs_before
    assert [rule for _, rule, _ in outbox if rule == "BR-E04"] == []


async def _jobs_of(pool: AsyncConnectionPool[AsyncConnection[Any]], invoice_id: int) -> list[str]:
    """Return the invoice's queued job steps (D262 tests)."""
    async with pool.connection() as conn:
        return await _jobs(conn, invoice_id)


async def test_bare_pdf_with_a_key_held_by_a_finished_invoice_is_a_duplicate(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D262, BR-E04: only a receipt still waiting for files takes the PDF; a DONE holder still cancels it."""
    profile_id = f"{FULL_PROFILE}-{uuid4().hex}"
    cfg = _config(profile_id, FULL_PROFILE)
    reading = _reading(await _today(db_pool))
    first = await _routing_invoice(db_pool, profile_id, reading)
    await _run(db_pool, cfg, first)
    async with db_pool.connection() as conn, conn.transaction():
        await set_state(conn, first, "DONE")
    bare, _ = await _bare_pdf_invoice(db_pool, profile_id, reading)

    await _run(db_pool, cfg, bare)

    async with db_pool.connection() as conn:
        row = await _invoice(conn, bare)
        outbox = await _outbox(conn, profile_id)
    assert row[:2] == ("CANCELLED", "BR-E04")
    assert outbox[-1][1] == "BR-E04"


async def _fetching_holder(
    pool: AsyncConnectionPool[AsyncConnection[Any]],
    cfg: Config,
    profile_id: str,
    reading: Reading,
    state: str = "FETCHING_DOCS",
) -> int:
    """Return a receipt routed to its flow and now in ``state``, as while its mailbox wait runs (D269)."""
    holder = await _routing_invoice(pool, profile_id, reading)
    await _run(pool, cfg, holder)
    async with pool.connection() as conn, conn.transaction():
        await set_state(
            conn, holder, state, rule_id={"WAITING_CAPTCHA": "BR-F18", "MANUAL_REQUIRED": "BR-F07"}.get(state)
        )
    return holder


async def _pdf_copy(
    pool: AsyncConnectionPool[AsyncConnection[Any]], profile_id: str, reading: Reading, *, digital: bool
) -> tuple[int, str]:
    """Return a routing invoice started by a lone PDF, read from its text layer or scanned (D269, D261)."""
    copy, external_id = await _bare_pdf_invoice(pool, profile_id, reading)
    async with pool.connection() as conn, conn.transaction():
        await merge_flow_data(conn, copy, {"sent_pdf_digital": digital, "bare_pdf": False})
        await add_file(
            conn,
            copy,
            FileRecord(kind="pdf", local_path="x.pdf", remote_ref=f"ref-{copy}", sha256="0" * 64, size=1),
        )
    return copy, external_id


async def test_digital_pdf_of_a_fetching_receipt_becomes_its_file(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D269, BR-E04: a lone digital PDF with the key of a FETCHING_DOCS receipt is its file, no BR-E04."""
    profile_id = f"{FULL_PROFILE}-{uuid4().hex}"
    cfg = _config(profile_id, FULL_PROFILE)
    reading = _reading(await _today(db_pool))
    holder = await _fetching_holder(db_pool, cfg, profile_id, reading)
    copy, external_id = await _pdf_copy(db_pool, profile_id, reading, digital=True)

    await _run(db_pool, cfg, copy)

    async with db_pool.connection() as conn:
        copy_row = await _invoice(conn, copy)
        holder_row = await _invoice(conn, holder)
        outbox = await _outbox(conn, profile_id)
        jobs = await _jobs(conn, holder)
        cur = await conn.execute("SELECT invoice_id FROM messages WHERE external_id = %s", (external_id,))
        linked = await cur.fetchall()
        flow_data = await load_flow_data(conn, holder)
    assert copy_row[0] == "CANCELLED"
    assert holder_row[0] == "FETCHING_DOCS"
    assert linked == [(holder,)]
    assert jobs[-1] == "attach_upload"
    assert flow_data["folded_pdf_ref"]
    assert [rule for _, rule, _ in outbox if rule == "BR-E04"] == []


async def test_digital_pdf_of_a_receipt_waiting_for_a_captcha_becomes_its_file(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D269: the person sends the PDF instead of the captcha letters: WAITING_CAPTCHA takes it too."""
    profile_id = f"{FULL_PROFILE}-{uuid4().hex}"
    cfg = _config(profile_id, FULL_PROFILE)
    reading = _reading(await _today(db_pool))
    holder = await _fetching_holder(db_pool, cfg, profile_id, reading, "WAITING_CAPTCHA")
    copy, _ = await _pdf_copy(db_pool, profile_id, reading, digital=True)

    await _run(db_pool, cfg, copy)

    async with db_pool.connection() as conn:
        copy_row = await _invoice(conn, copy)
        jobs = await _jobs(conn, holder)
    assert copy_row[0] == "CANCELLED"
    assert jobs[-1] == "attach_upload"


async def test_scanned_pdf_of_a_fetching_receipt_stays_a_duplicate(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D269, BR-E04: a scan saved as PDF (no digital flag) leaves the holder untouched."""
    profile_id = f"{FULL_PROFILE}-{uuid4().hex}"
    cfg = _config(profile_id, FULL_PROFILE)
    reading = _reading(await _today(db_pool))
    holder = await _fetching_holder(db_pool, cfg, profile_id, reading)
    jobs_before = await _jobs_of(db_pool, holder)
    copy, _ = await _pdf_copy(db_pool, profile_id, reading, digital=False)

    await _run(db_pool, cfg, copy)

    async with db_pool.connection() as conn:
        copy_row = await _invoice(conn, copy)
        holder_row = await _invoice(conn, holder)
    assert copy_row[:2] == ("CANCELLED", "BR-E04")
    assert holder_row[0] == "FETCHING_DOCS"
    assert await _jobs_of(db_pool, holder) == jobs_before


async def test_digital_pdf_of_a_fetching_receipt_whose_flow_takes_no_pdf_stays_a_duplicate(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D269, D262: a flow with ``manual_uploads: []`` takes no PDF, so the copy is BR-E04 as before."""
    profile_id = f"{FULL_PROFILE}-{uuid4().hex}"
    cfg = _config(profile_id, FULL_PROFILE)
    cfg = cfg.model_copy(
        update={
            "flows": {
                name: flow.model_copy(update={"manual_uploads": []}) for name, flow in cfg.flows.items()
            }
        }
    )
    reading = _reading(await _today(db_pool))
    holder = await _fetching_holder(db_pool, cfg, profile_id, reading)
    copy, _ = await _pdf_copy(db_pool, profile_id, reading, digital=True)

    await _run(db_pool, cfg, copy)

    async with db_pool.connection() as conn:
        copy_row = await _invoice(conn, copy)
        holder_row = await _invoice(conn, holder)
    assert copy_row[:2] == ("CANCELLED", "BR-E04")
    assert holder_row[0] == "FETCHING_DOCS"


async def test_digital_pdf_of_a_receipt_that_already_holds_a_digital_pdf_stays_a_duplicate(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D269, BR-E04: a resend of the digital PDF a fetching receipt already holds is not folded."""
    profile_id = f"{FULL_PROFILE}-{uuid4().hex}"
    cfg = _config(profile_id, FULL_PROFILE)
    reading = _reading(await _today(db_pool))
    holder = await _fetching_holder(db_pool, cfg, profile_id, reading)
    async with db_pool.connection() as conn, conn.transaction():
        await merge_flow_data(conn, holder, {"sent_pdf_digital": True})
        await add_file(
            conn,
            holder,
            FileRecord(kind="pdf", local_path="h.pdf", remote_ref="h", sha256="1" * 64, size=1),
        )
    copy, _ = await _pdf_copy(db_pool, profile_id, reading, digital=True)

    await _run(db_pool, cfg, copy)

    async with db_pool.connection() as conn:
        copy_row = await _invoice(conn, copy)
    assert copy_row[:2] == ("CANCELLED", "BR-E04")


async def test_digital_pdf_beside_another_waiting_receipt_goes_to_the_fetching_one(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D269, D262: another receipt in MANUAL_REQUIRED does not change where a PDF with this key goes."""
    profile_id = f"{FULL_PROFILE}-{uuid4().hex}"
    cfg = _config(profile_id, FULL_PROFILE)
    today = await _today(db_pool)
    reading = _reading(today)
    holder = await _fetching_holder(db_pool, cfg, profile_id, reading)
    other_reading = _reading(today)
    other = await _fetching_holder(db_pool, cfg, profile_id, other_reading, "MANUAL_REQUIRED")
    copy, _ = await _pdf_copy(db_pool, profile_id, reading, digital=True)
    other_jobs = await _jobs_of(db_pool, other)

    await _run(db_pool, cfg, copy)

    async with db_pool.connection() as conn:
        copy_row = await _invoice(conn, copy)
    assert copy_row[0] == "CANCELLED"
    assert (await _jobs_of(db_pool, holder))[-1] == "attach_upload"
    assert await _jobs_of(db_pool, other) == other_jobs


async def test_digital_pdf_of_a_receipt_waiting_for_files_is_folded_without_the_bare_flag(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D269: a MANUAL_REQUIRED holder takes the lone digital PDF with no bare flag, no BR-E04."""
    profile_id = f"{FULL_PROFILE}-{uuid4().hex}"
    cfg = _config(profile_id, FULL_PROFILE)
    reading = _reading(await _today(db_pool))
    holder = await _fetching_holder(db_pool, cfg, profile_id, reading, "MANUAL_REQUIRED")
    copy, _ = await _pdf_copy(db_pool, profile_id, reading, digital=True)

    await _run(db_pool, cfg, copy)

    async with db_pool.connection() as conn:
        copy_row = await _invoice(conn, copy)
        outbox = await _outbox(conn, profile_id)
    assert copy_row[0] == "CANCELLED"
    assert (await _jobs_of(db_pool, holder))[-1] == "attach_upload"
    assert [rule for _, rule, _ in outbox if rule == "BR-E04"] == []


async def test_digital_pdf_with_no_known_media_ref_stays_a_duplicate(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D269, BR-E04: a PDF the fold could not name is never folded, so it is never lost in silence."""
    profile_id = f"{FULL_PROFILE}-{uuid4().hex}"
    cfg = _config(profile_id, FULL_PROFILE)
    reading = _reading(await _today(db_pool))
    holder = await _fetching_holder(db_pool, cfg, profile_id, reading)
    copy, _ = await _pdf_copy(db_pool, profile_id, reading, digital=True)
    async with db_pool.connection() as conn, conn.transaction():
        await conn.execute("UPDATE files SET remote_ref = NULL WHERE invoice_id = %s", (copy,))

    await _run(db_pool, cfg, copy)

    async with db_pool.connection() as conn:
        copy_row = await _invoice(conn, copy)
    assert copy_row[:2] == ("CANCELLED", "BR-E04")
    assert (await _jobs_of(db_pool, holder))[-1:] != ["attach_upload"]
