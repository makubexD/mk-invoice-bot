"""The correct_row step rewrites a filed receipt's Sheets row in place (D264, R-6.3)."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import pytest
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from invoicebot.config.loader import load_config
from invoicebot.config.models import Config
from invoicebot.extract.fields import Field, Reading
from invoicebot.pipeline.correct_row import make_correct_row_handler
from invoicebot.pipeline.deliver_google import GoogleDeliverContext
from invoicebot.pipeline.route import natural_key
from invoicebot.pipeline.steps import CORRECT_ROW_STEP
from invoicebot.queue.jobs import Job
from invoicebot.sinks.google_drive import GoogleDrive
from invoicebot.sinks.google_sheets import GoogleSheets
from invoicebot.store.invoices import (
    FileRecord,
    add_file,
    claim_natural_key,
    create_invoice,
    save_reading,
    set_flow,
    set_state,
)

pytestmark = pytest.mark.asyncio(loop_scope="session")

EXAMPLE = Path(__file__).resolve().parents[2] / "config" / "example.yaml"
FLOW = "personal_google"
ACCOUNT = "owner"
SPREADSHEET_ID = "SPREADSHEET_ID"
TAB = "Compras"
SHEET_ID = 123
OWNER_RUC = "20000000001"
BASE_CELL = 6
#: The profile of the example config that owns flow A.
PROFILE = "yo"


class _Tokens:
    async def token(self) -> str:
        return "synthetic-bearer-value"


class _Google:
    """A Drive and Sheets backend holding one filed row with a wrong Base cell."""

    def __init__(self, key: str) -> None:
        self.rows: list[list[str]] = [[key, "", "", "", "", "", "None"]]
        self.updates: list[tuple[str, list[str]]] = []
        self.appended = 0

    def handler(self, request: httpx.Request) -> httpx.Response:  # noqa: PLR0911 - one return per fake route
        path = request.url.path
        if request.url.host == "www.googleapis.com":
            if request.method == "GET":
                return httpx.Response(200, json={"files": []})
            if request.method == "POST" and path == "/drive/v3/files":
                return httpx.Response(200, json={"id": "folder_000000000001"})
            return httpx.Response(
                200, json={"id": "file_000000000001", "webViewLink": "https://drive.google.com/file/d/f/view"}
            )
        if request.method == "GET" and path == f"/v4/spreadsheets/{SPREADSHEET_ID}":
            return httpx.Response(200, json={"sheets": [{"properties": {"sheetId": SHEET_ID, "title": TAB}}]})
        if request.method == "GET" and "/values/" in path:
            return httpx.Response(200, json={"values": [["Clave"], *[[row[0]] for row in self.rows]]})
        if request.method == "PUT":
            row = json.loads(request.content)["values"][0]
            self.updates.append((path, row))
            self.rows[0] = row
            return httpx.Response(200, json={})
        if request.method == "POST" and path.endswith(":append"):
            self.appended += 1
            return httpx.Response(200, json={"updates": {"updatedRange": f"{TAB}!A9:K9"}})
        return httpx.Response(404)


def _reading(**amounts: str) -> Reading:
    values = {
        "ruc_emisor": OWNER_RUC,
        "tipo": "01",
        "serie": "E001",
        "numero": "138",
        "total": "198.00",
        "igv": "18.81",
        "fecha_emision": "2026-11-22",
        "num_doc_adq": OWNER_RUC,
        "tipo_doc_adq": "6",
        "razon_social": "CEVICHERIA RICHARD SAC",
        **amounts,
    }
    return Reading(
        fields={name: Field(value=value, source="pdf", confidence=1.0) for name, value in values.items()},
        document_url=None,
    )


async def _invoice(
    pool: AsyncConnectionPool[AsyncConnection[Any]], profile_id: str, reading: Reading, state: str
) -> int:
    async with pool.connection() as conn, conn.transaction():
        invoice_id = await create_invoice(conn, profile_id, "whatsapp")
        await save_reading(conn, invoice_id, reading)
        await set_flow(conn, invoice_id, FLOW)
        await set_state(conn, invoice_id, state, rule_id="BR-E04" if state == "CANCELLED" else None)
    return invoice_id


async def test_the_receipt_row_is_rewritten_in_place_from_the_resent_pdf(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D264, R-6.3: one row, same place, the corrected Base; no second row."""
    cfg: Config = load_config(EXAMPLE)
    profile_id = f"{PROFILE}-{uuid4().hex}"
    cfg = cfg.model_copy(update={"profiles": {profile_id: cfg.profiles[PROFILE]}})
    receipt = await _invoice(db_pool, profile_id, _reading(base="179.19"), "DONE")
    key = natural_key(profile_id, _reading())
    assert key is not None
    async with db_pool.connection() as conn, conn.transaction():
        assert await claim_natural_key(conn, receipt, key) is None
    resent = await _invoice(db_pool, profile_id, _reading(base="179.19"), "CANCELLED")
    pdf = tmp_path / "resent.pdf"
    pdf.write_bytes(b"%PDF-1.4 synthetic\n")
    async with db_pool.connection() as conn, conn.transaction():
        await add_file(conn, resent, FileRecord("pdf", str(pdf), None, uuid4().hex, pdf.stat().st_size))
    google = _Google(key)

    async with httpx.AsyncClient(transport=httpx.MockTransport(google.handler)) as http:
        context = GoogleDeliverContext(
            db_pool,
            cfg,
            {ACCOUNT: GoogleDrive(http, _Tokens(), 5.0, account=ACCOUNT)},
            {ACCOUNT: GoogleSheets(http, _Tokens(), 5.0, account=ACCOUNT, max_rows=100)},
            cfg.profiles,
            tmp_path,
        )
        await make_correct_row_handler(context)(
            Job(
                id=1,
                invoice_id=resent,
                step=CORRECT_ROW_STEP,
                attempts=0,
                crashes=0,
                lease_until=datetime.now(UTC),
            )
        )

    assert google.appended == 0
    assert len(google.updates) == 1
    assert len(google.rows) == 1
    assert google.rows[0][0] == key
    assert google.rows[0][BASE_CELL] == "179.19"
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT state FROM invoices WHERE id = %s", (receipt,))
        row = await cur.fetchone()
    assert row is not None
    assert row[0] == "DONE"


async def test_a_copy_with_no_live_holder_writes_nothing(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D264: with no receipt holding the key there is nothing to rewrite."""
    cfg: Config = load_config(EXAMPLE)
    profile_id = f"{PROFILE}-{uuid4().hex}"
    cfg = cfg.model_copy(update={"profiles": {profile_id: cfg.profiles[PROFILE]}})
    resent = await _invoice(db_pool, profile_id, _reading(base="179.19"), "CANCELLED")
    google = _Google("unused")

    async with httpx.AsyncClient(transport=httpx.MockTransport(google.handler)) as http:
        context = GoogleDeliverContext(
            db_pool,
            cfg,
            {ACCOUNT: GoogleDrive(http, _Tokens(), 5.0, account=ACCOUNT)},
            {ACCOUNT: GoogleSheets(http, _Tokens(), 5.0, account=ACCOUNT, max_rows=100)},
            cfg.profiles,
            tmp_path,
        )
        await make_correct_row_handler(context)(
            Job(
                id=1,
                invoice_id=resent,
                step=CORRECT_ROW_STEP,
                attempts=0,
                crashes=0,
                lease_until=datetime.now(UTC),
            )
        )

    assert google.updates == []
    assert google.appended == 0
