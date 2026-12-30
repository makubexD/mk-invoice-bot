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
from invoicebot.store.flow_b import merge_flow_data
from invoicebot.store.invoices import (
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
PHOTO = "https://drive.example/photo"
PDF = "https://drive.example/pdf"
XML = "https://drive.example/xml"
#: The profile of the example config that owns flow A.
PROFILE = "yo"


class _Tokens:
    async def token(self) -> str:
        return "synthetic-bearer-value"


class _Google:
    """A Sheets backend holding one filed row with a wrong Base cell and links to its files."""

    def __init__(self, key: str) -> None:
        self.rows: list[list[str]] = [[key, "d", "r", "n", "t", "s", "None", "1", "2", "ok", PHOTO, PDF, XML]]
        self.updates = 0
        self.appended = 0
        self.drive_calls = 0

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.url.host == "www.googleapis.com":
            self.drive_calls += 1
            return httpx.Response(404)
        if request.method == "GET" and path == f"/v4/spreadsheets/{SPREADSHEET_ID}":
            return httpx.Response(200, json={"sheets": [{"properties": {"sheetId": SHEET_ID, "title": TAB}}]})
        if request.method == "GET" and "/values/" in path:
            return httpx.Response(200, json={"values": [["Clave"], *[[row[0]] for row in self.rows]]})
        if request.method == "POST" and path.endswith("/values:batchUpdate"):
            self.updates += 1
            for item in json.loads(request.content)["data"]:
                column = item["range"].split("!")[1].rstrip("0123456789")
                self.rows[0][ord(column) - ord("A")] = item["values"][0][0]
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


async def _run(
    pool: AsyncConnectionPool[AsyncConnection[Any]],
    tmp_path: Path,
    profile_id: str,
    google: _Google,
    copy: int,
) -> None:
    cfg: Config = load_config(EXAMPLE)
    cfg = cfg.model_copy(update={"profiles": {profile_id: cfg.profiles[PROFILE]}})
    async with httpx.AsyncClient(transport=httpx.MockTransport(google.handler)) as http:
        context = GoogleDeliverContext(
            pool,
            cfg,
            {ACCOUNT: GoogleDrive(http, _Tokens(), 5.0, account=ACCOUNT)},
            {ACCOUNT: GoogleSheets(http, _Tokens(), 5.0, account=ACCOUNT, max_rows=100)},
            cfg.profiles,
            tmp_path,
        )
        job = Job(
            id=1, invoice_id=copy, step=CORRECT_ROW_STEP, attempts=0, crashes=0, lease_until=datetime.now(UTC)
        )
        await make_correct_row_handler(context)(job)


async def _receipt_and_copy(
    pool: AsyncConnectionPool[AsyncConnection[Any]], profile_id: str, state: str = "DONE"
) -> tuple[int, int, str]:
    receipt = await _invoice(pool, profile_id, _reading(base="179.19"), state)
    key = natural_key(profile_id, _reading())
    assert key is not None
    async with pool.connection() as conn, conn.transaction():
        assert await claim_natural_key(conn, receipt, key) is None
    copy = await _invoice(pool, profile_id, _reading(base="179.19"), "CANCELLED")
    async with pool.connection() as conn, conn.transaction():
        await merge_flow_data(conn, copy, {"correct_row": {"receipt": receipt, "changed": ["base"]}})
    return receipt, copy, key


async def test_only_the_corrected_cells_of_the_row_are_rewritten(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D264, R-6.3: one row, same place, the corrected Base; the links and other cells stay."""
    profile_id = f"{PROFILE}-{uuid4().hex}"
    _receipt, copy, key = await _receipt_and_copy(db_pool, profile_id)
    google = _Google(key)

    await _run(db_pool, tmp_path, profile_id, google, copy)

    assert google.appended == 0
    assert google.updates == 1
    assert google.drive_calls == 0
    assert len(google.rows) == 1
    row = google.rows[0]
    assert row[BASE_CELL] == "179.19"
    assert row[:BASE_CELL] == [key, "d", "r", "n", "t", "s"]
    assert row[BASE_CELL + 1 : BASE_CELL + 4] == ["1", "2", "ok"]
    assert row[-3:] == [PHOTO, PDF, XML]


async def test_a_receipt_no_longer_filed_leaves_the_sheet_alone(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D264: a receipt that left DONE is not rewritten."""
    profile_id = f"{PROFILE}-{uuid4().hex}"
    _receipt, copy, key = await _receipt_and_copy(db_pool, profile_id, state="CANCELLED")
    google = _Google(key)

    await _run(db_pool, tmp_path, profile_id, google, copy)

    assert google.updates == 0
    assert google.appended == 0


async def test_a_receipt_whose_row_is_missing_is_never_appended(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D264: the key has no row, so nothing is written and no second row appears."""
    profile_id = f"{PROFILE}-{uuid4().hex}"
    _receipt, copy, _key = await _receipt_and_copy(db_pool, profile_id)
    google = _Google("another key")

    await _run(db_pool, tmp_path, profile_id, google, copy)

    assert google.updates == 0
    assert google.appended == 0
