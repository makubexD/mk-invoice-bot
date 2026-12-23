"""Decoys from a helper result through extract and route: no wrong flow (BR-R04, D248)."""

from __future__ import annotations

import asyncio
import hashlib
import itertools
from collections.abc import AsyncIterator
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import cv2
import numpy as np
import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from invoicebot.config.loader import load_config
from invoicebot.config.models import Config, StoreDirectory
from invoicebot.extract.fields import (
    BUYER_DNI_ANCHORED,
    FULL_CONFIDENCE,
    Field,
    Flag,
    Reading,
    Source,
    reading_to_json,
)
from invoicebot.extract.merge import merge
from invoicebot.extract.ocr import OcrText, OcrWord
from invoicebot.extract.ocr_parse import parse_ocr
from invoicebot.extract.parsing_rules import load_rules
from invoicebot.pipeline import extract as extract_module
from invoicebot.pipeline.extract import (
    ROUTE_STEP,
    ExtractInputs,
    _HelperResult,
    flows_by_profile,
    make_extract_handler,
)
from invoicebot.pipeline.gaps import GapContext
from invoicebot.pipeline.handlers import EXTRACT_STEP
from invoicebot.pipeline.route import make_route_handler
from invoicebot.queue.jobs import Job
from invoicebot.routing.router import compile_rules
from invoicebot.store.invoices import FileRecord, add_file, create_invoice, load_reading

pytestmark = pytest.mark.asyncio(loop_scope="session")

ROOT = Path(__file__).resolve().parents[2]
EXAMPLE = ROOT / "config" / "example.yaml"
RULES_PATH = ROOT / "config" / "parsing_rules.yaml"
# From tests/synthetic_rucs.txt; no real RUC may appear here.
OWNER_RUC = "20000000001"
WORK_RUC = "20000000028"
ISSUER_RUC = "20000000036"
STRANGER_RUC = "20000000044"
OTHER_DNI = "40000001"
OWN_FLOW = "personal_google"
WORK_FLOW = "work_microsoft"
DNI_FLOW = "personal_dni"
_NUMERO = itertools.count(80000)


@pytest.fixture
def cfg(tmp_path: Path) -> Config:
    """Return the example config with our two RUCs made numeric, so rules and owner agree."""
    text = EXAMPLE.read_text(encoding="utf-8")
    text = text.replace("20XXXXXXXXX", OWNER_RUC).replace("20YYYYYYYYY", WORK_RUC)
    path = tmp_path / "config.yaml"
    path.write_text(text, encoding="utf-8")
    return load_config(path)


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def _issuer_padron(db_pool: AsyncConnectionPool[AsyncConnection[Any]]) -> AsyncIterator[None]:
    """Start from a padrón that holds only the issuer (R-2.5)."""
    async with db_pool.connection() as conn, conn.transaction():
        await conn.execute("DELETE FROM padron")
        await conn.execute(
            "INSERT INTO padron (ruc, razon_social, estado, condicion) VALUES (%s, %s, %s, %s)",
            (int(ISSUER_RUC), "PROVEEDOR SINTETICO SAC", "ACTIVO", "HABIDO"),
        )
    yield


def _buyer(
    value: str, source: Source = "qr", flag: Flag | None = "inferred", confidence: float = 0.9
) -> Field:
    """Return the buyer's document as ``source`` read it."""
    return Field(value, source, confidence, flag=flag)


def _reading(
    buyer: Field, *, tipo: str = "01", issuer: str | None = ISSUER_RUC, anchored: bool = False
) -> Reading:
    """Return a whole reading made out to ``buyer``."""
    yesterday = datetime.now(UTC).date() - timedelta(days=1)
    values = {
        "tipo": tipo,
        "serie": "B001" if tipo == "03" else "F001",
        "numero": str(next(_NUMERO)),
        "fecha_emision": yesterday.isoformat(),
        "total": "20.00",
    }
    if issuer is not None:
        values["ruc_emisor"] = issuer
    fields = {name: Field(value, "qr", FULL_CONFIDENCE) for name, value in values.items()}
    fields["num_doc_adq"] = buyer
    kind = "6" if len(buyer.value) == 11 else "1"
    fields["tipo_doc_adq"] = replace(buyer, value=kind)
    if anchored:
        fields[BUYER_DNI_ANCHORED] = buyer
    return Reading(fields=fields, document_url="https://unlisted.example.test/doc")


def _crossed_readers() -> Reading:
    """Return the merge of an OCR buyer that is not ours and a QR buyer that is."""
    qr = _reading(_buyer(OWNER_RUC))
    other = _buyer(STRANGER_RUC, source="ocr", flag=None, confidence=FULL_CONFIDENCE)
    fields = {**qr.fields, "num_doc_adq": other, "tipo_doc_adq": replace(other, value="6")}
    return merge(Reading(fields=fields, document_url=None), qr)


def _another_documents_qr(*, date_read: bool = True, qr_date: bool = True) -> Reading:
    """Return the merge of a printed receipt with a QR that differs on total and date.

    Without ``qr_date`` the QR gives no date, so only its total disputes the print.
    """
    qr = _reading(_buyer(OWNER_RUC))
    other = {
        "total": Field("33.00", "ocr", FULL_CONFIDENCE),
        "fecha_emision": Field("2026-01-02", "ocr", FULL_CONFIDENCE),
    }
    printed = {name: field for name, field in qr.fields.items() if not name.endswith("_adq")}
    if not date_read:
        del printed["fecha_emision"], other["fecha_emision"]
    doubted = {name: replace(field, flag="inferred") for name, field in qr.fields.items()}
    if not qr_date:
        del doubted["fecha_emision"]
    return merge(
        Reading(fields={**printed, **other}, document_url=None),
        Reading(fields=doubted, document_url=qr.document_url),
    )


def _printed_dni(*lines: str) -> Reading:
    """Return a boleta whose buyer is what the OCR parser reads from ``lines``."""
    words = tuple(tuple(OcrWord(text=word, confidence=0.95) for word in line.split()) for line in lines)
    printed = parse_ocr(OcrText(lines=words), load_rules(RULES_PATH)).reading
    rest = _reading(_buyer(OWNER_RUC), tipo="03").fields
    fields = {name: field for name, field in rest.items() if not name.endswith("_adq")}
    return merge(printed, Reading(fields=fields, document_url=None))


@dataclass(frozen=True)
class Outcome:
    """Where an invoice ends after extract and route."""

    state: str
    rule_id: str | None = None
    flow: str | None = None


def _filed(flow: str) -> Outcome:
    """Return the outcome of a receipt routed with no question."""
    return Outcome("VALIDATING", None, flow)


ASKED = Outcome("CONFIRMING", "BR-R04")


def _job(invoice_id: int, step: str, job_id: int = 1) -> Job:
    """Build the leased job a handler receives."""
    return Job(
        id=job_id, invoice_id=invoice_id, step=step, attempts=0, crashes=0, lease_until=datetime.now(UTC)
    )


async def _invoice(pool: AsyncConnectionPool[AsyncConnection[Any]], profile_id: str, photo: Path) -> int:
    """Create a RECEIVED invoice of ``profile_id`` holding one blank photo."""
    assert cv2.imwrite(str(photo), np.full((100, 100), 255, dtype=np.uint8))
    data = await asyncio.to_thread(photo.read_bytes)
    record = FileRecord(
        kind="photo",
        local_path=str(photo),
        remote_ref=None,
        sha256=hashlib.sha256(data).hexdigest(),
        size=len(data),
    )
    async with pool.connection() as conn, conn.transaction():
        invoice_id = await create_invoice(conn, profile_id, "whatsapp")
        await add_file(conn, invoice_id, record)
    return invoice_id


async def _extract_and_route(
    pool: AsyncConnectionPool[AsyncConnection[Any]],
    cfg: Config,
    reading: Reading,
    template: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[int, Outcome]:
    """Run ``reading`` through extract, and route when extract sends it on."""
    profile_id = f"{template}-{uuid4().hex}"
    cfg = cfg.model_copy(update={"profiles": {profile_id: cfg.profiles[template]}})
    invoice_id = await _invoice(pool, profile_id, tmp_path / f"{profile_id}.png")
    helper = _HelperResult(reading=reading_to_json(reading), variant=None, decoder=None, ocr=True, error=None)

    async def _fake_helper(*_args: Any, **_kwargs: Any) -> _HelperResult:
        return helper

    monkeypatch.setattr(extract_module, "run_extract_helper", _fake_helper)
    inputs = ExtractInputs(
        cfg.extraction,
        cfg.limits.media,
        RULES_PATH,
        frozenset({cfg.owner.ruc, cfg.work.ruc}),
        cfg.routing,
        cfg.owner.ruc,
        flows_by_profile(cfg.profiles),
        data_dir=None,
        owner_dni=cfg.owner.dni,
    )
    gaps = GapContext(profiles=cfg.profiles, gaps_cfg=cfg.gaps)
    await make_extract_handler(pool, inputs, gaps, helper_prefix=())(_job(invoice_id, EXTRACT_STEP))
    if (await _outcome(pool, invoice_id)).state == "ROUTING":
        directory = StoreDirectory(stores={}, portals={})
        handler = make_route_handler(pool, cfg, directory, compile_rules(cfg.routing))
        await handler(_job(invoice_id, ROUTE_STEP, await _route_job_id(pool, invoice_id)))
    return invoice_id, await _outcome(pool, invoice_id)


async def _route_job_id(pool: AsyncConnectionPool[AsyncConnection[Any]], invoice_id: int) -> int:
    """Return the id of the route job extract queued, so the run is not superseded (D95)."""
    async with pool.connection() as conn:
        cur = await conn.execute(
            "SELECT id FROM jobs WHERE invoice_id = %s AND step = %s ORDER BY id DESC LIMIT 1",
            (invoice_id, ROUTE_STEP),
        )
        row = await cur.fetchone()
    assert row is not None
    return int(row[0])


async def _outcome(pool: AsyncConnectionPool[AsyncConnection[Any]], invoice_id: int) -> Outcome:
    """Return the invoice's state, rule and flow."""
    async with pool.connection() as conn:
        cur = await conn.execute("SELECT state, rule_id, flow_id FROM invoices WHERE id = %s", (invoice_id,))
        row = await cur.fetchone()
    assert row is not None
    return Outcome(row[0], row[1], row[2])


def _dni_receipt(*, anchored: bool, tipo: str = "03", dni: str = "40000000") -> Reading:
    """Return a reading whose buyer is a DNI that OCR read."""
    return _reading(_buyer(dni, source="ocr"), tipo=tipo, anchored=anchored)


@dataclass(frozen=True)
class Case:
    """One decoy: what is read, who sends it and where it must end."""

    reading: Reading
    expected: Outcome
    template: str = "yo"


@pytest.mark.parametrize(
    "case",
    [
        pytest.param(Case(_reading(_buyer(OWNER_RUC)), _filed(OWN_FLOW)), id="qr-owner"),
        pytest.param(Case(_reading(_buyer(WORK_RUC)), _filed(WORK_FLOW)), id="qr-work"),
        pytest.param(
            Case(_reading(_buyer(WORK_RUC, source="ocr", flag=None, confidence=0.4)), ASKED),
            id="weak-ocr-work",
        ),
        pytest.param(Case(_reading(_buyer(OWNER_RUC, source="ocr")), ASKED), id="repaired-ocr-owner"),
        pytest.param(Case(_reading(_buyer(STRANGER_RUC)), ASKED), id="qr-not-ours"),
        pytest.param(Case(_crossed_readers(), ASKED), id="readers-disagree"),
        pytest.param(
            Case(_reading(_buyer(OWNER_RUC), tipo="07"), Outcome("CANCELLED", "BR-R08")),
            id="qr-owner-credit-note",
        ),
        pytest.param(Case(_dni_receipt(anchored=True), _filed(DNI_FLOW)), id="anchored-dni"),
        pytest.param(Case(_dni_receipt(anchored=False), ASKED), id="loose-dni"),
        pytest.param(Case(_dni_receipt(anchored=False, tipo="01"), ASKED), id="loose-dni-factura"),
        pytest.param(
            Case(_reading(_buyer(WORK_RUC)), Outcome("CANCELLED", "BR-R05"), "asistente"),
            id="work-without-permission",
        ),
        pytest.param(Case(_dni_receipt(anchored=True, dni=OTHER_DNI), ASKED), id="another-persons-dni"),
        pytest.param(Case(_dni_receipt(anchored=True, tipo="01"), ASKED), id="anchored-dni-factura"),
        pytest.param(Case(_another_documents_qr(), ASKED), id="another-documents-qr"),
        pytest.param(Case(_another_documents_qr(date_read=False), ASKED), id="another-documents-qr-total"),
        pytest.param(Case(_another_documents_qr(qr_date=False), ASKED), id="another-documents-qr-no-date"),
        pytest.param(Case(_printed_dni("CLIENTE: ANA DNI 40000000"), _filed(DNI_FLOW)), id="printed-dni"),
        pytest.param(Case(_printed_dni("CLIENTE: CLIENTES VARIOS", "DNI 40000000"), ASKED), id="nobody"),
    ],
)
async def test_decoy_ends_where_it_should(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
    cfg: Config,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    case: Case,
) -> None:
    """BR-R04, D248: each decoy is filed only when the buyer is surely the owner's or the employer's."""
    expected = case.expected
    _, outcome = await _extract_and_route(db_pool, cfg, case.reading, case.template, tmp_path, monkeypatch)

    assert outcome.state == expected.state
    if expected.state == "VALIDATING":
        assert outcome.flow == expected.flow
    else:
        assert outcome.rule_id == expected.rule_id


async def test_own_buyer_without_an_issuer_stays_inferred(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
    cfg: Config,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """BR-E01, D248: with no issuer read, the own buyer keeps its flag."""
    reading = _reading(_buyer(OWNER_RUC), issuer=None)

    invoice_id, outcome = await _extract_and_route(db_pool, cfg, reading, "yo", tmp_path, monkeypatch)

    assert (outcome.state, outcome.rule_id) == ("EXTRACT_FAILED", "BR-E01")
    async with db_pool.connection() as conn:
        stored = await load_reading(conn, invoice_id)
    assert stored is not None
    assert stored.fields["num_doc_adq"].flag == "inferred"
