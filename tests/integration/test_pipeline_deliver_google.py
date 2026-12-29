"""Integration tests for the Google deliver handler (R-6.1 to R-6.3, R-8.1, R-9.4, R-9.7,
BR-D01, BR-D16 to BR-D18, D144).

Drive and Sheets are one stateful ``httpx.MockTransport`` that really remembers folders, files
and rows, so a retried delivery reuses and updates instead of duplicating (R-6.3). Postgres is
real.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import re
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import pytest
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from invoicebot.auth.msal_cache import AuthRequired
from invoicebot.config.loader import load_config
from invoicebot.config.models import Config, GoogleSheetsSink
from invoicebot.extract.fields import Field, Reading
from invoicebot.pipeline.chat_docs import kept_documents
from invoicebot.pipeline.deliver_google import GoogleDeliverContext, make_google_deliver_handler
from invoicebot.pipeline.questions import DOCS_ACTION
from invoicebot.pipeline.steps import DELIVER_STEP
from invoicebot.queue.jobs import Job
from invoicebot.queue.worker import Handler
from invoicebot.rules.messages_es import MESSAGES
from invoicebot.sinks.drive_files import LINK_PDF, LINK_PHOTO, LINK_XML
from invoicebot.sinks.google_api import GoogleTransient
from invoicebot.sinks.google_drive import GoogleDrive
from invoicebot.sinks.google_sheets import GoogleSheets
from invoicebot.states import CANCELLED, StateMoved
from invoicebot.store.invoices import (
    FileRecord,
    add_file,
    create_invoice,
    save_reading,
    set_flow,
    set_state,
)

pytestmark = pytest.mark.asyncio(loop_scope="session")

EXAMPLE = Path(__file__).resolve().parents[2] / "config" / "example.yaml"
FLOW = "personal_google"
SECOND_FLOW = "invoices_google"
PROFILE = "yo"
ACCOUNT = "owner"
INVOICES_ACCOUNT = "invoices_a"
SPREADSHEET_ID = "SPREADSHEET_ID"
TAB = "Compras"
SHEET_ID = 123
TIMEOUT_S = 5.0
MAX_ROWS = 100
DRIVE_HOST = "www.googleapis.com"
# From tests/synthetic_rucs.txt; no real RUC appears here.
STORE_RUC = "20000000001"
RAZON_SOCIAL = "Restaurante La Lena S.A.C."
SERIE = "F001"
NUMERO = "15160"
TIPO = "01"
TOTAL = "51.61"
FECHA = date(2026, 11, 5)
FILE_NAME = f"{FECHA:%Y-%m-%d}_{STORE_RUC}_{SERIE}-{NUMERO}"
PDF_BYTES = b"%PDF-1.4 synthetic invoice\n"
XML_BYTES = b"""<?xml version="1.0" encoding="UTF-8"?>
<Invoice xmlns="urn:oasis:names:specification:ubl:schema:xsd:Invoice-2">
  <ID>F001-15160</ID>
  <IssueDate>2026-11-05</IssueDate>
  <InvoiceTypeCode>01</InvoiceTypeCode>
  <AccountingSupplierParty>
    <Party>
      <PartyIdentification><ID>20000000001</ID></PartyIdentification>
      <PartyLegalEntity><RegistrationName>Restaurante La Lena S.A.C.</RegistrationName></PartyLegalEntity>
    </Party>
  </AccountingSupplierParty>
  <TaxTotal><TaxAmount>7.61</TaxAmount></TaxTotal>
  <LegalMonetaryTotal>
    <LineExtensionAmount>40.00</LineExtensionAmount>
    <ChargeTotalAmount>4.00</ChargeTotalAmount>
    <PayableAmount>51.61</PayableAmount>
  </LegalMonetaryTotal>
</Invoice>
"""
PHOTO_BYTES = b"\xff\xd8\xff synthetic photo\n"


class FakeGoogle:
    """A stateful Drive + Sheets backend served through one ``MockTransport`` handler (R-6.3)."""

    def __init__(self, *, fail: int | None = None) -> None:
        self.fail = fail
        #: When set, the next request matching the predicate fails once with this status.
        self.fail_once: tuple[Callable[[httpx.Request], bool], int] | None = None
        self.folder_ids: dict[tuple[str, str], str] = {}
        self.files: dict[tuple[str, str], tuple[str, str]] = {}
        self.created_folders: list[tuple[str, str, str]] = []
        self.uploaded: list[tuple[str, str, str, str]] = []
        self.requests: list[httpx.Request] = []
        self.keys: dict[str, int] = {}
        self.rows: dict[int, list[str]] = {}
        self.appended: list[list[str]] = []
        self.updated: list[tuple[int, list[str]]] = []
        self.sheet_id = SHEET_ID
        self._next_folder = 1
        self._next_file = 1
        self._next_row = 2

    @property
    def last_folder_id(self) -> str:
        """Return the id of the last created folder, the one the completion links (R-6.1)."""
        return self.created_folders[-1][2]

    @property
    def last_row_number(self) -> int:
        """Return the row number the last append landed on (R-6.2)."""
        return self._next_row - 1

    @property
    def drive_requests(self) -> list[httpx.Request]:
        """Return the requests routed to Drive, so a test can prove a flow made none (D144)."""
        return [request for request in self.requests if request.url.host == DRIVE_HOST]

    def handler(self, request: httpx.Request) -> httpx.Response:
        """Route one request to the fake Drive or Sheets backend."""
        self.requests.append(request)
        if self.fail_once is not None:
            predicate, status = self.fail_once
            if predicate(request):
                self.fail_once = None
                return httpx.Response(status)
        if self.fail is not None:
            return httpx.Response(self.fail)
        if request.url.host == DRIVE_HOST:
            return self._drive(request)
        return self._sheets(request)

    def _drive(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == "GET" and path == "/drive/v3/files":
            parent, name = self._parent_and_name(request.url.params["q"])
            found = self.folder_ids.get((parent, name)) or self.files.get((parent, name))
            if found is None:
                return httpx.Response(200, json={"files": []})
            file_id, link = self._entry(parent, name, found)
            return httpx.Response(200, json={"files": [{"id": file_id, "webViewLink": link}]})
        if request.method == "POST" and path == "/drive/v3/files":
            body = json.loads(request.content)
            parent, name = body["parents"][0], body["name"]
            folder_id = f"folder_{self._next_folder:012d}"
            self._next_folder += 1
            self.folder_ids[(parent, name)] = folder_id
            self.created_folders.append((parent, name, folder_id))
            return httpx.Response(200, json={"id": folder_id})
        if request.method == "POST" and path == "/upload/drive/v3/files":
            metadata = self._metadata(request)
            parent, name = metadata["parents"][0], metadata["name"]
            existing = self.files.get((parent, name))
            if existing is not None:
                return httpx.Response(200, json={"id": existing[0], "webViewLink": existing[1]})
            file_id = f"file_{self._next_file:012d}"
            self._next_file += 1
            link = f"https://drive.google.com/file/d/{file_id}/view"
            self.files[(parent, name)] = (file_id, link)
            self.uploaded.append((parent, name, file_id, link))
            return httpx.Response(200, json={"id": file_id, "webViewLink": link})
        return httpx.Response(404)

    def _sheets(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == "GET" and path == f"/v4/spreadsheets/{SPREADSHEET_ID}":
            return httpx.Response(
                200, json={"sheets": [{"properties": {"sheetId": self.sheet_id, "title": TAB}}]}
            )
        if path.startswith(f"/v4/spreadsheets/{SPREADSHEET_ID}/values/"):
            if request.method == "GET":
                values = [["Clave"], *[[key] for key in self.keys]]
                return httpx.Response(200, json={"values": values})
            if request.method == "POST" and path.endswith(":append"):
                row = json.loads(request.content)["values"][0]
                row_number = self._next_row
                self._next_row += 1
                self.keys[row[0]] = row_number
                self.rows[row_number] = row
                self.appended.append(row)
                tab = self._tab(path)
                return httpx.Response(
                    200, json={"updates": {"updatedRange": f"{tab}!A{row_number}:K{row_number}"}}
                )
            if request.method == "PUT":
                row = json.loads(request.content)["values"][0]
                row_number = self.keys[row[0]]
                self.rows[row_number] = row
                self.updated.append((row_number, row))
                return httpx.Response(200, json={})
        return httpx.Response(404)

    @staticmethod
    def _parent_and_name(query: str) -> tuple[str, str]:
        """Return the parent id and file name from a Drive ``q`` literal."""
        parent = re.search(r"'([^']*)' in parents", query)
        name = re.search(r"name = '([^']*)'", query)
        assert parent is not None
        assert name is not None
        return parent.group(1), name.group(1)

    @staticmethod
    def _metadata(request: httpx.Request) -> dict[str, Any]:
        """Return the JSON metadata part of a multipart upload."""
        content_type = request.headers["Content-Type"]
        boundary = content_type.split("boundary=", 1)[1].strip('"')
        parts = request.content.split(b"--" + boundary.encode())
        head = parts[1].split(b"\r\n\r\n", 1)[1]
        return json.loads(head.split(b"\r\n", 1)[0])

    @staticmethod
    def _tab(path: str) -> str:
        """Return the tab name from a Sheets values path."""
        return path.split("/values/", 1)[1].split("!", 1)[0].strip("'")

    def _entry(self, parent: str, name: str, found: str | tuple[str, str]) -> tuple[str, str]:
        """Return ``(id, link)`` for a found folder or file entry."""
        if isinstance(found, tuple):
            return found
        return found, f"https://drive.google.com/drive/folders/{found}"


class _Tokens:
    """A TokenSource that always hands out the same synthetic bearer token."""

    async def token(self) -> str:
        return "synthetic-bearer-value"


@dataclass(frozen=True)
class _Seeded:
    """The invoice and the local files a test seeded."""

    invoice_id: int
    photo: Path | None
    pdf: Path | None
    xml: Path | None


def _field(value: str) -> Field:
    return Field(value=value, source="qr", confidence=1.0)


def _reading() -> Reading:
    """Build a complete synthetic reading for a flow A invoice."""
    return Reading(
        fields={
            "ruc_emisor": _field(STORE_RUC),
            "tipo": _field(TIPO),
            "serie": _field(SERIE),
            "numero": _field(NUMERO),
            "razon_social": _field(RAZON_SOCIAL),
            "total": _field(TOTAL),
            "fecha_emision": _field(FECHA.isoformat()),
        },
        document_url=None,
    )


def _config(profile_id: str) -> Config:
    """Return example.yaml with ``profile_id`` as the only profile."""
    cfg = load_config(EXAMPLE)
    flow = cfg.flows[FLOW].model_copy(update={"chat_documents": []})
    return cfg.model_copy(
        update={"flows": {**cfg.flows, FLOW: flow}, "profiles": {profile_id: cfg.profiles[PROFILE]}}
    )


def _with_chat_documents(cfg: Config, kinds: list[Any]) -> Config:
    """Return cfg whose flow A keeps ``kinds`` for [📎 Ver documentos] (D206)."""
    flow = cfg.flows[FLOW].model_copy(update={"chat_documents": kinds})
    return cfg.model_copy(update={"flows": {**cfg.flows, FLOW: flow}})


def _two_account_flows(profile_id: str) -> Config:
    """Return two flow A flows whose Drive and Sheets sinks file on different accounts (D128)."""
    cfg = load_config(EXAMPLE)
    first = cfg.flows[FLOW].model_copy(update={"chat_documents": []})
    second = first.model_copy(
        update={
            "label": "Facturas (Google) — segunda cuenta",
            "sinks": [sink.model_copy(update={"account": INVOICES_ACCOUNT}) for sink in first.sinks],
        }
    )
    return cfg.model_copy(
        update={
            "flows": {FLOW: first, SECOND_FLOW: second},
            "profiles": {profile_id: cfg.profiles[PROFILE]},
        }
    )


def _sheets_only_config(profile_id: str) -> Config:
    """Return example.yaml's flow A as a Sheets-only flow with no Drive link columns (D144)."""
    cfg = load_config(EXAMPLE)
    flow = cfg.flows[FLOW].model_copy(update={"chat_documents": []})
    sheets = next(sink for sink in flow.sinks if isinstance(sink, GoogleSheetsSink))
    drive_links = (LINK_PHOTO, LINK_PDF, LINK_XML)
    columns = {
        header: expression
        for header, expression in sheets.columns.items()
        if not any(name in expression for name in drive_links)
    }
    sheets_only = flow.model_copy(update={"sinks": [sheets.model_copy(update={"columns": columns})]})
    return cfg.model_copy(
        update={"flows": {FLOW: sheets_only}, "profiles": {profile_id: cfg.profiles[PROFILE]}}
    )


def _config_with_admins(cfg: Config, profile_id: str, admin_ids: list[str]) -> Config:
    """Return cfg whose sender is not an admin and which has one admin profile per id (BR-D01)."""
    sender = cfg.profiles[profile_id].model_copy(update={"admin": False})
    profiles = {profile_id: sender}
    for admin_id in admin_ids:
        profiles[admin_id] = sender.model_copy(update={"admin": True})
    return cfg.model_copy(update={"profiles": profiles})


def _job(invoice_id: int) -> Job:
    """Build the job the handler receives."""
    return Job(
        id=1,
        invoice_id=invoice_id,
        step=DELIVER_STEP,
        attempts=0,
        crashes=0,
        lease_until=datetime.now(UTC),
    )


async def _delivering_invoice(
    pool: AsyncConnectionPool[AsyncConnection[Any]],
    tmp_path: Path,
    profile_id: str,
    *,
    state: str = "DELIVERING",
    pdf: bool = True,
    flow: str = FLOW,
) -> _Seeded:
    """Create a flow A invoice with a reading, a photo, an XML and (unless ``pdf=False``) a PDF."""
    photo_path = tmp_path / f"{uuid4().hex}.jpg"
    pdf_path = tmp_path / f"{uuid4().hex}.pdf" if pdf else None
    xml_path = tmp_path / f"{uuid4().hex}.xml"
    photo_path.write_bytes(PHOTO_BYTES)
    if pdf_path is not None:
        pdf_path.write_bytes(PDF_BYTES)
    xml_path.write_bytes(XML_BYTES)
    async with pool.connection() as conn, conn.transaction():
        invoice_id = await create_invoice(conn, profile_id, "whatsapp")
        await save_reading(conn, invoice_id, _reading())
        await set_flow(conn, invoice_id, flow)
        await set_state(conn, invoice_id, state)
        for kind, path in (("photo", photo_path), ("pdf", pdf_path), ("xml", xml_path)):
            if path is None:
                continue
            data = path.read_bytes()
            await add_file(
                conn,
                invoice_id,
                FileRecord(
                    kind=kind,
                    local_path=str(path),
                    remote_ref=None,
                    sha256=hashlib.sha256(data).hexdigest(),
                    size=len(data),
                ),
            )
    return _Seeded(invoice_id=invoice_id, photo=photo_path, pdf=pdf_path, xml=xml_path)


@contextlib.asynccontextmanager
async def _handler(
    pool: AsyncConnectionPool[AsyncConnection[Any]], cfg: Config, fake: FakeGoogle, data_dir: Path
) -> AsyncIterator[Handler]:
    """Build the flow A deliver handler on one real Drive and Sheets client over the fake."""
    async with httpx.AsyncClient(transport=httpx.MockTransport(fake.handler)) as http:
        drive = GoogleDrive(http, _Tokens(), TIMEOUT_S, account=ACCOUNT)
        sheets = GoogleSheets(http, _Tokens(), TIMEOUT_S, account=ACCOUNT, max_rows=MAX_ROWS)
        yield make_google_deliver_handler(
            GoogleDeliverContext(
                pool, cfg, {INVOICES_ACCOUNT: drive}, {ACCOUNT: sheets}, cfg.profiles, data_dir
            )
        )


async def _invoice_state(conn: AsyncConnection[Any], invoice_id: int) -> tuple[str, str | None]:
    cur = await conn.execute("SELECT state, rule_id FROM invoices WHERE id = %s", (invoice_id,))
    row = await cur.fetchone()
    assert row is not None
    return str(row[0]), row[1]


async def _invoice_error(conn: AsyncConnection[Any], invoice_id: int) -> str | None:
    cur = await conn.execute("SELECT error FROM invoices WHERE id = %s", (invoice_id,))
    row = await cur.fetchone()
    assert row is not None
    return row[0]


async def _outbox(conn: AsyncConnection[Any], profile_id: str) -> list[tuple[str, str | None, Any]]:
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


async def _outbox_links(conn: AsyncConnection[Any], profile_id: str) -> list[Any]:
    """Return the links of each queued message for the profile, in insertion order (D194)."""
    cur = await conn.execute(
        "SELECT payload_json->'links' FROM outbox WHERE \"to\" = %s ORDER BY id",
        (profile_id,),
    )
    return [links for (links,) in await cur.fetchall()]


async def test_delivering_invoice_files_drive_and_appends_its_row(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D194, R-6.1, R-6.2, BR-D16: a DELIVERING invoice ends DONE with files, one row and both links."""
    profile_id = f"google-deliver-{uuid4().hex}"
    cfg = _config(profile_id)
    seeded = await _delivering_invoice(db_pool, tmp_path, profile_id)
    fake = FakeGoogle()

    async with _handler(db_pool, cfg, fake, tmp_path / "data") as handler:
        await handler(_job(seeded.invoice_id))

    key = f"{profile_id}|{STORE_RUC}|{TIPO}|{SERIE}|{NUMERO}"
    folder_link = f"https://drive.google.com/drive/folders/{fake.last_folder_id}"
    row_link = (
        f"https://docs.google.com/spreadsheets/d/{SPREADSHEET_ID}/edit"
        f"#gid={SHEET_ID}&range=A{fake.last_row_number}"
    )
    expected = MESSAGES["BR-D16"].format(
        serie=SERIE,
        numero=NUMERO,
        razon_social=RAZON_SOCIAL,
        total=TOTAL,
    )

    async with db_pool.connection() as conn:
        state = await _invoice_state(conn, seeded.invoice_id)
        outbox = await _outbox(conn, profile_id)
        links = await _outbox_links(conn, profile_id)

    assert state == ("DONE", "BR-D16")
    assert links == [
        [{"title": "📄 Abrir fila", "url": row_link}, {"title": "📂 Abrir carpeta", "url": folder_link}]
    ]
    assert "Fila:" not in outbox[0][0]
    assert "Carpeta:" not in outbox[0][0]
    assert [uploaded[1] for uploaded in fake.uploaded] == [
        f"{FILE_NAME}.jpg",
        f"{FILE_NAME}.pdf",
        f"{FILE_NAME}.xml",
    ]
    assert len(fake.appended) == 1
    assert fake.appended[0][0] == key
    assert outbox == [(expected, "BR-D16", [])]


async def test_each_flow_files_through_its_own_account(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-6.1, D128: an invoice files through its own account's Drive and Sheets only."""
    profile_id = f"google-own-account-{uuid4().hex}"
    cfg = _two_account_flows(profile_id)
    seeded = await _delivering_invoice(db_pool, tmp_path, profile_id, flow=SECOND_FLOW)
    owner_fake = FakeGoogle()
    invoices_fake = FakeGoogle()

    async with (
        httpx.AsyncClient(transport=httpx.MockTransport(owner_fake.handler)) as owner_http,
        httpx.AsyncClient(transport=httpx.MockTransport(invoices_fake.handler)) as invoices_http,
    ):
        drives = {
            ACCOUNT: GoogleDrive(owner_http, _Tokens(), TIMEOUT_S, account=ACCOUNT),
            INVOICES_ACCOUNT: GoogleDrive(invoices_http, _Tokens(), TIMEOUT_S, account=INVOICES_ACCOUNT),
        }
        sheets = {
            ACCOUNT: GoogleSheets(owner_http, _Tokens(), TIMEOUT_S, account=ACCOUNT, max_rows=MAX_ROWS),
            INVOICES_ACCOUNT: GoogleSheets(
                invoices_http, _Tokens(), TIMEOUT_S, account=INVOICES_ACCOUNT, max_rows=MAX_ROWS
            ),
        }
        handler = make_google_deliver_handler(
            GoogleDeliverContext(db_pool, cfg, drives, sheets, cfg.profiles, tmp_path / "data")
        )
        await handler(_job(seeded.invoice_id))

    assert [uploaded[1] for uploaded in invoices_fake.uploaded] == [
        f"{FILE_NAME}.jpg",
        f"{FILE_NAME}.pdf",
        f"{FILE_NAME}.xml",
    ]
    assert len(invoices_fake.appended) == 1
    assert owner_fake.created_folders == []
    assert owner_fake.uploaded == []
    assert owner_fake.appended == []
    assert owner_fake.updated == []


async def test_a_retry_reuses_drive_files_and_updates_the_row(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-6.3: a retried delivery reuses the Drive files and updates the one row it appended."""
    profile_id = f"google-retry-{uuid4().hex}"
    cfg = _config(profile_id)
    seeded = await _delivering_invoice(db_pool, tmp_path, profile_id)
    fake = FakeGoogle()
    fake.fail_once = (
        lambda request: request.method == "GET" and request.url.path == f"/v4/spreadsheets/{SPREADSHEET_ID}",
        503,
    )

    async with _handler(db_pool, cfg, fake, tmp_path / "data") as handler:
        with pytest.raises(GoogleTransient, match="status 503"):
            await handler(_job(seeded.invoice_id))
        await handler(_job(seeded.invoice_id))

    async with db_pool.connection() as conn:
        state = await _invoice_state(conn, seeded.invoice_id)

    assert state == ("DONE", "BR-D16")
    assert [uploaded[1] for uploaded in fake.uploaded] == [
        f"{FILE_NAME}.jpg",
        f"{FILE_NAME}.pdf",
        f"{FILE_NAME}.xml",
    ]
    assert len(fake.appended) == 1
    assert len(fake.updated) == 1


async def test_no_pdf_reports_br_d17(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D194, R-8.1, BR-D17: an invoice with no PDF files and reports the missing PDF with both links."""
    profile_id = f"google-no-pdf-{uuid4().hex}"
    cfg = _config(profile_id)
    seeded = await _delivering_invoice(db_pool, tmp_path, profile_id, pdf=False)
    fake = FakeGoogle()

    async with _handler(db_pool, cfg, fake, tmp_path / "data") as handler:
        await handler(_job(seeded.invoice_id))

    folder_link = f"https://drive.google.com/drive/folders/{fake.last_folder_id}"
    row_link = (
        f"https://docs.google.com/spreadsheets/d/{SPREADSHEET_ID}/edit"
        f"#gid={SHEET_ID}&range=A{fake.last_row_number}"
    )
    expected = MESSAGES["BR-D17"].format(
        serie=SERIE,
        numero=NUMERO,
        razon_social=RAZON_SOCIAL,
        total=TOTAL,
    )

    async with db_pool.connection() as conn:
        state = await _invoice_state(conn, seeded.invoice_id)
        outbox = await _outbox(conn, profile_id)
        links = await _outbox_links(conn, profile_id)

    assert state == ("DONE", "BR-D17")
    assert links == [
        [{"title": "📄 Abrir fila", "url": row_link}, {"title": "📂 Abrir carpeta", "url": folder_link}]
    ]
    assert outbox == [(expected, "BR-D17", [])]


async def test_a_sheets_only_flow_appends_one_row_and_reports_br_d18(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D194, D144: a Sheets-only flow writes one row, no Drive request, and BR-D18 links only the row."""
    profile_id = f"google-sheets-only-{uuid4().hex}"
    cfg = _sheets_only_config(profile_id)
    seeded = await _delivering_invoice(db_pool, tmp_path, profile_id)
    fake = FakeGoogle()

    async with _handler(db_pool, cfg, fake, tmp_path / "data") as handler:
        await handler(_job(seeded.invoice_id))

    key = f"{profile_id}|{STORE_RUC}|{TIPO}|{SERIE}|{NUMERO}"
    row_link = (
        f"https://docs.google.com/spreadsheets/d/{SPREADSHEET_ID}/edit"
        f"#gid={SHEET_ID}&range=A{fake.last_row_number}"
    )
    expected = MESSAGES["BR-D18"].format(
        serie=SERIE,
        numero=NUMERO,
        razon_social=RAZON_SOCIAL,
        total=TOTAL,
    )

    async with db_pool.connection() as conn:
        state = await _invoice_state(conn, seeded.invoice_id)
        outbox = await _outbox(conn, profile_id)
        links = await _outbox_links(conn, profile_id)

    assert state == ("DONE", "BR-D18")
    assert links == [[{"title": "📄 Abrir fila", "url": row_link}]]
    assert fake.drive_requests == []
    assert len(fake.appended) == 1
    assert fake.appended[0][0] == key
    assert outbox == [(expected, "BR-D18", [])]


async def test_a_sheets_only_retry_updates_the_same_row(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D144: a re-run after a failure upserts the same row instead of appending a second one."""
    profile_id = f"google-sheets-only-retry-{uuid4().hex}"
    cfg = _sheets_only_config(profile_id)
    seeded = await _delivering_invoice(db_pool, tmp_path, profile_id)
    fake = FakeGoogle()
    fake.fail_once = (
        lambda request: request.method == "GET" and request.url.path == f"/v4/spreadsheets/{SPREADSHEET_ID}",
        503,
    )

    async with _handler(db_pool, cfg, fake, tmp_path / "data") as handler:
        with pytest.raises(GoogleTransient, match="status 503"):
            await handler(_job(seeded.invoice_id))
        await handler(_job(seeded.invoice_id))

    async with db_pool.connection() as conn:
        state = await _invoice_state(conn, seeded.invoice_id)

    assert state == ("DONE", "BR-D18")
    assert len(fake.appended) == 1
    assert len(fake.updated) == 1


async def test_auth_required_parks_the_invoice_and_alerts_every_admin(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """BR-D01: a 401 leaves PENDING_AUTH and alerts the sender and each admin to auth_google."""
    profile_id = f"google-auth-{uuid4().hex}"
    admin_ids = [f"admin-a-{uuid4().hex}", f"admin-b-{uuid4().hex}"]
    cfg = _config_with_admins(_config(profile_id), profile_id, admin_ids)
    seeded = await _delivering_invoice(db_pool, tmp_path, profile_id)
    fake = FakeGoogle(fail=401)

    async with _handler(db_pool, cfg, fake, tmp_path / "data") as handler:
        await handler(_job(seeded.invoice_id))

    async with db_pool.connection() as conn:
        state = await _invoice_state(conn, seeded.invoice_id)
        error = await _invoice_error(conn, seeded.invoice_id)
        user = await _outbox(conn, profile_id)
        admins = [await _outbox(conn, admin_id) for admin_id in admin_ids]

    assert state == ("PENDING_AUTH", "BR-D01")
    assert error == "google:owner"
    assert user == [(MESSAGES["BR-D01"].format(provider="Google"), "BR-D01", [])]
    assert admins == [
        [
            (
                MESSAGES["BR-D01_admin"].format(provider="google", account=ACCOUNT),
                "BR-D01_admin",
                [],
            )
        ]
        for _ in admin_ids
    ]


async def test_a_cancel_during_the_google_call_is_not_overwritten_by_the_park(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """BR-D01, R-9.4: a cancel before the park keeps CANCELLED and queues no BR-D01."""
    profile_id = f"google-cancel-{uuid4().hex}"
    cfg = _config(profile_id)
    seeded = await _delivering_invoice(db_pool, tmp_path, profile_id)
    fake = FakeGoogle()
    calls = 0

    async def cancel_then_require_auth(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            async with db_pool.connection() as conn, conn.transaction():
                await set_state(conn, seeded.invoice_id, CANCELLED, rule_id="BR-D06")
            raise AuthRequired(ACCOUNT)
        return fake.handler(request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(cancel_then_require_auth)) as http:
        drive = GoogleDrive(http, _Tokens(), TIMEOUT_S, account=ACCOUNT)
        sheets = GoogleSheets(http, _Tokens(), TIMEOUT_S, account=ACCOUNT, max_rows=MAX_ROWS)
        handler = make_google_deliver_handler(
            GoogleDeliverContext(
                db_pool, cfg, {INVOICES_ACCOUNT: drive}, {ACCOUNT: sheets}, cfg.profiles, tmp_path / "data"
            )
        )
        with pytest.raises(StateMoved):
            await handler(_job(seeded.invoice_id))

    async with db_pool.connection() as conn:
        state = await _invoice_state(conn, seeded.invoice_id)
        outbox = await _outbox(conn, profile_id)

    assert state == ("CANCELLED", "BR-D06")
    assert [rule for _, rule, _ in outbox] == []


async def test_a_503_raises_and_leaves_the_invoice_delivering(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-6.4: a transient Google failure propagates and the invoice stays DELIVERING."""
    profile_id = f"google-503-{uuid4().hex}"
    cfg = _config(profile_id)
    seeded = await _delivering_invoice(db_pool, tmp_path, profile_id)
    fake = FakeGoogle(fail=503)

    async with _handler(db_pool, cfg, fake, tmp_path / "data") as handler:
        with pytest.raises(GoogleTransient, match="status 503"):
            await handler(_job(seeded.invoice_id))

    async with db_pool.connection() as conn:
        state = await _invoice_state(conn, seeded.invoice_id)
        outbox = await _outbox(conn, profile_id)

    assert state == ("DELIVERING", None)
    assert outbox == []


async def test_done_deletes_the_local_photo_pdf_and_xml(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-9.7: after DONE commits, the local photo, PDF and XML files are gone."""
    profile_id = f"google-cleanup-{uuid4().hex}"
    cfg = _config(profile_id)
    seeded = await _delivering_invoice(db_pool, tmp_path, profile_id)
    fake = FakeGoogle()

    async with _handler(db_pool, cfg, fake, tmp_path / "data") as handler:
        await handler(_job(seeded.invoice_id))

    assert seeded.photo is not None
    assert seeded.pdf is not None
    assert seeded.xml is not None
    assert not seeded.photo.exists()
    assert not seeded.pdf.exists()
    assert not seeded.xml.exists()


async def test_done_message_names_the_amounts_the_xml_changed(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-2.7, BR-D16: the flow A completion names the amount read differently from the XML."""
    profile_id = f"google-amounts-{uuid4().hex}"
    cfg = _config(profile_id)
    seeded = await _delivering_invoice(db_pool, tmp_path, profile_id)
    reading = _reading()
    async with db_pool.connection() as conn, conn.transaction():
        changed = Reading(fields={**reading.fields, "total": _field("15.61")}, document_url=None)
        await save_reading(conn, seeded.invoice_id, changed)

    async with _handler(db_pool, cfg, FakeGoogle(), tmp_path / "data") as handler:
        await handler(_job(seeded.invoice_id))

    async with db_pool.connection() as conn:
        outbox = await _outbox(conn, profile_id)
    assert outbox[0][0].endswith("\n⚠️ Usé los montos del XML: total 51.61 (leí 15.61).")


async def test_invoice_outside_delivering_is_untouched(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-9.4: an invoice already DONE is not filed, appended or messaged again."""
    profile_id = f"google-done-{uuid4().hex}"
    cfg = _config(profile_id)
    seeded = await _delivering_invoice(db_pool, tmp_path, profile_id, state="DONE")
    fake = FakeGoogle()

    async with _handler(db_pool, cfg, fake, tmp_path / "data") as handler:
        await handler(_job(seeded.invoice_id))

    async with db_pool.connection() as conn:
        state = await _invoice_state(conn, seeded.invoice_id)
        outbox = await _outbox(conn, profile_id)

    assert state == ("DONE", None)
    assert outbox == []
    assert fake.uploaded == []
    assert fake.appended == []


async def test_chat_documents_keep_the_pdf_and_add_the_button(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D206, BR-D16, BR-D24: a flow listing pdf keeps the fetched PDF and BR-D16 carries [Ver documentos]."""
    profile_id = f"google-docs-{uuid4().hex}"
    cfg = _with_chat_documents(_config(profile_id), ["pdf"])
    seeded = await _delivering_invoice(db_pool, tmp_path, profile_id)
    data_dir = tmp_path / "data"

    async with _handler(db_pool, cfg, FakeGoogle(), data_dir) as handler:
        await handler(_job(seeded.invoice_id))

    async with db_pool.connection() as conn:
        outbox = await _outbox(conn, profile_id)

    kept = kept_documents(data_dir, seeded.invoice_id)
    assert [document.filename for document in kept] == [f"{FILE_NAME}.pdf"]
    assert await asyncio.to_thread(Path(kept[0].path).read_bytes) == PDF_BYTES
    assert [(rule, [button["id"] for button in buttons]) for _, rule, buttons in outbox] == [
        ("BR-D16", [f"{seeded.invoice_id}:{DOCS_ACTION}"])
    ]


async def test_chat_documents_keep_nothing_without_a_pdf(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D206, BR-D17: with no PDF, a flow listing pdf keeps nothing and BR-D17 has no button."""
    profile_id = f"google-docs-none-{uuid4().hex}"
    cfg = _with_chat_documents(_config(profile_id), ["pdf"])
    seeded = await _delivering_invoice(db_pool, tmp_path, profile_id, pdf=False)
    data_dir = tmp_path / "data"

    async with _handler(db_pool, cfg, FakeGoogle(), data_dir) as handler:
        await handler(_job(seeded.invoice_id))

    async with db_pool.connection() as conn:
        outbox = await _outbox(conn, profile_id)

    assert kept_documents(data_dir, seeded.invoice_id) == []
    assert [(rule, buttons) for _, rule, buttons in outbox] == [("BR-D17", [])]


async def test_an_xml_naming_another_buyer_asks_br_f30_before_any_google_call(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """BR-F30, D246: flow A parks before Drive or Sheets and keeps the local files."""
    profile_id = f"google-buyer-{uuid4().hex}"
    cfg = _config(profile_id)
    party = (
        b"<AccountingCustomerParty><Party><PartyIdentification><ID>20000000009</ID>"
        b"</PartyIdentification></Party></AccountingCustomerParty></Invoice>"
    )
    seeded = await _delivering_invoice(db_pool, tmp_path, profile_id)
    assert seeded.xml is not None
    seeded.xml.write_bytes(XML_BYTES.replace(b"</Invoice>", party))
    fake = FakeGoogle()

    async with _handler(db_pool, cfg, fake, tmp_path / "data") as handler:
        await handler(_job(seeded.invoice_id))

    async with db_pool.connection() as conn:
        state = await _invoice_state(conn, seeded.invoice_id)
        outbox = await _outbox(conn, profile_id)
    assert state == ("CONFIRMING", "BR-F30")
    assert [rule_id for _, rule_id, _ in outbox] == ["BR-F30"]
    assert seeded.xml.exists()
