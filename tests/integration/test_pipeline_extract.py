"""Integration tests for the extract handler and its helper process.

Every test runs the real ``python -m invoicebot.extract`` helper on an image or PDF built in
the test (R-2.1, R-2.13, R-2.15, BR-E01, BR-E02, BR-E05, R-9.4). The database is real Postgres.
"""

from __future__ import annotations

import asyncio
import contextlib
import ctypes
import hashlib
import json
import logging
import os
import shlex
import signal
import sys
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

import cv2
import numpy as np
import pypdfium2 as pdfium
import pypdfium2.raw as raw
import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from invoicebot.channels.base import AttachmentKind
from invoicebot.channels.buttons import button_id
from invoicebot.config.loader import load_config
from invoicebot.config.models import Extraction, MediaLimits, MediaMaxBytes, Ocr, Routing, RoutingRule
from invoicebot.extract.fields import (
    BUYER_NAME,
    FULL_CONFIDENCE,
    ISSUER_NAME,
    QR_ISSUER,
    REQUIRED,
    UNCHECKED_BUYER_RUC,
    Field,
    Flag,
    Reading,
    Source,
    reading_to_json,
)
from invoicebot.extract.merge import merge
from invoicebot.extract.qr_payload import parse_qr_payload
from invoicebot.gaps.kinds import fingerprint
from invoicebot.pipeline import extract as extract_module
from invoicebot.pipeline.extract import (
    MAX_HELPER_OUTPUT_BYTES,
    ROUTE_STEP,
    ExtractInputs,
    _HelperResult,
    _parse_result,
    extract_helper_env,
    helper_argv,
    make_extract_handler,
)
from invoicebot.pipeline.gaps import RULE_GAP_ADMIN, GapContext
from invoicebot.pipeline.handlers import EXTRACT_STEP
from invoicebot.pipeline.unreadable import unreadable_text
from invoicebot.queue.jobs import Job
from invoicebot.ruc import is_valid_ruc
from invoicebot.rules.messages_es import BUTTON_CANCEL, BUTTON_EDIT
from invoicebot.store.flow_b import SENT_PDF_DIGITAL, load_flow_data, merge_flow_data
from invoicebot.store.invoices import FileRecord, add_file, create_invoice, load_reading, set_state

pytestmark = pytest.mark.asyncio(loop_scope="session")

#: Prints the helper's address space once its modules are loaded, before it reads any input.
HELPER_IMPORT_VMSIZE_SCRIPT = (
    "import cv2, invoicebot.extract.__main__\n"
    "cv2.setNumThreads(0)\n"
    "print(next(l.split()[1] for l in open('/proc/self/status') if l.startswith('VmSize:')))\n"
)
#: The helper caps itself at 3 GiB (RLIMIT_AS). With one OpenBLAS thread it loads in about 312 MiB and each
#: extra thread adds about 170 MiB, so this bound fails without the pin on any host with two or more cores.
HELPER_IMPORT_MAX_KIB = 448 * 1024

#: From tests/synthetic_rucs.txt; no real RUC may appear here.
SYNTHETIC_RUC = "20000000001"
#: The synthetic employer RUC the handler files invoices for (D199).
WORK_RUC = "20000000010"
#: The owner RUC the extract handler gets; no test routes to it, so D215's own-buyer path stays off.
OWNER_RUC = "20000000099"
#: The same number with its last digit changed, so the check digit is deliberately wrong.
BAD_CHECK_DIGIT_RUC = "20000000002"
SERIE = "F001"
NUMERO = "15160"
IGV = "7.36"
TOTAL = "49.90"
FECHA = "2026-11-13"
UNSUPPORTED_TIPO = "09"
VALID_PAYLOAD = f"{SYNTHETIC_RUC}|01|{SERIE}|{NUMERO}|{IGV}|{TOTAL}|{FECHA}|6|{SYNTHETIC_RUC}"
BAD_RUC_PAYLOAD = f"{BAD_CHECK_DIGIT_RUC}|01|{SERIE}|{NUMERO}|{IGV}|{TOTAL}|{FECHA}|6|{SYNTHETIC_RUC}"
UNSUPPORTED_TIPO_PAYLOAD = (
    f"{SYNTHETIC_RUC}|{UNSUPPORTED_TIPO}|{SERIE}|{NUMERO}|{IGV}|{TOTAL}|{FECHA}|6|{SYNTHETIC_RUC}"
)
WHITE = 255
RULES_PATH = Path(__file__).resolve().parents[2] / "config" / "parsing_rules.yaml"
EXAMPLE_CONFIG = RULES_PATH.parent / "example.yaml"
CANVAS = 800  # height and width, in pixels
QR_SCALE = 6
QR_TOP = 100
QR_LEFT = 100
PNG = ".png"
PDF_TEXT_LEFT = 40
PDF_FIRST_LINE_TOP = 700
PDF_LINE_HEIGHT = 50
PDF_FONT_SIZE = 14
PDF_TEXT_PAGE = (600, 800)  # width, height
PDF_BLANK_PAGE = (200, 200)
#: A PDF byte cap small enough that a padded invoice exceeds it (R-1.11).
PDF_BYTE_CAP = 2 * 1024 * 1024
OCR_TIMEOUT_S = 30
HELPER_TIMEOUT_S = 50
#: A recent date, so an invoice read from the photo still routes (BR-E03).
PRINTED_DATE = datetime.now(UTC).date()
#: The six required fields as printed text on the photo (R-2.3, D81).
PRINTED_LINES = (
    f"RUC {SYNTHETIC_RUC}",
    "FACTURA ELECTRONICA",
    f"{SERIE}-{NUMERO}",
    f"Fecha de emision: {PRINTED_DATE:%d/%m/%Y}",
    f"IMPORTE TOTAL S/ {TOTAL}",
)
#: A page-1 text layer carrying the six required fields (R-2.15, D122).
PDF_TEXT_LINES = (
    f"RUC: {SYNTHETIC_RUC}",
    f"FACTURA ELECTRONICA {SERIE}-{NUMERO}",
    f"Fecha de emision: {PRINTED_DATE:%d/%m/%Y}",
    f"IMPORTE TOTAL S/ {TOTAL}",
)
#: The OCR total when the printed value disagrees with the QR (D81).
CONFLICT_TOTAL = "12.50"
#: The synthetic razón social the seeded padrón row carries (R-2.5).
PADRON_RAZON_SOCIAL = "EMPRESA DE PRUEBA"
#: The synthetic razón social the fake OCR reading carries, which the padrón replaces (R-2.5).
OCR_RAZON_SOCIAL = "EMPRESA LEIDA"
#: The gap two unreadable invoices from SYNTHETIC_RUC share (BR-E06, D115).
PARSER_MISS_FINGERPRINT = fingerprint("PARSER_MISS", SYNTHETIC_RUC)
#: A QR payload carrying the same values as PRINTED_LINES (D81).
CONFIRMING_PAYLOAD = (
    f"{SYNTHETIC_RUC}|01|{SERIE}|{NUMERO}|{IGV}|{TOTAL}|{PRINTED_DATE.isoformat()}|6|{SYNTHETIC_RUC}"
)
EXPIRED_TIMEOUT_S = 0.001  # far below any decode, so the helper always times out
SLOW_HELPER_SCRIPT = "import time; time.sleep(30)"
#: A helper that prints more than the output cap and exits 0 (R-9.2).
OVERSIZED_HELPER_SCRIPT = f"import sys; sys.stdout.write('x' * {MAX_HELPER_OUTPUT_BYTES + 1})"
#: A helper that starts a sleeping grandchild, records its pid, then sleeps (R-9.2).
#: The grandchild must not hold the helper's stdout pipe, or reading stdout to EOF
#: would keep the handler waiting until the grandchild exits.
TREE_HELPER_SCRIPT = (
    "import subprocess, sys, time\n"
    "child = subprocess.Popen(\n"
    "    [sys.executable, '-c', 'import time; time.sleep(30)'],\n"
    "    stdout=subprocess.DEVNULL,\n"
    "    stderr=subprocess.DEVNULL,\n"
    ")\n"
    "with open(sys.argv[1], 'w') as pid_file:\n"
    "    pid_file.write(str(child.pid))\n"
    "time.sleep(30)\n"
)
#: Long enough for the grandchild to start, short enough to keep the test quick.
TREE_TIMEOUT_S = 2.0
#: How long a killed grandchild may take to be reparented and reaped by init.
GRANDCHILD_GONE_TIMEOUT_S = 3.0
GRANDCHILD_POLL_S = 0.05
CHILD_START_TIMEOUT_S = 10
SIGKILL_EXIT_CODE = -9


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def _empty_padron(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> AsyncIterator[None]:
    """Start each test from an empty padrón, so no row from another test fills a reading (R-2.5)."""
    async with db_pool.connection() as conn, conn.transaction():
        await conn.execute("DELETE FROM padron")
    yield


#: The media limits of config/example.yaml (R-1.11).
MEDIA = MediaLimits(
    max_megapixels=40,
    max_bytes=MediaMaxBytes(image=10_485_760, pdf=10_485_760, xml=2_097_152, zip=20_971_520),
    zip_max_entries=20,
    zip_max_ratio=50,
)


def _config(*, helper_timeout_s: float = HELPER_TIMEOUT_S) -> Extraction:
    """Return the extraction config the handler runs with.

    The timeout tests deliberately use a helper timeout at or below the OCR timeout, which the
    model refuses (D81); ``model_copy`` sets it there without revalidation.
    """
    config = Extraction(
        max_image_px=2000,
        ocr=Ocr(engine="tesseract", lang="spa", psm=4, timeout_s=OCR_TIMEOUT_S),
        review_threshold=0.8,
        max_invoice_age_days=365,
        igv_rates=[Decimal("0.18"), Decimal("0.105"), Decimal("0.10")],
        supported_tipos=["01", "03", "07", "08"],
        helper_timeout_s=HELPER_TIMEOUT_S,
    )
    if helper_timeout_s == HELPER_TIMEOUT_S:
        return config
    return config.model_copy(update={"helper_timeout_s": helper_timeout_s})


def _gap_context() -> GapContext:
    """Return the example config's profiles and gaps settings, PARSER_MISS a digest kind."""
    cfg = load_config(EXAMPLE_CONFIG)
    return GapContext(profiles=cfg.profiles, gaps_cfg=cfg.gaps)


def _canvas() -> np.ndarray:
    """Return a white canvas the size of a photo."""
    return np.full((CANVAS, CANVAS), WHITE, dtype=np.uint8)


def _write_blank_photo(path: Path) -> Path:
    """Write a white photo with no QR and return its path."""
    return _write_image(_canvas(), path)


def _draw_qr(canvas: np.ndarray, payload: str) -> None:
    """Draw ``payload`` as a QR code at the photo's top-left."""
    code = cv2.QRCodeEncoder.create().encode(payload)
    code = cv2.resize(code, None, fx=QR_SCALE, fy=QR_SCALE, interpolation=cv2.INTER_NEAREST)
    height, width = code.shape
    canvas[QR_TOP : QR_TOP + height, QR_LEFT : QR_LEFT + width] = code


def _write_qr_photo(payload: str, path: Path) -> Path:
    """Write a photo carrying ``payload`` as a QR code and return its path."""
    canvas = _canvas()
    _draw_qr(canvas, payload)
    return _write_image(canvas, path)


def _write_printed_photo(
    lines: Sequence[str],
    path: Path,
    draw_text: Callable[[np.ndarray, Sequence[str]], None],
    *,
    qr_payload: str | None = None,
) -> Path:
    """Write a photo carrying ``lines`` as printed text, with a QR code when given."""
    canvas = _canvas()
    if qr_payload is not None:
        _draw_qr(canvas, qr_payload)
    draw_text(canvas, lines)
    return _write_image(canvas, path)


def _write_image(canvas: np.ndarray, path: Path) -> Path:
    """Encode ``canvas`` as a PNG at ``path``."""
    ok, encoded = cv2.imencode(PNG, canvas)
    assert ok
    path.write_bytes(encoded.tobytes())
    return path


def _add_pdf_text(page: pdfium.PdfPage, document: pdfium.PdfDocument, text: str, top: int) -> None:
    """Draw ``text`` on ``page`` as real PDF text, so it lands in the page's text layer (R-2.15)."""
    font = raw.FPDFText_LoadStandardFont(document.raw, b"Helvetica")
    text_object = raw.FPDFPageObj_CreateTextObj(document.raw, font, PDF_FONT_SIZE)
    encoded = (text + "\x00").encode("utf-16-le")
    raw.FPDFText_SetText(text_object, ctypes.cast(encoded, raw.FPDF_WIDESTRING))
    raw.FPDFPageObj_Transform(text_object, 1, 0, 0, 1, PDF_TEXT_LEFT, top)
    raw.FPDFPage_InsertObject(page.raw, text_object)


def _write_text_pdf(path: Path, lines: tuple[str, ...] = PDF_TEXT_LINES) -> Path:
    """Write a one-page PDF whose lines are drawn with pdfium's text API (R-2.15)."""
    document = pdfium.PdfDocument.new()
    page = document.new_page(width=PDF_TEXT_PAGE[0], height=PDF_TEXT_PAGE[1])
    for index, line in enumerate(lines):
        _add_pdf_text(page, document, line, PDF_FIRST_LINE_TOP - index * PDF_LINE_HEIGHT)
    page.gen_content()
    document.save(str(path))
    document.close()
    return path


def _write_blank_pdf(path: Path, pages: int) -> Path:
    """Write a PDF with ``pages`` blank pages (R-2.15)."""
    document = pdfium.PdfDocument.new()
    for _ in range(pages):
        document.new_page(width=PDF_BLANK_PAGE[0], height=PDF_BLANK_PAGE[1])
    document.save(str(path))
    document.close()
    return path


def _job(invoice_id: int) -> Job:
    """Build the extract job of invoice_id; the handler only uses its invoice id."""
    return Job(
        id=1,
        invoice_id=invoice_id,
        step=EXTRACT_STEP,
        attempts=0,
        crashes=0,
        lease_until=datetime.now(UTC),
    )


async def _invoice_with_file(
    pool: AsyncConnectionPool[AsyncConnection[Any]],
    path: Path,
    kind: AttachmentKind,
) -> tuple[int, str]:
    """Create a RECEIVED invoice with one file row of ``kind`` and return it with its profile."""
    profile_id = f"profile-{uuid4().hex}"
    data = await asyncio.to_thread(path.read_bytes)
    record = FileRecord(
        kind=kind,
        local_path=str(path),
        remote_ref=None,
        sha256=hashlib.sha256(data).hexdigest(),
        size=len(data),
    )
    async with pool.connection() as conn, conn.transaction():
        invoice_id = await create_invoice(conn, profile_id, "whatsapp")
        await add_file(conn, invoice_id, record)
    return invoice_id, profile_id


async def _invoice_with_photo(
    pool: AsyncConnectionPool[AsyncConnection[Any]],
    photo_path: Path,
) -> tuple[int, str]:
    """Create a RECEIVED invoice with one photo file row and return it with its profile."""
    return await _invoice_with_file(pool, photo_path, "photo")


def _media_with_pdf_cap(pdf_cap: int) -> MediaLimits:
    """Return the media limits with ``max_bytes.pdf`` set to ``pdf_cap`` (R-1.11)."""
    return MEDIA.model_copy(update={"max_bytes": MEDIA.max_bytes.model_copy(update={"pdf": pdf_cap})})


#: A routing and the flows each profile id may route to, which a buyer match reads (D213, D225).
BuyerMatch = tuple[Routing, Mapping[str, frozenset[str]]]


async def _run_handler(
    pool: AsyncConnectionPool[AsyncConnection[Any]],
    invoice_id: int,
    *,
    helper_timeout_s: float = HELPER_TIMEOUT_S,
    media: MediaLimits = MEDIA,
    helper_prefix: Sequence[str] = (),
    buyer_match: BuyerMatch | None = None,
) -> None:
    """Run the extract handler once for invoice_id."""
    routing, flows_by_profile = buyer_match or (_no_routing(), {})
    await make_extract_handler(
        pool,
        ExtractInputs(
            _config(helper_timeout_s=helper_timeout_s),
            media,
            RULES_PATH,
            frozenset({OWNER_RUC, WORK_RUC}),
            routing,
            OWNER_RUC,
            flows_by_profile,
            data_dir=None,
        ),
        _gap_context(),
        helper_prefix=helper_prefix,
    )(_job(invoice_id))


def _no_routing() -> Routing:
    """Return routing rules that name no buyer, for tests that match none (D213)."""
    return Routing(confirm_mode="auto", rules=[], unmatched="ask")


def _ocr_reading() -> Reading:
    """Return a valid reading with an OCR razón social the padrón can replace (R-2.5)."""
    reading = parse_qr_payload(VALID_PAYLOAD)
    assert reading is not None
    return replace(
        reading,
        fields={**reading.fields, "razon_social": Field(OCR_RAZON_SOCIAL, "ocr", FULL_CONFIDENCE)},
    )


def _partial_ocr_reading() -> Reading:
    """Return a QR-less OCR reading missing the invoice's date and total (D188)."""
    reading = parse_qr_payload(VALID_PAYLOAD)
    assert reading is not None
    return replace(
        reading,
        fields={
            name: replace(field, source="ocr")
            for name, field in reading.fields.items()
            if name not in {"fecha_emision", "total"}
        },
    )


async def _run_handler_with_reading(
    pool: AsyncConnectionPool[AsyncConnection[Any]],
    invoice_id: int,
    reading: Reading,
    monkeypatch: pytest.MonkeyPatch,
    buyer_match: BuyerMatch | None = None,
    passes: Sequence[Reading] = (),
) -> None:
    """Run the extract handler once with ``reading``, and ``passes``, as the helper's output (R-2.5)."""
    result = _HelperResult(
        reading=reading_to_json(reading),
        variant=None,
        decoder=None,
        ocr=True,
        error=None,
        passes=[reading_to_json(read) for read in passes],
    )

    async def _fake_run_extract_helper(*_args: Any, **_kwargs: Any) -> _HelperResult:
        return result

    monkeypatch.setattr(extract_module, "run_extract_helper", _fake_run_extract_helper)
    await _run_handler(pool, invoice_id, buyer_match=buyer_match)


async def _seed_padron_row(pool: AsyncConnectionPool[AsyncConnection[Any]], razon_social: str) -> None:
    """Seed the fake reading's issuer in the padrón with ``razon_social`` (R-2.5)."""
    async with pool.connection() as conn, conn.transaction():
        await conn.execute(
            "INSERT INTO padron (ruc, razon_social, estado, condicion) VALUES (%s, %s, %s, %s)",
            (int(SYNTHETIC_RUC), razon_social, "ACTIVO", "HABIDO"),
        )


#: The synthetic buyer a routing rule names, its padrón name and a near misread of its RUC (D213).
ROUTING_BUYER_RUC = "20000000044"
ROUTING_BUYER_NAME = "COMERCIAL ANDINA SAC"
MISREAD_BUYER_RUC = "20000000047"


#: The one flow ``_buyer_routing`` routes the buyer to; a profile must carry it to match (D225).
BUYER_FLOW = "work"


def _buyer_match(profile_id: str) -> BuyerMatch:
    """Return ``_buyer_routing`` and a ``profile_id`` carrying the flow that routes the buyer (D225)."""
    return _buyer_routing(), {profile_id: frozenset({BUYER_FLOW})}


def _buyer_routing() -> Routing:
    """Return routing rules that name ROUTING_BUYER_RUC and one non-RUC buyer (D213)."""
    return Routing(
        confirm_mode="auto",
        rules=[
            RoutingRule(id="BR-R02", when={"num_doc_adq": [ROUTING_BUYER_RUC, "12345678"]}, flow=BUYER_FLOW)
        ],
        unmatched="ask",
    )


def _reading_with_buyer_hints(buyer_name: str) -> Reading:
    """Return the fake OCR reading with an unchecked buyer RUC and a buyer name, no buyer (D213)."""
    reading = _ocr_reading()
    kept = {n: f for n, f in reading.fields.items() if n not in {"num_doc_adq", "tipo_doc_adq"}}
    hints = {
        UNCHECKED_BUYER_RUC: Field(MISREAD_BUYER_RUC, "ocr", 0.9),
        BUYER_NAME: Field(buyer_name, "ocr", 0.9),
        ISSUER_NAME: Field("ACME COMERCIAL SAC", "ocr", 0.9),
    }
    return replace(reading, fields={**kept, **hints})


async def _seed_buyer_padron_row(pool: AsyncConnectionPool[AsyncConnection[Any]]) -> None:
    """Seed the routing buyer in the padrón (D213)."""
    async with pool.connection() as conn, conn.transaction():
        await conn.execute(
            "INSERT INTO padron (ruc, razon_social, estado, condicion) VALUES (%s, %s, %s, %s)",
            (int(ROUTING_BUYER_RUC), ROUTING_BUYER_NAME, "ACTIVO", "HABIDO"),
        )


async def test_near_buyer_ruc_and_close_name_store_the_routing_ruc(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """D213: a near unchecked buyer RUC with a close name stores the routing RUC as an inferred buyer."""
    await _seed_buyer_padron_row(db_pool)
    invoice_id, profile_id = await _invoice_with_photo(db_pool, _write_blank_photo(tmp_path / f"buyer{PNG}"))

    await _run_handler_with_reading(
        db_pool,
        invoice_id,
        _reading_with_buyer_hints("COMERCIAL ANDINA S.A.C."),
        monkeypatch,
        _buyer_match(profile_id),
    )

    async with db_pool.connection() as conn:
        reading = await load_reading(conn, invoice_id)
    assert reading is not None
    buyer = reading.fields["num_doc_adq"]
    assert (buyer.value, buyer.source, buyer.flag) == (ROUTING_BUYER_RUC, "ocr", "inferred")
    assert UNCHECKED_BUYER_RUC not in reading.fields
    assert ISSUER_NAME not in reading.fields, "D216: the issuer name hint is never stored"


async def test_near_buyer_ruc_and_far_name_store_no_buyer(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """D213: a near unchecked buyer RUC with a far name stores no buyer."""
    await _seed_buyer_padron_row(db_pool)
    invoice_id, profile_id = await _invoice_with_photo(db_pool, _write_blank_photo(tmp_path / f"far{PNG}"))

    await _run_handler_with_reading(
        db_pool,
        invoice_id,
        _reading_with_buyer_hints("FERRETERIA LOS PINOS"),
        monkeypatch,
        _buyer_match(profile_id),
    )

    async with db_pool.connection() as conn:
        reading = await load_reading(conn, invoice_id)
    assert reading is not None
    assert "num_doc_adq" not in reading.fields
    assert BUYER_NAME not in reading.fields
    assert UNCHECKED_BUYER_RUC not in reading.fields


async def test_partial_reading_with_buyer_hints_stores_the_matched_buyer(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """D213: a BR-E01 reading is matched before it is saved, so the user's edit routes on the buyer."""
    await _seed_buyer_padron_row(db_pool)
    invoice_id, profile_id = await _invoice_with_photo(
        db_pool, _write_blank_photo(tmp_path / f"partial{PNG}")
    )
    reading = _reading_with_buyer_hints("COMERCIAL ANDINA S.A.C.")
    partial = replace(reading, fields={n: f for n, f in reading.fields.items() if n != "total"})

    await _run_handler_with_reading(db_pool, invoice_id, partial, monkeypatch, _buyer_match(profile_id))

    async with db_pool.connection() as conn:
        state = await _invoice_row(conn, invoice_id)
        stored = await load_reading(conn, invoice_id)
    assert state == ("EXTRACT_FAILED", "BR-E01")
    assert stored is not None
    assert stored.value("num_doc_adq") == ROUTING_BUYER_RUC
    assert BUYER_NAME not in stored.fields


async def _stored_buyer_after_run(
    pool: AsyncConnectionPool[AsyncConnection[Any]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    flows: frozenset[str],
) -> Field | None:
    """Run a near-misread buyer through a profile with ``flows`` and return the stored buyer (D225)."""
    await _seed_buyer_padron_row(pool)
    invoice_id, profile_id = await _invoice_with_photo(pool, _write_blank_photo(tmp_path / f"flows{PNG}"))
    await _run_handler_with_reading(
        pool,
        invoice_id,
        _reading_with_buyer_hints("COMERCIAL ANDINA S.A.C."),
        monkeypatch,
        (_buyer_routing(), {profile_id: flows}),
    )
    async with pool.connection() as conn:
        reading = await load_reading(conn, invoice_id)
    assert reading is not None
    return reading.fields.get("num_doc_adq")


async def test_buyer_of_a_flow_the_profile_lacks_is_not_matched(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """D225: a near buyer RUC that only another profile's flow routes stays as read, not inferred."""
    buyer = await _stored_buyer_after_run(db_pool, tmp_path, monkeypatch, frozenset({"other"}))
    assert buyer is None


async def test_buyer_of_a_flow_the_profile_has_is_matched(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """D225: the same reading on a profile whose flow routes the buyer is matched as before (D213)."""
    buyer = await _stored_buyer_after_run(db_pool, tmp_path, monkeypatch, frozenset({BUYER_FLOW}))
    assert buyer is not None
    assert (buyer.value, buyer.flag) == (ROUTING_BUYER_RUC, "inferred")


async def test_profile_with_no_flows_matches_no_buyer(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """D225: a profile with no flows matches no buyer."""
    buyer = await _stored_buyer_after_run(db_pool, tmp_path, monkeypatch, frozenset())
    assert buyer is None


def _record_text(record: logging.LogRecord) -> str:
    """Return the record's message and every attribute, extras included, as one string."""
    return " ".join([record.getMessage(), *(str(value) for value in vars(record).values())])


async def _invoice_row(conn: AsyncConnection[Any], invoice_id: int) -> tuple[str, str | None]:
    """Return ``(state, rule_id)`` of an invoice."""
    cur = await conn.execute("SELECT state, rule_id FROM invoices WHERE id = %s", (invoice_id,))
    row = await cur.fetchone()
    assert row is not None
    return str(row[0]), None if row[1] is None else str(row[1])


async def _job_count(conn: AsyncConnection[Any], invoice_id: int, step: str) -> int:
    """Return how many jobs of ``step`` the invoice has."""
    cur = await conn.execute(
        "SELECT count(*) FROM jobs WHERE invoice_id = %s AND step = %s",
        (invoice_id, step),
    )
    row = await cur.fetchone()
    assert row is not None
    return int(row[0])


async def _outbox_rows(conn: AsyncConnection[Any], profile_id: str, rule_id: str) -> list[str]:
    """Return the texts of the outbox rows for ``profile_id`` under ``rule_id``."""
    cur = await conn.execute(
        """
        SELECT payload_json->>'text'
        FROM outbox
        WHERE "to" = %s AND payload_json->>'rule_id' = %s
        """,
        (profile_id, rule_id),
    )
    return [str(text) for (text,) in await cur.fetchall()]


async def _outbox_buttons(
    conn: AsyncConnection[Any], profile_id: str, rule_id: str
) -> list[list[dict[str, str]]]:
    """Return the button lists of the outbox rows for ``profile_id`` under ``rule_id``."""
    cur = await conn.execute(
        """
        SELECT payload_json->'buttons'
        FROM outbox
        WHERE "to" = %s AND payload_json->>'rule_id' = %s
        ORDER BY id
        """,
        (profile_id, rule_id),
    )
    return [cast(list[dict[str, str]], buttons) for (buttons,) in await cur.fetchall()]


async def _clear_gaps(pool: AsyncConnectionPool[AsyncConnection[Any]]) -> None:
    """Start a gap test from no gaps, no invoice links and an empty outbox."""
    async with pool.connection() as conn, conn.transaction():
        await conn.execute("DELETE FROM invoice_gaps")
        await conn.execute("DELETE FROM gaps")
        await conn.execute("DELETE FROM outbox")


async def _gap_state(conn: AsyncConnection[Any], gap_fingerprint: str) -> tuple[int, datetime | None] | None:
    """Return a gap's count and raised_at, or None when it has no row."""
    cur = await conn.execute("SELECT count, raised_at FROM gaps WHERE fingerprint = %s", (gap_fingerprint,))
    row = await cur.fetchone()
    return None if row is None else (int(row[0]), row[1])


async def _gap_admin_rows(conn: AsyncConnection[Any]) -> int:
    """Return how many GAP_admin owner alerts the outbox holds."""
    cur = await conn.execute(
        "SELECT count(*) FROM outbox WHERE payload_json->>'rule_id' = %s", (RULE_GAP_ADMIN,)
    )
    row = await cur.fetchone()
    assert row is not None
    return int(row[0])


async def _unreadable_photo_with_issuer_ruc(
    pool: AsyncConnectionPool[AsyncConnection[Any]],
    tmp_path: Path,
    draw_text: Callable[[np.ndarray, Sequence[str]], None],
    name: str,
) -> int:
    """Create an invoice whose photo shows only the issuer RUC, so BR-E01 keeps the reading."""
    photo = _write_printed_photo((f"RUC {SYNTHETIC_RUC}",), tmp_path / f"{name}{PNG}", draw_text)
    invoice_id, _profile_id = await _invoice_with_photo(pool, photo)
    return invoice_id


async def test_valid_qr_photo_saves_the_reading_and_queues_routing(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-2.1, R-2.13, R-9.4: a valid QR photo ends in ROUTING with one route job and the reading saved."""
    invoice_id, profile_id = await _invoice_with_photo(
        db_pool, _write_qr_photo(VALID_PAYLOAD, tmp_path / f"invoice{PNG}")
    )

    await _run_handler(db_pool, invoice_id)

    async with db_pool.connection() as conn:
        state, rule_id = await _invoice_row(conn, invoice_id)
        reading = await load_reading(conn, invoice_id)
        route_jobs = await _job_count(conn, invoice_id, ROUTE_STEP)
        unreadable = await _outbox_rows(conn, profile_id, "BR-E01")
        flow_data = await load_flow_data(conn, invoice_id)

    assert (state, rule_id) == ("ROUTING", None)
    assert reading == parse_qr_payload(VALID_PAYLOAD)
    assert route_jobs == 1
    assert unreadable == []
    assert SENT_PDF_DIGITAL not in flow_data  # D261: a photo is never the digital document


def _write_prefix_script(tmp_path: Path) -> tuple[Path, Path, Path]:
    """Write a fake helper prefix that records its argv and stdin then runs the helper (D147, D158).

    Returns the script, the marker file it appends each argument to, and the file it copies
    stdin to before piping the same bytes on to the helper.
    """
    marker = tmp_path / "prefix-argv.txt"
    stdin_path = tmp_path / "prefix-stdin.bin"
    script = tmp_path / "sandbox-prefix.sh"
    script.write_text(
        f"#!/bin/sh\nprintf '%s\\n' \"$@\" >> {shlex.quote(str(marker))}\n"
        f'tee {shlex.quote(str(stdin_path))} | "$@"\n'
    )
    script.chmod(0o755)
    return script, marker, stdin_path


async def test_helper_argv_carries_the_configured_review_threshold_and_igv_rates() -> None:
    """D216: the helper command passes the configured threshold and rates after the rules path."""
    argv = helper_argv("photo", _config(), MEDIA, RULES_PATH)

    rules_at = argv.index(str(RULES_PATH))
    assert argv[rules_at + 1 : rules_at + 3] == ["0.8", "0.18,0.105,0.10"]


async def test_helper_prefix_wraps_the_extract_helper(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D147, D158: the prefix runs before the helper, which receives the photo bytes on stdin."""
    photo = _write_qr_photo(VALID_PAYLOAD, tmp_path / f"prefixed{PNG}")
    invoice_id, profile_id = await _invoice_with_photo(db_pool, photo)
    script, marker, stdin_path = _write_prefix_script(tmp_path)

    await _run_handler(db_pool, invoice_id, helper_prefix=(str(script),))

    async with db_pool.connection() as conn:
        state, rule_id = await _invoice_row(conn, invoice_id)
        reading = await load_reading(conn, invoice_id)
        route_jobs = await _job_count(conn, invoice_id, ROUTE_STEP)
        unreadable = await _outbox_rows(conn, profile_id, "BR-E01")

    assert (state, rule_id) == ("ROUTING", None)
    assert reading == parse_qr_payload(VALID_PAYLOAD)
    assert route_jobs == 1
    assert unreadable == []
    recorded = marker.read_text().splitlines()
    assert str(photo) not in recorded
    assert "-m" in recorded
    assert recorded[recorded.index("-m") + 1] == "invoicebot.extract"
    assert stdin_path.read_bytes() == photo.read_bytes()


async def test_text_only_photo_routes_with_ocr_fields(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
    tmp_path: Path,
    draw_text: Callable[[np.ndarray, Sequence[str]], None],
) -> None:
    """R-2.3: a photo printing the six required fields with no QR ends in ROUTING with OCR fields."""
    photo = _write_printed_photo(PRINTED_LINES, tmp_path / f"printed{PNG}", draw_text)
    invoice_id, _ = await _invoice_with_photo(db_pool, photo)

    await _run_handler(db_pool, invoice_id)

    async with db_pool.connection() as conn:
        state, rule_id = await _invoice_row(conn, invoice_id)
        reading = await load_reading(conn, invoice_id)

    assert (state, rule_id) == ("ROUTING", None)
    assert reading is not None
    assert reading.missing_required() == ()
    assert all(field.source == "ocr" for field in reading.fields.values())
    assert reading.value("ruc_emisor") == SYNTHETIC_RUC
    assert reading.value("fecha_emision") == PRINTED_DATE.isoformat()
    assert reading.value("total") == TOTAL


async def test_own_ruc_read_as_issuer_is_saved_as_the_buyer(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """D199: the work RUC read as issuer, with a store RUC as buyer, is saved as the buyer and routes."""
    invoice_id, _ = await _invoice_with_photo(db_pool, _write_blank_photo(tmp_path / f"swapped{PNG}"))
    read = _ocr_reading()
    swapped = replace(
        read,
        fields={
            **read.fields,
            "ruc_emisor": Field(WORK_RUC, "ocr", FULL_CONFIDENCE),
            "num_doc_adq": Field(SYNTHETIC_RUC, "ocr", FULL_CONFIDENCE),
        },
    )

    await _run_handler_with_reading(db_pool, invoice_id, swapped, monkeypatch)

    async with db_pool.connection() as conn:
        state, rule_id = await _invoice_row(conn, invoice_id)
        cur = await conn.execute("SELECT ruc_emisor, ruc_adq FROM invoices WHERE id = %s", (invoice_id,))
        row = await cur.fetchone()

    assert (state, rule_id) == ("ROUTING", None)
    assert row is not None
    assert (str(row[0]), row[1]) == (SYNTHETIC_RUC, WORK_RUC)


def _issuer_reading(source: Source, issuer: str, buyer: str | None, flag: Flag | None = None) -> Reading:
    """Return the fake reading as ``source`` read it, with the given issuer and buyer."""
    read = _ocr_reading()
    fields = {name: replace(field, source=source) for name, field in read.fields.items()}
    fields["ruc_emisor"] = Field(issuer, source, FULL_CONFIDENCE, flag)
    if buyer is None:
        del fields["num_doc_adq"], fields["tipo_doc_adq"]
    else:
        fields["num_doc_adq"] = Field(buyer, source, FULL_CONFIDENCE)
    return replace(read, fields=fields)


async def _stored_parties(
    pool: AsyncConnectionPool[AsyncConnection[Any]],
    tmp_path: Path,
    reading: Reading,
    monkeypatch: pytest.MonkeyPatch,
    passes: Sequence[Reading] = (),
) -> tuple[str, str | None, str, str | None, Reading]:
    """Run the handler on ``reading`` and return state, rule, both stored RUCs and the reading."""
    invoice_id, _ = await _invoice_with_photo(pool, _write_blank_photo(tmp_path / f"issue{PNG}"))
    await _run_handler_with_reading(pool, invoice_id, reading, monkeypatch, passes=passes)
    async with pool.connection() as conn:
        state, rule_id = await _invoice_row(conn, invoice_id)
        cur = await conn.execute("SELECT ruc_emisor, ruc_adq FROM invoices WHERE id = %s", (invoice_id,))
        row = await cur.fetchone()
        stored = await load_reading(conn, invoice_id)
    assert row is not None
    assert stored is not None
    return state, rule_id, str(row[0]), row[1], stored


@pytest.mark.parametrize(
    ("ocr", "qr"),
    [
        (None, _issuer_reading("qr", OWNER_RUC, SYNTHETIC_RUC)),
        (_issuer_reading("ocr", OWNER_RUC, SYNTHETIC_RUC), _issuer_reading("qr", OWNER_RUC, SYNTHETIC_RUC)),
        (None, _issuer_reading("qr", OWNER_RUC, None)),
    ],
    ids=["qr_another_buyer", "qr_and_ocr_agree", "qr_no_buyer"],
)
async def test_qr_naming_the_owner_as_issuer_is_cancelled_unswapped(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    ocr: Reading | None,
    qr: Reading,
) -> None:
    """BR-E12: a QR naming the owner as issuer ends CANCELLED, unswapped, and stores no hint."""
    state, rule_id, issuer, _, stored = await _stored_parties(db_pool, tmp_path, merge(ocr, qr), monkeypatch)

    assert (state, rule_id, issuer) == ("CANCELLED", "BR-E12", OWNER_RUC)
    assert stored.value("num_doc_adq") == qr.value("num_doc_adq")
    assert QR_ISSUER not in stored.fields


@pytest.mark.parametrize(
    ("ocr", "qr", "parties"),
    [
        (None, _issuer_reading("qr", OWNER_RUC, SYNTHETIC_RUC, "inferred"), (SYNTHETIC_RUC, OWNER_RUC)),
        (_issuer_reading("ocr", OWNER_RUC, SYNTHETIC_RUC), None, (SYNTHETIC_RUC, OWNER_RUC)),
        (None, _issuer_reading("qr", SYNTHETIC_RUC, OWNER_RUC), (SYNTHETIC_RUC, OWNER_RUC)),
        (None, _issuer_reading("qr", WORK_RUC, SYNTHETIC_RUC), (SYNTHETIC_RUC, WORK_RUC)),
    ],
    ids=["inferred_qr", "ocr_only", "store_issuer_our_buyer", "work_ruc_issuer"],
)
async def test_issuer_not_named_as_ours_by_a_trusted_qr_is_not_refused(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    ocr: Reading | None,
    qr: Reading | None,
    parties: tuple[str, str],
) -> None:
    """BR-E12, D199: an inferred QR, OCR alone, or a ``work.ruc`` issuer is handled as before."""
    state, rule_id, issuer, buyer, stored = await _stored_parties(
        db_pool, tmp_path, merge(ocr, qr), monkeypatch
    )

    assert (state, rule_id, issuer, buyer) == ("ROUTING", None, *parties)
    assert QR_ISSUER not in stored.fields


def _with_ocr_ruc(reading: Reading, name: str, ruc: str) -> Reading:
    """Return ``reading`` with ``ruc`` as ``name``, read by OCR below the review threshold."""
    return replace(reading, fields={**reading.fields, name: Field(ruc, "ocr", 0.74)})


CROSSED = _with_ocr_ruc(_issuer_reading("ocr", OWNER_RUC, SYNTHETIC_RUC), "ruc_emisor", OWNER_RUC)
STRAIGHT = _with_ocr_ruc(_issuer_reading("ocr", SYNTHETIC_RUC, OWNER_RUC), "num_doc_adq", OWNER_RUC)
OTHER_OWN = _with_ocr_ruc(STRAIGHT, "num_doc_adq", WORK_RUC)


@pytest.mark.parametrize(
    ("ocr", "passes", "confidence"),
    [(CROSSED, (CROSSED,), 1.0), (STRAIGHT, (STRAIGHT,), 1.0), (STRAIGHT, (STRAIGHT, OTHER_OWN), 0.74)],
    ids=["crossed", "straight", "another_own_ruc_read"],
)
async def test_own_buyer_on_a_qr_without_one_is_trusted_unless_a_pass_read_another_own_ruc(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    ocr: Reading,
    passes: tuple[Reading, ...],
    confidence: float,
) -> None:
    """BR-R04, D277: a QR naming only the issuer proves our own RUC, read at 0.74, is the buyer."""
    read = merge(ocr, _issuer_reading("qr", SYNTHETIC_RUC, None))

    state, rule_id, issuer, buyer, stored = await _stored_parties(
        db_pool, tmp_path, read, monkeypatch, passes=passes
    )

    assert (state, rule_id, issuer, buyer) == ("ROUTING", None, SYNTHETIC_RUC, OWNER_RUC)
    assert stored.fields["num_doc_adq"] == Field(OWNER_RUC, "ocr", confidence)


async def test_a_crossed_read_of_an_invoice_the_work_ruc_issued_is_in_doubt(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """BR-R04, D277: the QR names ``work.ruc`` as issuer, so taking it as the buyer is asked about."""
    crossed = _issuer_reading("ocr", SYNTHETIC_RUC, WORK_RUC)

    _, _, _, buyer, stored = await _stored_parties(
        db_pool, tmp_path, merge(crossed, _issuer_reading("qr", WORK_RUC, None)), monkeypatch
    )

    assert buyer == WORK_RUC
    assert stored.fields["num_doc_adq"].flag == "conflict"


async def test_own_ruc_read_as_issuer_on_a_partial_reading_counts_the_store(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """D199, BR-E06: a BR-E01 reading with the work RUC as issuer counts the gap on the store RUC."""
    await _clear_gaps(db_pool)
    invoice_id, _ = await _invoice_with_photo(db_pool, _write_blank_photo(tmp_path / f"swapped-partial{PNG}"))
    read = _partial_ocr_reading()
    swapped = replace(
        read,
        fields={
            **read.fields,
            "ruc_emisor": Field(WORK_RUC, "ocr", FULL_CONFIDENCE),
            "num_doc_adq": Field(SYNTHETIC_RUC, "ocr", FULL_CONFIDENCE),
        },
    )

    await _run_handler_with_reading(db_pool, invoice_id, swapped, monkeypatch)

    async with db_pool.connection() as conn:
        state = await _invoice_row(conn, invoice_id)
        store_gap = await _gap_state(conn, PARSER_MISS_FINGERPRINT)
        work_gap = await _gap_state(conn, fingerprint("PARSER_MISS", WORK_RUC))

    assert state == ("EXTRACT_FAILED", "BR-E01")
    assert store_gap is not None
    assert store_gap[0] == 1
    assert work_gap is None


async def test_own_ruc_read_as_issuer_with_no_buyer_becomes_the_buyer_and_asks_for_the_issuer(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """D222, BR-E01: our RUC read as issuer with no buyer is the buyer, and the issuer is asked for."""
    await _seed_padron_row(db_pool, PADRON_RAZON_SOCIAL)
    invoice_id, _ = await _invoice_with_photo(db_pool, _write_blank_photo(tmp_path / f"own-issuer{PNG}"))
    read = _ocr_reading()
    kept = {n: f for n, f in read.fields.items() if n not in {"ruc_emisor", "num_doc_adq", "tipo_doc_adq"}}
    own_issuer = replace(
        read,
        fields={
            **kept,
            "ruc_emisor": Field(WORK_RUC, "ocr", FULL_CONFIDENCE),
            ISSUER_NAME: Field(PADRON_RAZON_SOCIAL, "ocr", 0.9),
        },
    )

    await _run_handler_with_reading(db_pool, invoice_id, own_issuer, monkeypatch)

    async with db_pool.connection() as conn:
        state = await _invoice_row(conn, invoice_id)
        stored = await load_reading(conn, invoice_id)

    assert state == ("EXTRACT_FAILED", "BR-E01")
    assert stored is not None
    assert "ruc_emisor" not in stored.fields
    assert stored.missing_required() == ("ruc_emisor",)
    assert stored.value("num_doc_adq") == WORK_RUC
    assert stored.fields["num_doc_adq"].flag == "inferred"
    assert all(
        field.confidence != FULL_CONFIDENCE for name, field in stored.fields.items() if name == "ruc_emisor"
    )


async def test_seeded_padron_replaces_the_ocr_razon_social(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """R-2.5: a seeded padrón row replaces the OCR razón social with source ``padron``."""
    await _seed_padron_row(db_pool, PADRON_RAZON_SOCIAL)
    invoice_id, _ = await _invoice_with_photo(db_pool, _write_blank_photo(tmp_path / f"padron{PNG}"))

    await _run_handler_with_reading(db_pool, invoice_id, _ocr_reading(), monkeypatch)

    async with db_pool.connection() as conn:
        reading = await load_reading(conn, invoice_id)

    assert reading is not None
    razon_social = reading.fields["razon_social"]
    assert (razon_social.value, razon_social.source, razon_social.confidence) == (
        PADRON_RAZON_SOCIAL,
        "padron",
        FULL_CONFIDENCE,
    )


async def test_empty_padron_keeps_the_ocr_razon_social(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """R-2.5: an empty padrón keeps the OCR razón social as the fallback."""
    invoice_id, _ = await _invoice_with_photo(db_pool, _write_blank_photo(tmp_path / f"no-padron{PNG}"))

    await _run_handler_with_reading(db_pool, invoice_id, _ocr_reading(), monkeypatch)

    async with db_pool.connection() as conn:
        reading = await load_reading(conn, invoice_id)

    assert reading is not None
    razon_social = reading.fields["razon_social"]
    assert (razon_social.value, razon_social.source) == (OCR_RAZON_SOCIAL, "ocr")


async def test_extraction_logs_carry_no_razon_social(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """R-9.16: the extraction log lines carry neither the OCR nor the padrón razón social."""
    caplog.set_level(logging.DEBUG)
    await _seed_padron_row(db_pool, PADRON_RAZON_SOCIAL)
    invoice_id, _ = await _invoice_with_photo(db_pool, _write_blank_photo(tmp_path / f"secret{PNG}"))

    await _run_handler_with_reading(db_pool, invoice_id, _ocr_reading(), monkeypatch)

    assert any(getattr(record, "step", None) == EXTRACT_STEP for record in caplog.records)
    leaks = [
        (record.name, value)
        for record in caplog.records
        for value in (PADRON_RAZON_SOCIAL, OCR_RAZON_SOCIAL)
        if value in _record_text(record)
    ]
    assert leaks == []


def _with_issuer_flag(reading: Reading, flag: Flag | None, ruc: str = SYNTHETIC_RUC) -> Reading:
    """Return ``reading`` whose issuer RUC is ``ruc`` carrying ``flag`` (D212)."""
    issuer = Field(ruc, "ocr", FULL_CONFIDENCE, flag)
    return replace(reading, fields={**reading.fields, "ruc_emisor": issuer})


async def test_inferred_issuer_in_the_padron_routes_on_with_its_razon_social(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """D212, R-2.4: a repaired issuer RUC the padrón holds keeps its flag and gets the padrón name."""
    await _seed_padron_row(db_pool, PADRON_RAZON_SOCIAL)
    invoice_id, _ = await _invoice_with_photo(db_pool, _write_blank_photo(tmp_path / f"known{PNG}"))

    await _run_handler_with_reading(
        db_pool, invoice_id, _with_issuer_flag(_ocr_reading(), "inferred"), monkeypatch
    )

    async with db_pool.connection() as conn:
        state, _ = await _invoice_row(conn, invoice_id)
        reading = await load_reading(conn, invoice_id)

    assert state == "ROUTING"
    assert reading is not None
    assert reading.fields["ruc_emisor"].flag == "inferred"
    assert reading.fields["razon_social"].value == PADRON_RAZON_SOCIAL


async def test_inferred_issuer_missing_from_the_padron_is_dropped_to_br_e01(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """D212, BR-E01: a repaired issuer RUC the padrón lacks leaves the reading and is listed missing."""
    invoice_id, profile_id = await _invoice_with_photo(
        db_pool, _write_blank_photo(tmp_path / f"unknown{PNG}")
    )

    await _run_handler_with_reading(
        db_pool, invoice_id, _with_issuer_flag(_ocr_reading(), "inferred"), monkeypatch
    )

    async with db_pool.connection() as conn:
        state, rule_id = await _invoice_row(conn, invoice_id)
        stored = await load_reading(conn, invoice_id)
        messages = await _outbox_rows(conn, profile_id, "BR-E01")

    assert (state, rule_id) == ("EXTRACT_FAILED", "BR-E01")
    assert stored is not None
    assert "ruc_emisor" not in stored.fields
    assert stored.missing_required() == ("ruc_emisor",)
    assert messages == [unreadable_text(invoice_id, stored)]
    read_part, missing_part = messages[0].split("❓ Falta: ")
    assert missing_part.startswith("RUC del emisor")
    assert "RUC del emisor" not in read_part


async def test_unflagged_issuer_missing_from_the_padron_still_routes_on(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """D212: an issuer RUC read as printed is kept whether or not the padrón holds it."""
    invoice_id, _ = await _invoice_with_photo(db_pool, _write_blank_photo(tmp_path / f"printed{PNG}"))

    await _run_handler_with_reading(db_pool, invoice_id, _ocr_reading(), monkeypatch)

    async with db_pool.connection() as conn:
        state, _ = await _invoice_row(conn, invoice_id)

    assert state == "ROUTING"


async def test_qr_and_printed_text_confirm_each_other(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
    tmp_path: Path,
    draw_text: Callable[[np.ndarray, Sequence[str]], None],
) -> None:
    """D81: a QR and the same values printed store the required fields at confidence 1.0."""
    photo = _write_printed_photo(
        PRINTED_LINES, tmp_path / f"confirmed{PNG}", draw_text, qr_payload=CONFIRMING_PAYLOAD
    )
    invoice_id, _ = await _invoice_with_photo(db_pool, photo)

    await _run_handler(db_pool, invoice_id)

    async with db_pool.connection() as conn:
        state, rule_id = await _invoice_row(conn, invoice_id)
        reading = await load_reading(conn, invoice_id)

    assert (state, rule_id) == ("ROUTING", None)
    assert reading is not None
    assert reading.missing_required() == ()
    assert all(reading.fields[name].confidence == FULL_CONFIDENCE for name in REQUIRED)
    assert all(reading.fields[name].flag is None for name in REQUIRED)


async def test_printed_total_disagreeing_with_matching_qr_takes_qr_total(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
    tmp_path: Path,
    draw_text: Callable[[np.ndarray, Sequence[str]], None],
) -> None:
    """D210: a printed total disagreeing with a QR that matches on RUC and date routes with the QR total."""
    lines = (*PRINTED_LINES[:-1], f"IMPORTE TOTAL S/ {CONFLICT_TOTAL}")
    photo = _write_printed_photo(lines, tmp_path / f"conflict{PNG}", draw_text, qr_payload=CONFIRMING_PAYLOAD)
    invoice_id, _ = await _invoice_with_photo(db_pool, photo)

    await _run_handler(db_pool, invoice_id)

    async with db_pool.connection() as conn:
        state, rule_id = await _invoice_row(conn, invoice_id)
        reading = await load_reading(conn, invoice_id)

    assert (state, rule_id) == ("ROUTING", None)
    assert reading is not None
    total = reading.fields["total"]
    assert (total.value, total.source, total.flag) == (TOTAL, "qr", None)


async def test_blank_photo_fails_with_br_e01(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """BR-E01: a photo with no QR ends in EXTRACT_FAILED with one BR-E01 outbox row."""
    invoice_id, profile_id = await _invoice_with_photo(db_pool, _write_blank_photo(tmp_path / f"blank{PNG}"))

    await _run_handler(db_pool, invoice_id)

    async with db_pool.connection() as conn:
        state, rule_id = await _invoice_row(conn, invoice_id)
        route_jobs = await _job_count(conn, invoice_id, ROUTE_STEP)
        messages = await _outbox_rows(conn, profile_id, "BR-E01")
        buttons = await _outbox_buttons(conn, profile_id, "BR-E01")

    assert (state, rule_id) == ("EXTRACT_FAILED", "BR-E01")
    assert route_jobs == 0
    assert len(messages) == 1
    assert "No pude leer este comprobante" in messages[0]
    assert buttons == [
        [
            {"id": button_id(invoice_id, "edit"), "title": BUTTON_EDIT},
            {"id": button_id(invoice_id, "cancel"), "title": BUTTON_CANCEL},
        ]
    ]


async def test_partial_reading_sends_br_e01_naming_the_fields(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """D188, BR-E01: a partial reading sends the text naming the fields read and missing, with buttons."""
    invoice_id, profile_id = await _invoice_with_photo(
        db_pool, _write_blank_photo(tmp_path / f"partial{PNG}")
    )

    await _run_handler_with_reading(db_pool, invoice_id, _partial_ocr_reading(), monkeypatch)

    async with db_pool.connection() as conn:
        state, rule_id = await _invoice_row(conn, invoice_id)
        messages = await _outbox_rows(conn, profile_id, "BR-E01")
        buttons = await _outbox_buttons(conn, profile_id, "BR-E01")

    assert (state, rule_id) == ("EXTRACT_FAILED", "BR-E01")
    assert len(messages) == 1
    assert f"Leí parte del comprobante #{invoice_id}" in messages[0]
    assert "✅ Leído: " in messages[0]
    assert "❓ Falta: fecha, total" in messages[0]
    assert "fecha=dd/mm/aaaa" in messages[0]
    assert "total=…" in messages[0]
    assert buttons == [
        [
            {"id": button_id(invoice_id, "edit"), "title": BUTTON_EDIT},
            {"id": button_id(invoice_id, "cancel"), "title": BUTTON_CANCEL},
        ]
    ]


def _partial_with_numero(source: Source, confidence: float) -> Reading:
    """Return :func:`_partial_ocr_reading` with ``numero`` read from ``source`` at ``confidence`` (D212)."""
    reading = _partial_ocr_reading()
    numero = replace(reading.fields["numero"], source=source, confidence=confidence)
    return replace(reading, fields={**reading.fields, "numero": numero})


async def _br_e01_text(
    pool: AsyncConnectionPool[AsyncConnection[Any]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    reading: Reading,
) -> str:
    """Run the handler on ``reading`` and return the one BR-E01 text it queued (D212)."""
    invoice_id, profile_id = await _invoice_with_photo(pool, _write_blank_photo(tmp_path / f"doubt{PNG}"))
    await _run_handler_with_reading(pool, invoice_id, reading, monkeypatch)
    async with pool.connection() as conn:
        messages = await _outbox_rows(conn, profile_id, "BR-E01")
    assert len(messages) == 1
    return messages[0]


async def test_partial_reading_names_a_low_confidence_printed_field_as_doubtful(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """D212, BR-E01: a número read by OCR at 0.18 is on the doubtful line, not on the read line."""
    text = await _br_e01_text(db_pool, tmp_path, monkeypatch, _partial_with_numero("ocr", 0.18))

    read_line = next(line for line in text.splitlines() if line.startswith("✅ Leído: "))
    assert "⚠️ Dudoso (revísalo): número " in text
    assert "número" not in read_line
    assert "serie" in read_line


async def test_partial_reading_with_every_field_above_the_threshold_has_no_doubtful_line(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """D212, BR-E01: fields read at or above the threshold keep today's text, read line then missing line."""
    text = await _br_e01_text(db_pool, tmp_path, monkeypatch, _partial_with_numero("ocr", 0.8))

    lines = text.splitlines()
    read_at = next(index for index, line in enumerate(lines) if line.startswith("✅ Leído: "))
    assert "Dudoso" not in text
    assert "número" in lines[read_at]
    assert lines[read_at + 1] == "❓ Falta: fecha, total"


@pytest.mark.parametrize("confidence", [1.0, 0.5])
async def test_partial_reading_never_doubts_a_qr_field(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    confidence: float,
) -> None:
    """D212, BR-E01: a field from the QR is never doubtful, at 1.0 or below the threshold."""
    text = await _br_e01_text(db_pool, tmp_path, monkeypatch, _partial_with_numero("qr", confidence))

    assert "Dudoso" not in text


async def test_partial_reading_is_stored_for_the_answers(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """D188, BR-E01: the partial reading is saved, so [Editar] and an answer build on what was read."""
    invoice_id, profile_id = await _invoice_with_photo(db_pool, _write_blank_photo(tmp_path / f"stored{PNG}"))

    await _run_handler_with_reading(db_pool, invoice_id, _partial_ocr_reading(), monkeypatch)

    async with db_pool.connection() as conn:
        stored = await load_reading(conn, invoice_id)
        messages = await _outbox_rows(conn, profile_id, "BR-E01")

    assert stored is not None
    assert stored.missing_required() == ("fecha_emision", "total")
    assert messages == [unreadable_text(invoice_id, stored)]


async def test_two_unreadable_photos_raise_parser_miss_on_the_second(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
    tmp_path: Path,
    draw_text: Callable[[np.ndarray, Sequence[str]], None],
) -> None:
    """BR-E06: two BR-E01 photos from one issuer count the gap, and the second raises it.

    PARSER_MISS is a digest kind, so neither photo queues a GAP_admin owner alert.
    """
    await _clear_gaps(db_pool)
    first = await _unreadable_photo_with_issuer_ruc(db_pool, tmp_path, draw_text, "parser-miss-1")

    await _run_handler(db_pool, first)

    async with db_pool.connection() as conn:
        after_first = await _gap_state(conn, PARSER_MISS_FINGERPRINT)
        alerts_after_first = await _gap_admin_rows(conn)
        first_state = await _invoice_row(conn, first)

    assert after_first is not None
    assert (after_first[0], after_first[1]) == (1, None)
    assert alerts_after_first == 0
    assert first_state == ("EXTRACT_FAILED", "BR-E01")

    second = await _unreadable_photo_with_issuer_ruc(db_pool, tmp_path, draw_text, "parser-miss-2")

    await _run_handler(db_pool, second)

    async with db_pool.connection() as conn:
        after_second = await _gap_state(conn, PARSER_MISS_FINGERPRINT)
        alerts_after_second = await _gap_admin_rows(conn)
        second_state = await _invoice_row(conn, second)

    assert after_second is not None
    assert after_second[0] == 2
    assert after_second[1] is not None
    assert alerts_after_second == 0
    assert second_state == ("EXTRACT_FAILED", "BR-E01")


async def test_one_unreadable_photo_raises_no_parser_miss_gap(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
    tmp_path: Path,
    draw_text: Callable[[np.ndarray, Sequence[str]], None],
) -> None:
    """BR-E06: one BR-E01 photo counts the gap but raises it and alerts nobody."""
    await _clear_gaps(db_pool)
    invoice_id = await _unreadable_photo_with_issuer_ruc(db_pool, tmp_path, draw_text, "parser-miss-one")

    await _run_handler(db_pool, invoice_id)

    async with db_pool.connection() as conn:
        gap = await _gap_state(conn, PARSER_MISS_FINGERPRINT)
        alerts = await _gap_admin_rows(conn)

    assert gap is not None
    assert (gap[0], gap[1]) == (1, None)
    assert alerts == 0


async def test_unreadable_photo_without_a_ruc_adds_no_parser_miss_gap(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """BR-E06: a BR-E01 photo that shows no issuer RUC adds no gap row and alerts nobody."""
    await _clear_gaps(db_pool)
    invoice_id, _profile_id = await _invoice_with_photo(
        db_pool, _write_blank_photo(tmp_path / f"parser-miss-no-ruc{PNG}")
    )

    await _run_handler(db_pool, invoice_id)

    async with db_pool.connection() as conn:
        gap = await _gap_state(conn, PARSER_MISS_FINGERPRINT)
        alerts = await _gap_admin_rows(conn)
        state = await _invoice_row(conn, invoice_id)

    assert gap is None
    assert alerts == 0
    assert state == ("EXTRACT_FAILED", "BR-E01")


async def test_bad_issuer_check_digit_fails_with_br_e02(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """BR-E02: a QR whose issuer RUC has a bad check digit ends in EXTRACT_FAILED with BR-E02."""
    assert not is_valid_ruc(BAD_CHECK_DIGIT_RUC)
    invoice_id, profile_id = await _invoice_with_photo(
        db_pool, _write_qr_photo(BAD_RUC_PAYLOAD, tmp_path / f"bad-ruc{PNG}")
    )

    await _run_handler(db_pool, invoice_id)

    async with db_pool.connection() as conn:
        state, rule_id = await _invoice_row(conn, invoice_id)
        route_jobs = await _job_count(conn, invoice_id, ROUTE_STEP)
        messages = await _outbox_rows(conn, profile_id, "BR-E02")

    assert (state, rule_id) == ("EXTRACT_FAILED", "BR-E02")
    assert route_jobs == 0
    assert len(messages) == 1
    assert BAD_CHECK_DIGIT_RUC in messages[0]


async def test_unsupported_tipo_cancels_with_br_e05(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """BR-E05: a QR whose tipo is outside supported_tipos ends in CANCELLED with BR-E05."""
    invoice_id, profile_id = await _invoice_with_photo(
        db_pool, _write_qr_photo(UNSUPPORTED_TIPO_PAYLOAD, tmp_path / f"tipo{PNG}")
    )

    await _run_handler(db_pool, invoice_id)

    async with db_pool.connection() as conn:
        state, rule_id = await _invoice_row(conn, invoice_id)
        route_jobs = await _job_count(conn, invoice_id, ROUTE_STEP)
        messages = await _outbox_rows(conn, profile_id, "BR-E05")

    assert (state, rule_id) == ("CANCELLED", "BR-E05")
    assert route_jobs == 0
    assert len(messages) == 1
    assert "Solo proceso facturas y boletas electrónicas" in messages[0]


async def test_missing_file_raises_so_the_queue_retries(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-9.4: a photo path that is not on disk raises, leaving the invoice for a retry."""
    missing = tmp_path / "gone.png"
    invoice_id, _ = await _invoice_with_photo(db_pool, _write_blank_photo(tmp_path / f"real{PNG}"))
    async with db_pool.connection() as conn, conn.transaction():
        await conn.execute(
            "UPDATE files SET local_path = %s WHERE invoice_id = %s",
            (str(missing), invoice_id),
        )

    with pytest.raises(RuntimeError):
        await _run_handler(db_pool, invoice_id)

    async with db_pool.connection() as conn:
        state, rule_id = await _invoice_row(conn, invoice_id)
        route_jobs = await _job_count(conn, invoice_id, ROUTE_STEP)

    assert (state, rule_id) == ("EXTRACTING", None)
    assert route_jobs == 0


async def test_file_over_the_media_cap_raises_unread_so_the_queue_retries(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-1.11: a photo larger than the image cap is refused before it is read or sent to the helper."""
    photo = _write_blank_photo(tmp_path / f"big{PNG}")
    invoice_id, _ = await _invoice_with_photo(db_pool, photo)
    tiny = MEDIA.model_copy(update={"max_bytes": MEDIA.max_bytes.model_copy(update={"image": 1})})

    with pytest.raises(RuntimeError, match="exceeds the media cap"):
        await _run_handler(db_pool, invoice_id, media=tiny)

    async with db_pool.connection() as conn:
        state, rule_id = await _invoice_row(conn, invoice_id)
    assert (state, rule_id) == ("EXTRACTING", None)


async def test_helper_timeout_is_killed_and_fails_with_br_e01(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """BR-E01: a helper that outlives helper_timeout_s is killed and the invoice fails with BR-E01."""
    invoice_id, profile_id = await _invoice_with_photo(
        db_pool, _write_qr_photo(VALID_PAYLOAD, tmp_path / f"slow{PNG}")
    )

    await _run_handler(db_pool, invoice_id, helper_timeout_s=EXPIRED_TIMEOUT_S)

    async with db_pool.connection() as conn:
        state, rule_id = await _invoice_row(conn, invoice_id)
        route_jobs = await _job_count(conn, invoice_id, ROUTE_STEP)
        messages = await _outbox_rows(conn, profile_id, "BR-E01")

    assert (state, rule_id) == ("EXTRACT_FAILED", "BR-E01")
    assert route_jobs == 0
    assert len(messages) == 1


async def test_second_run_on_a_routed_invoice_changes_nothing(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-9.4: running the handler twice on a routed invoice adds no job and keeps the state."""
    invoice_id, profile_id = await _invoice_with_photo(
        db_pool, _write_qr_photo(VALID_PAYLOAD, tmp_path / f"twice{PNG}")
    )
    await _run_handler(db_pool, invoice_id)

    await _run_handler(db_pool, invoice_id)

    async with db_pool.connection() as conn:
        state, rule_id = await _invoice_row(conn, invoice_id)
        reading = await load_reading(conn, invoice_id)
        route_jobs = await _job_count(conn, invoice_id, ROUTE_STEP)

    assert (state, rule_id) == ("ROUTING", None)
    assert reading == parse_qr_payload(VALID_PAYLOAD)
    assert route_jobs == 1
    assert await _outbox_count(db_pool, profile_id) == 0


async def _outbox_count(pool: AsyncConnectionPool[AsyncConnection[Any]], profile_id: str) -> int:
    """Return how many outbox rows the profile has."""
    async with pool.connection() as conn:
        cur = await conn.execute('SELECT count(*) FROM outbox WHERE "to" = %s', (profile_id,))
        row = await cur.fetchone()
    assert row is not None
    return int(row[0])


async def test_unreadable_pdf_fails_with_br_e01_without_raising(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-2.15, BR-E01: an invoice whose PDF is not readable ends in EXTRACT_FAILED with BR-E01."""
    profile_id = f"profile-{uuid4().hex}"
    pdf_path = tmp_path / "invoice.pdf"
    data = b"%PDF-1.4 synthetic"
    pdf_path.write_bytes(data)
    record = FileRecord(
        kind="pdf",
        local_path=str(pdf_path),
        remote_ref=None,
        sha256=hashlib.sha256(data).hexdigest(),
        size=len(data),
    )
    async with db_pool.connection() as conn, conn.transaction():
        invoice_id = await create_invoice(conn, profile_id, "whatsapp")
        await add_file(conn, invoice_id, record)

    await _run_handler(db_pool, invoice_id)

    async with db_pool.connection() as conn:
        state, rule_id = await _invoice_row(conn, invoice_id)
        route_jobs = await _job_count(conn, invoice_id, ROUTE_STEP)
        messages = await _outbox_rows(conn, profile_id, "BR-E01")

    assert (state, rule_id) == ("EXTRACT_FAILED", "BR-E01")
    assert route_jobs == 0
    assert len(messages) == 1
    assert "No pude leer este comprobante" in messages[0]


async def test_text_pdf_is_read_and_routes(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-2.15: a text PDF ends in ROUTING with a reading taken from its text layer."""
    invoice_id, _ = await _invoice_with_file(db_pool, _write_text_pdf(tmp_path / "invoice.pdf"), "pdf")

    await _run_handler(db_pool, invoice_id)

    async with db_pool.connection() as conn:
        state, rule_id = await _invoice_row(conn, invoice_id)
        reading = await load_reading(conn, invoice_id)
        route_jobs = await _job_count(conn, invoice_id, ROUTE_STEP)
        flow_data = await load_flow_data(conn, invoice_id)

    assert (state, rule_id) == ("ROUTING", None)
    assert route_jobs == 1
    assert reading is not None
    assert reading.missing_required() == ()
    assert reading.value("ruc_emisor") == SYNTHETIC_RUC
    assert reading.value("serie") == SERIE
    assert reading.value("numero") == NUMERO
    assert reading.value("fecha_emision") == PRINTED_DATE.isoformat()
    assert reading.value("total") == TOTAL
    assert reading.fields["ruc_emisor"].source == "pdf"
    assert flow_data[SENT_PDF_DIGITAL] is True  # D261: read from the text layer, no OCR


async def test_pdf_over_the_page_cap_cancels_with_br_e07(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-2.15: a PDF over max_pdf_pages ends CANCELLED with BR-E07 naming the page cap."""
    pdf = _write_blank_pdf(tmp_path / "long.pdf", MEDIA.max_pdf_pages + 1)
    invoice_id, profile_id = await _invoice_with_file(db_pool, pdf, "pdf")

    await _run_handler(db_pool, invoice_id)

    async with db_pool.connection() as conn:
        state, rule_id = await _invoice_row(conn, invoice_id)
        route_jobs = await _job_count(conn, invoice_id, ROUTE_STEP)
        messages = await _outbox_rows(conn, profile_id, "BR-E07")

    assert (state, rule_id) == ("CANCELLED", "BR-E07")
    assert route_jobs == 0
    assert len(messages) == 1
    assert f"tiene más de {MEDIA.max_pdf_pages} páginas" in messages[0]


async def test_cancel_between_read_and_extracting_wins(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """D95, D96: a /cancelar committed after the handler read the invoice stops it before the helper."""
    invoice_id, _ = await _invoice_with_photo(
        db_pool, _write_qr_photo(VALID_PAYLOAD, tmp_path / f"race{PNG}")
    )
    real_get_file_path = extract_module.get_file_path
    helper_calls: list[tuple[Any, ...]] = []

    async def _get_file_path_then_cancel(conn: AsyncConnection[Any], *args: Any) -> Path | None:
        path = await real_get_file_path(conn, *args)
        async with db_pool.connection() as other, other.transaction():
            await other.execute("UPDATE invoices SET state = 'CANCELLED' WHERE id = %s", (invoice_id,))
        return path

    async def _no_exec(*args: Any, **_kwargs: Any) -> asyncio.subprocess.Process:
        helper_calls.append(args)
        raise AssertionError("the helper must not run")

    monkeypatch.setattr(extract_module, "get_file_path", _get_file_path_then_cancel)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", _no_exec)
    await _run_handler(db_pool, invoice_id)

    async with db_pool.connection() as conn:
        state, _rule_id = await _invoice_row(conn, invoice_id)
        route_jobs = await _job_count(conn, invoice_id, ROUTE_STEP)

    assert state == "CANCELLED"
    assert route_jobs == 0
    assert helper_calls == []


async def test_cancelling_the_handler_leaves_no_helper_process(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """R-9.2: cancelling the handler while the helper runs kills and reaps the helper."""
    invoice_id, _ = await _invoice_with_photo(db_pool, _write_blank_photo(tmp_path / f"cancel{PNG}"))
    started = asyncio.Event()
    children: list[asyncio.subprocess.Process] = []
    real_exec = asyncio.create_subprocess_exec

    async def _slow_exec(*_args: Any, **kwargs: Any) -> asyncio.subprocess.Process:
        child = await real_exec(
            sys.executable,
            "-c",
            SLOW_HELPER_SCRIPT,
            stdin=kwargs.get("stdin", asyncio.subprocess.DEVNULL),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            start_new_session=kwargs.get("start_new_session", False),
        )
        children.append(child)
        started.set()
        return child

    monkeypatch.setattr(asyncio, "create_subprocess_exec", _slow_exec)
    task = asyncio.create_task(_run_handler(db_pool, invoice_id))
    try:
        await asyncio.wait_for(started.wait(), timeout=CHILD_START_TIMEOUT_S)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    assert [child.returncode for child in children] == [SIGKILL_EXIT_CODE]
    with pytest.raises(ProcessLookupError):
        os.kill(children[0].pid, 0)


async def test_timeout_kills_a_helper_and_the_child_it_started(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """R-9.2: a helper that started a child is killed on timeout and the child is gone too."""
    invoice_id, _ = await _invoice_with_photo(db_pool, _write_blank_photo(tmp_path / f"tree{PNG}"))
    pid_file = tmp_path / "grandchild.pid"
    real_exec = asyncio.create_subprocess_exec

    async def _tree_exec(*_args: Any, **kwargs: Any) -> asyncio.subprocess.Process:
        return await real_exec(
            sys.executable,
            "-c",
            TREE_HELPER_SCRIPT,
            str(pid_file),
            stdin=kwargs.get("stdin", asyncio.subprocess.DEVNULL),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            start_new_session=kwargs.get("start_new_session", False),
        )

    monkeypatch.setattr(asyncio, "create_subprocess_exec", _tree_exec)
    grandchild_pid: int | None = None
    try:
        await _run_handler(db_pool, invoice_id, helper_timeout_s=TREE_TIMEOUT_S)
        assert pid_file.exists()
        grandchild_pid = int(pid_file.read_text())
        loop = asyncio.get_running_loop()
        deadline = loop.time() + GRANDCHILD_GONE_TIMEOUT_S
        while True:
            try:
                os.kill(grandchild_pid, 0)
            except ProcessLookupError:
                break
            if loop.time() >= deadline:
                pytest.fail(f"grandchild {grandchild_pid} outlived the helper")
            await asyncio.sleep(GRANDCHILD_POLL_S)
    finally:
        if grandchild_pid is not None:
            with contextlib.suppress(ProcessLookupError):
                os.kill(grandchild_pid, signal.SIGKILL)


async def test_helper_output_over_the_cap_raises_so_the_queue_retries(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """R-9.2: a helper over the cap raises RuntimeError and leaves the invoice for a retry."""
    invoice_id, _ = await _invoice_with_photo(db_pool, _write_blank_photo(tmp_path / f"oversized{PNG}"))
    real_exec = asyncio.create_subprocess_exec

    async def _oversized_exec(*_args: Any, **kwargs: Any) -> asyncio.subprocess.Process:
        return await real_exec(
            sys.executable,
            "-c",
            OVERSIZED_HELPER_SCRIPT,
            stdin=kwargs.get("stdin", asyncio.subprocess.DEVNULL),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            start_new_session=kwargs.get("start_new_session", False),
        )

    monkeypatch.setattr(asyncio, "create_subprocess_exec", _oversized_exec)

    with pytest.raises(RuntimeError, match="output exceeds the cap"):
        await _run_handler(db_pool, invoice_id)

    async with db_pool.connection() as conn:
        state, rule_id = await _invoice_row(conn, invoice_id)
        route_jobs = await _job_count(conn, invoice_id, ROUTE_STEP)

    assert (state, rule_id) == ("EXTRACTING", None)
    assert route_jobs == 0


async def test_malformed_helper_output_drops_the_pydantic_cause() -> None:
    """R-9.16: malformed output raises RuntimeError without the pydantic text that quotes values."""
    with pytest.raises(RuntimeError, match="malformed JSON") as caught:
        _parse_result(b'{"reading": {"fields": {"ruc_emisor": {"value": "20000000001"}}}}')

    assert caught.value.__cause__ is None
    assert caught.value.__suppress_context__ is True


async def test_extract_helper_env_keeps_import_address_space_independent_of_cores() -> None:
    """R-9.1: under its env the helper loads in under 1 GiB, so many cores cannot pass its 3 GiB cap."""
    media = load_config(EXAMPLE_CONFIG).limits.media
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-P",
        "-c",
        HELPER_IMPORT_VMSIZE_SCRIPT,
        env=extract_helper_env(media),
        stdout=asyncio.subprocess.PIPE,
    )
    async with asyncio.timeout(60):
        stdout, _ = await process.communicate()

    assert process.returncode == 0
    assert int(stdout) < HELPER_IMPORT_MAX_KIB


async def _run_keeping(
    pool: AsyncConnectionPool[AsyncConnection[Any]], invoice_id: int, data_dir: Path
) -> None:
    """Run the extract handler once, keeping the read's record under ``data_dir`` (R-2.16)."""
    await make_extract_handler(
        pool,
        ExtractInputs(
            _config(helper_timeout_s=HELPER_TIMEOUT_S),
            MEDIA,
            RULES_PATH,
            frozenset({WORK_RUC}),
            _no_routing(),
            OWNER_RUC,
            {},
            data_dir=data_dir,
        ),
        _gap_context(),
        helper_prefix=(),
    )(_job(invoice_id))


def _record_path(data_dir: Path, invoice_id: int) -> Path:
    return data_dir / "learning" / str(invoice_id) / "record.json"


async def test_learning_record_is_kept_for_a_photo_that_reads_well(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-2.16: a photo that reads well leaves record.json with passes, variant, decoder and ms."""
    photo = _write_qr_photo(VALID_PAYLOAD, tmp_path / f"good{PNG}")
    invoice_id, _ = await _invoice_with_photo(db_pool, photo)

    await _run_keeping(db_pool, invoice_id, tmp_path)

    path = _record_path(tmp_path, invoice_id)
    record = json.loads(path.read_text())
    assert {"passes", "variant", "decoder", "ms"} <= record.keys()
    assert record["decoder"] is not None
    assert path.stat().st_mode & 0o777 == 0o600
    async with db_pool.connection() as conn:
        assert await _invoice_row(conn, invoice_id) == ("ROUTING", None)


async def test_learning_record_is_kept_for_a_photo_that_ends_in_br_e01(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-2.16: a photo that ends in BR-E01 leaves record.json too."""
    invoice_id, _ = await _invoice_with_photo(db_pool, _write_blank_photo(tmp_path / f"blank{PNG}"))

    await _run_keeping(db_pool, invoice_id, tmp_path)

    async with db_pool.connection() as conn:
        assert await _invoice_row(conn, invoice_id) == ("EXTRACT_FAILED", "BR-E01")
    assert "passes" in json.loads(_record_path(tmp_path, invoice_id).read_text())


async def test_learning_record_of_an_unreadable_result_has_its_passes(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-2.16: a result with no reading is kept as it is, and the invoice fails as before."""
    result = _HelperResult(
        reading=None, variant=None, decoder=None, ocr=True, error="unreadable", passes=[{"pass": "raw"}]
    )

    async def _fake_run_extract_helper(*_args: Any, **_kwargs: Any) -> _HelperResult:
        return result

    monkeypatch.setattr(extract_module, "run_extract_helper", _fake_run_extract_helper)
    invoice_id, _ = await _invoice_with_photo(db_pool, _write_blank_photo(tmp_path / f"null{PNG}"))

    await _run_keeping(db_pool, invoice_id, tmp_path)

    record = json.loads(_record_path(tmp_path, invoice_id).read_text())
    assert record["reading"] is None
    assert record["passes"] == [{"pass": "raw"}]
    async with db_pool.connection() as conn:
        assert (await _invoice_row(conn, invoice_id))[0] == "EXTRACT_FAILED"


async def test_learning_record_of_the_first_read_is_kept(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-2.16: a second run for the same invoice leaves the first file's bytes."""
    invoice_id, _ = await _invoice_with_photo(db_pool, _write_blank_photo(tmp_path / f"twice{PNG}"))
    path = _record_path(tmp_path, invoice_id)
    path.parent.mkdir(parents=True)
    path.write_bytes(b"first read")

    await _run_keeping(db_pool, invoice_id, tmp_path)

    assert path.read_bytes() == b"first read"


async def test_qr_status_is_logged_and_kept(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """R-9.16, R-2.16: the helper's QR status is in the step's log line and in the kept record."""
    caplog.set_level(logging.INFO)
    result = _HelperResult(
        reading=None, variant=None, decoder=None, qr="checksum_failed", ocr=True, error="unreadable"
    )

    async def _fake_run_extract_helper(*_args: Any, **_kwargs: Any) -> _HelperResult:
        return result

    monkeypatch.setattr(extract_module, "run_extract_helper", _fake_run_extract_helper)
    invoice_id, _ = await _invoice_with_photo(db_pool, _write_blank_photo(tmp_path / f"status{PNG}"))

    await _run_keeping(db_pool, invoice_id, tmp_path)

    assert [getattr(record, "qr", None) for record in caplog.records if record.message == "step done"] == [
        "checksum_failed"
    ]
    assert json.loads(_record_path(tmp_path, invoice_id).read_text())["qr"] == "checksum_failed"


@pytest.mark.parametrize(
    ("extra", "status"), [("", None), (', "qr": "not_found"', "not_found")], ids=["absent", "present"]
)
def test_helper_result_qr_status_is_optional(extra: str, status: str | None) -> None:
    """R-9.16: a result without ``qr`` parses as before."""
    stdout = f'{{"reading": null, "variant": null, "decoder": null, "ocr": true, "error": null{extra}}}'

    assert extract_module._parse_result(stdout.encode()).qr == status


def test_helper_result_with_an_unknown_qr_status_is_refused() -> None:
    """R-9.16: a status outside the closed set fails as any malformed result does."""
    stdout = b'{"reading": null, "variant": null, "decoder": null, "qr": "maybe", "ocr": true, "error": null}'

    with pytest.raises(RuntimeError, match="malformed JSON"):
        extract_module._parse_result(stdout)


async def test_learning_record_holds_no_hint_fields(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-2.16: the hint names in the helper's reading are not in the file (D213, D216)."""
    result = _HelperResult(
        reading=reading_to_json(_reading_with_buyer_hints("ACME IMPORTADORA SAC")),
        variant=None,
        decoder=None,
        ocr=True,
        error=None,
    )

    async def _fake_run_extract_helper(*_args: Any, **_kwargs: Any) -> _HelperResult:
        return result

    monkeypatch.setattr(extract_module, "run_extract_helper", _fake_run_extract_helper)
    invoice_id, _ = await _invoice_with_photo(db_pool, _write_blank_photo(tmp_path / f"hints{PNG}"))

    await _run_keeping(db_pool, invoice_id, tmp_path)

    text = _record_path(tmp_path, invoice_id).read_text()
    assert not any(name in text for name in (UNCHECKED_BUYER_RUC, BUYER_NAME, ISSUER_NAME))
    assert "ruc_emisor" in json.loads(text)["reading"]["fields"]


async def test_learning_record_is_not_kept_for_a_pdf(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-2.16: a PDF leaves nothing."""
    invoice_id, _ = await _invoice_with_file(db_pool, _write_text_pdf(tmp_path / "kept.pdf"), "pdf")

    await _run_keeping(db_pool, invoice_id, tmp_path)

    assert not (tmp_path / "learning").exists()


PARSER_ISSUE_URL = "https://github.com/owner/mk-invoice-bot-ops/issues/5"


async def _reported_parser_gap(
    pool: AsyncConnectionPool[AsyncConnection[Any]], ruc: str = SYNTHETIC_RUC
) -> str:
    """Start from one reported PARSER_MISS gap with an issue for ``ruc`` and return its fingerprint."""
    await _clear_gaps(pool)
    gap_fingerprint = fingerprint("PARSER_MISS", ruc)
    async with pool.connection() as conn:
        await conn.execute("DELETE FROM outbox WHERE channel = 'github'")
        await conn.execute(
            """
            INSERT INTO gaps (fingerprint, kind, subject, state, count, raised_at, issue_url)
            VALUES (%s, 'PARSER_MISS', %s, 'reported', 2, now(), %s)
            """,
            (gap_fingerprint, f"RUC {ruc}", PARSER_ISSUE_URL),
        )
    return gap_fingerprint


async def _gap_row(conn: AsyncConnection[Any], gap_fingerprint: str) -> tuple[str, int]:
    """Return a gap's state and count."""
    cur = await conn.execute("SELECT state, count FROM gaps WHERE fingerprint = %s", (gap_fingerprint,))
    row = await cur.fetchone()
    assert row is not None
    return str(row[0]), int(row[1])


async def _github_closes(conn: AsyncConnection[Any]) -> list[str]:
    """Return the issue URL of each queued ``close_issue`` row."""
    cur = await conn.execute(
        "SELECT payload_json->>'issue_url' FROM outbox "
        "WHERE channel = 'github' AND payload_json->>'op' = 'close_issue' ORDER BY id"
    )
    return [str(row[0]) for row in await cur.fetchall()]


async def test_a_receipt_read_whole_closes_its_issuers_parser_gap(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """BR-E06, D257: a receipt of the issuer read whole moves to ROUTING and closes the gap and its issue."""
    gap_fingerprint = await _reported_parser_gap(db_pool)
    invoice_id, _profile = await _invoice_with_photo(db_pool, _write_blank_photo(tmp_path / f"whole{PNG}"))

    await _run_handler_with_reading(db_pool, invoice_id, _ocr_reading(), monkeypatch)

    async with db_pool.connection() as conn:
        state = await _invoice_row(conn, invoice_id)
        gap = await _gap_row(conn, gap_fingerprint)
        closes = await _github_closes(conn)
    assert state[0] == "ROUTING"
    assert gap == ("closed", 2)
    assert closes == [PARSER_ISSUE_URL]


async def test_a_receipt_of_another_issuer_leaves_the_parser_gap(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """BR-E06, D257: the gap of another issuer stays reported."""
    gap_fingerprint = await _reported_parser_gap(db_pool, ruc="20000000002")
    invoice_id, _profile = await _invoice_with_photo(db_pool, _write_blank_photo(tmp_path / f"other{PNG}"))

    await _run_handler_with_reading(db_pool, invoice_id, _ocr_reading(), monkeypatch)

    async with db_pool.connection() as conn:
        gap = await _gap_row(conn, gap_fingerprint)
        closes = await _github_closes(conn)
    assert gap == ("reported", 2)
    assert closes == []


async def test_an_unreadable_receipt_counts_the_parser_gap_and_never_closes_it(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
    tmp_path: Path,
    draw_text: Callable[[np.ndarray, Sequence[str]], None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """BR-E06, D257: a BR-E01 receipt with the RUC grows the count; after a close it opens the gap again."""
    gap_fingerprint = await _reported_parser_gap(db_pool)
    failing = await _unreadable_photo_with_issuer_ruc(db_pool, tmp_path, draw_text, "keeps-open")

    await _run_handler(db_pool, failing)

    async with db_pool.connection() as conn:
        assert await _gap_row(conn, gap_fingerprint) == ("reported", 3)
        assert await _github_closes(conn) == []

    whole, _profile = await _invoice_with_photo(db_pool, _write_blank_photo(tmp_path / f"closer{PNG}"))
    await _run_handler_with_reading(db_pool, whole, _ocr_reading(), monkeypatch)
    async with db_pool.connection() as conn:
        assert await _gap_row(conn, gap_fingerprint) == ("closed", 3)
    again = await _unreadable_photo_with_issuer_ruc(db_pool, tmp_path, draw_text, "reopens")
    monkeypatch.undo()
    await _run_handler(db_pool, again)

    async with db_pool.connection() as conn:
        assert await _gap_row(conn, gap_fingerprint) == ("reported", 4)


async def test_a_receipt_read_whole_with_no_gap_writes_no_gap_or_issue_row(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """BR-E06, D257: with no gap a whole reading routes the invoice and leaves gaps and the outbox alone."""
    await _clear_gaps(db_pool)
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM outbox WHERE channel = 'github'")
    invoice_id, _profile = await _invoice_with_photo(db_pool, _write_blank_photo(tmp_path / f"nogap{PNG}"))

    await _run_handler_with_reading(db_pool, invoice_id, _ocr_reading(), monkeypatch)

    async with db_pool.connection() as conn:
        state = await _invoice_row(conn, invoice_id)
        cur = await conn.execute("SELECT count(*) FROM gaps")
        gaps = await cur.fetchone()
        closes = await _github_closes(conn)
    assert state[0] == "ROUTING"
    assert gaps == (0,)
    assert closes == []


PDF_FLOW = "flow-takes-pdf"
#: A stored reading with no fields: the receipt was read, so it is no key invoice (R-S12).
EMPTY_READING = '{"fields": {}, "document_url": null}'


async def _run_bare_handler(pool: AsyncConnectionPool[AsyncConnection[Any]], invoice_id: int) -> None:
    """Run the extract handler once for a bare PDF, with ``PDF_FLOW`` the only flow taking a PDF (D262)."""
    inputs = ExtractInputs(
        _config(),
        MEDIA,
        RULES_PATH,
        frozenset({OWNER_RUC, WORK_RUC}),
        _no_routing(),
        OWNER_RUC,
        {},
        data_dir=None,
        pdf_flows=frozenset({PDF_FLOW}),
    )
    await make_extract_handler(pool, inputs, _gap_context(), helper_prefix=())(_job(invoice_id))


def _bare_pdf_file(tmp_path: Path, lines: tuple[str, ...] | None) -> Path:
    """Write the bare PDF: blank (unreadable) with no ``lines``, else a text layer of them."""
    if lines is None:
        return _write_blank_pdf(tmp_path / "bare.pdf", 1)
    return _write_text_pdf(tmp_path / "bare.pdf", lines)


async def _bare_unreadable_pdf(
    pool: AsyncConnectionPool[AsyncConnection[Any]],
    tmp_path: Path,
    waiting: int,
    *,
    holder_flow: str,
    lines: tuple[str, ...] | None = None,
) -> tuple[int, list[int], str]:
    """Return a bare PDF with no readable key, its ``waiting`` MANUAL_REQUIRED receipts and profile (D262)."""
    bare, profile_id = await _invoice_with_file(pool, _bare_pdf_file(tmp_path, lines), "pdf")
    async with pool.connection() as conn, conn.transaction():
        await merge_flow_data(conn, bare, {"bare_pdf": True})
        holders = []
        for _ in range(waiting):
            holder = await create_invoice(conn, profile_id, "whatsapp")
            await conn.execute(
                "UPDATE invoices SET flow_id = %s, fields_json = %s WHERE id = %s",
                (holder_flow, EMPTY_READING, holder),
            )
            await set_state(conn, holder, "MANUAL_REQUIRED", rule_id="BR-F07")
            holders.append(holder)
    return bare, holders, profile_id


async def _outcome(
    pool: AsyncConnectionPool[AsyncConnection[Any]], invoice_id: int, profile_id: str
) -> tuple[tuple[str, str | None], list[str]]:
    """Return the invoice's ``(state, rule_id)`` and the rule ids the profile was sent, in order."""
    async with pool.connection() as conn:
        cur = await conn.execute("SELECT state, rule_id FROM invoices WHERE id = %s", (invoice_id,))
        row = await cur.fetchone()
        cur = await conn.execute(
            """SELECT payload_json->>'rule_id' FROM outbox WHERE "to" = %s ORDER BY id""", (profile_id,)
        )
        rules = [str(rule) for (rule,) in await cur.fetchall()]
    assert row is not None
    return (str(row[0]), row[1]), rules


async def test_bare_pdf_with_unreadable_key_and_two_waiting_receipts_asks_which(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D262, BR-D14: an unreadable bare PDF with several waiting receipts asks; no BR-E01, copy cancelled."""
    bare, _, profile_id = await _bare_unreadable_pdf(db_pool, tmp_path, 2, holder_flow=PDF_FLOW)

    await _run_bare_handler(db_pool, bare)

    state, rules = await _outcome(db_pool, bare, profile_id)
    assert state == ("CANCELLED", "BR-D14")
    assert rules == ["BR-D14"]


async def test_bare_pdf_with_unreadable_key_and_one_waiting_receipt_attaches_to_it(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D262, D102: an unreadable bare PDF goes to the only waiting receipt; the copy is cancelled silently."""
    bare, holders, profile_id = await _bare_unreadable_pdf(db_pool, tmp_path, 1, holder_flow=PDF_FLOW)

    await _run_bare_handler(db_pool, bare)

    state, rules = await _outcome(db_pool, bare, profile_id)
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT step FROM jobs WHERE invoice_id = %s", (holders[0],))
        jobs = [str(step) for (step,) in await cur.fetchall()]
    assert state == ("CANCELLED", "BR-E04")
    assert rules == []
    assert jobs == ["attach_upload"]


async def test_bare_pdf_with_unreadable_key_and_a_holder_taking_no_pdf_fails_normally(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D262: a holder whose flow takes no PDF is no place for the file; BR-E01 answers, nothing is dropped."""
    bare, holders, profile_id = await _bare_unreadable_pdf(db_pool, tmp_path, 1, holder_flow="flow-xml-only")

    await _run_bare_handler(db_pool, bare)

    state, rules = await _outcome(db_pool, bare, profile_id)
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT count(*) FROM jobs WHERE invoice_id = %s", (holders[0],))
        row = await cur.fetchone()
    assert state == ("EXTRACT_FAILED", "BR-E01")
    assert rules == ["BR-E01"]
    assert row == (0,)


async def test_bare_pdf_with_a_full_key_and_another_failure_takes_the_normal_path(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D262: a bare PDF whose key is read but whose total is missing fails as usual; it is not folded."""
    lines = tuple(line for line in PDF_TEXT_LINES if "IMPORTE" not in line)
    bare, holders, profile_id = await _bare_unreadable_pdf(
        db_pool, tmp_path, 1, holder_flow=PDF_FLOW, lines=lines
    )

    await _run_bare_handler(db_pool, bare)

    state, rules = await _outcome(db_pool, bare, profile_id)
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT count(*) FROM jobs WHERE invoice_id = %s", (holders[0],))
        row = await cur.fetchone()
    assert state[0] != "CANCELLED"
    assert rules != ["BR-D14"]
    assert row == (0,)


async def test_bare_pdf_fold_is_logged_once_at_info(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """D262: folding a bare PDF into its waiting receipt logs one INFO line."""
    bare, _, _ = await _bare_unreadable_pdf(db_pool, tmp_path, 1, holder_flow=PDF_FLOW)

    with caplog.at_level(logging.INFO, logger="invoicebot.pipeline.bare_pdf"):
        await _run_bare_handler(db_pool, bare)

    folds = [r for r in caplog.records if r.name == "invoicebot.pipeline.bare_pdf"]
    assert [r.levelno for r in folds] == [logging.INFO]
    assert folds[0].__dict__["invoice_id"] == bare
