"""The invoice XMLs of a Gmail search for the catalog's first load (R-C23, E-D067)."""

from __future__ import annotations

import base64
import io
import json
import zipfile
from collections.abc import Callable

import httpx
import pytest

from invoicebot.catalog_load.mailbox import UNVERIFIED_SENDER, mail_files
from invoicebot.modules.catalog.load import LoadFile

NAMESPACES = (
    'xmlns="urn:oasis:names:specification:ubl:schema:xsd:Invoice-2" '
    'xmlns:cac="urn:oasis:names:specification:ubl:schema:xsd:CommonAggregateComponents-2" '
    'xmlns:cbc="urn:oasis:names:specification:ubl:schema:xsd:CommonBasicComponents-2"'
)
INVOICE = (
    f'<?xml version="1.0" encoding="UTF-8"?>\n<Invoice {NAMESPACES}>'
    "<cbc:IssueDate>2026-01-05</cbc:IssueDate><cbc:DocumentCurrencyCode>PEN</cbc:DocumentCurrencyCode>"
    "<cac:AccountingSupplierParty><cac:Party>"
    '<cac:PartyIdentification><cbc:ID schemeID="6">20000000001</cbc:ID></cac:PartyIdentification>'
    "<cac:PartyLegalEntity>"
    "<cbc:RegistrationName>Proveedor Demo SAC</cbc:RegistrationName>"
    "</cac:PartyLegalEntity>"
    "</cac:Party></cac:AccountingSupplierParty>"
    '<cac:InvoiceLine><cbc:InvoicedQuantity unitCode="NIU">3</cbc:InvoicedQuantity>'
    "<cac:Item><cbc:Description>Aceite Demo</cbc:Description></cac:Item>"
    '<cac:Price><cbc:PriceAmount currencyID="PEN">10.50</cbc:PriceAmount></cac:Price></cac:InvoiceLine>'
    "</Invoice>"
).encode()
CREDIT_NOTE = INVOICE.replace(b"Invoice", b"CreditNote")
PRIVATE_SEARCH = "from:secreto@example.com"
ACCOUNT = "cuenta-demo"
PASSING_HEADERS = [
    {
        "name": "Authentication-Results",
        "value": "mx.google.com; dmarc=pass (p=NONE) header.from=proveedor.example",
    },
    {"name": "From", "value": "Ventas <ventas@proveedor.example>"},
]
FORGED_HEADERS = {
    "no pass": [
        {
            "name": "Authentication-Results",
            "value": "mx.google.com; dmarc=none header.from=proveedor.example",
        },
        {"name": "From", "value": "ventas@proveedor.example"},
    ],
    "pass for another domain": [
        {"name": "Authentication-Results", "value": "mx.google.com; dmarc=pass header.from=otro.example"},
        {"name": "From", "value": "ventas@proveedor.example"},
    ],
    "dmarc fail": [
        {
            "name": "Authentication-Results",
            "value": "mx.google.com; dmarc=fail header.from=proveedor.example",
        },
        {"name": "From", "value": "ventas@proveedor.example"},
    ],
    "forged verdict below Gmail's": [
        {
            "name": "Authentication-Results",
            "value": "mx.google.com; dmarc=none header.from=proveedor.example",
        },
        {
            "name": "Authentication-Results",
            "value": "mx.google.com; dmarc=pass header.from=proveedor.example",
        },
        {"name": "From", "value": "ventas@proveedor.example"},
    ],
    "two From headers": [
        {
            "name": "Authentication-Results",
            "value": "mx.google.com; dmarc=pass header.from=proveedor.example",
        },
        {"name": "From", "value": "ventas@proveedor.example"},
        {"name": "From", "value": "otro@proveedor.example"},
    ],
    "no header": [{"name": "From", "value": "ventas@proveedor.example"}],
}


class _Tokens:
    async def token(self) -> str:
        return "tok-demo"


def _zip(**members: bytes) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, content in members.items():
            archive.writestr(name, content)
    return buffer.getvalue()


def _attachment_id(name: str) -> str:
    return "att" + "".join(ch for ch in name if ch.isalnum())


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


class _Gmail:
    """A scripted Gmail: pages of message ids, each message with named attachments."""

    def __init__(
        self,
        pages: list[list[str]],
        files: dict[str, dict[str, bytes]],
        headers: dict[str, list[dict[str, str]]] | None = None,
    ) -> None:
        self.pages = pages
        self.files = files
        self.headers = headers or {}
        self.requests: list[httpx.Request] = []

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = request.url.path.removeprefix("/gmail/v1/users/me/messages")
        if path == "":
            token = request.url.params.get("pageToken")
            index = 0 if token is None else int(token)
            body: dict[str, object] = {"messages": [{"id": m} for m in self.pages[index]]}
            if index + 1 < len(self.pages):
                body["nextPageToken"] = str(index + 1)
            return httpx.Response(200, json=body)
        parts = path.strip("/").split("/")
        if len(parts) == 1:
            attachments = self.files[parts[0]]
            payload: dict[str, object] = {
                "parts": [
                    {"filename": name, "body": {"attachmentId": _attachment_id(name), "size": len(data)}}
                    for name, data in attachments.items()
                ]
            }
            payload["headers"] = self.headers.get(parts[0], PASSING_HEADERS)
            return httpx.Response(200, json={"payload": payload})
        message, attachment_id = parts[0], parts[2]
        data = next(d for n, d in self.files[message].items() if _attachment_id(n) == attachment_id)
        return httpx.Response(200, json={"data": _b64(data)})


async def _collect(
    handler: Callable[[httpx.Request], httpx.Response], limit: int = 10, query: str = PRIVATE_SEARCH
) -> list[LoadFile]:
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        return [f async for f in mail_files(http, _Tokens(), 5.0, ACCOUNT, query, limit)]


@pytest.mark.asyncio
async def test_two_pages_cut_at_limit_read_that_many_messages() -> None:
    """R-C23: two pages cut at limit 3 read three messages and no more."""
    gmail = _Gmail(
        [["m1", "m2"], ["m3", "m4"]],
        {m: {"f.xml": INVOICE} for m in ("m1", "m2", "m3", "m4")},
    )

    files = await _collect(gmail.handle, limit=3)

    assert [f.file_ref for f in files] == ["m1/f.xml", "m2/f.xml", "m3/f.xml"]
    assert not any("m4" in request.url.path for request in gmail.requests)


@pytest.mark.asyncio
async def test_xml_attachment_gives_rows_from_the_mail_source() -> None:
    """R-C23, E-D067: an XML attachment is read as an invoice from source correo."""
    gmail = _Gmail([["m1"]], {"m1": {"factura.xml": INVOICE}})

    (loaded,) = await _collect(gmail.handle)

    assert (loaded.source, loaded.file_ref, loaded.file_name) == ("correo", "m1/factura.xml", "factura.xml")
    assert loaded.problem is None
    assert [row.description for row in loaded.rows] == ["Aceite Demo"]
    assert all(row.name_is_claimed for row in loaded.rows)


@pytest.mark.asyncio
async def test_zip_holding_an_xml_gives_rows() -> None:
    """R-C23: the .xml member of a zip attachment is read as an invoice."""
    gmail = _Gmail([["m1"]], {"m1": {"lote.zip": _zip(**{"a.xml": INVOICE, "leeme.txt": b"x"})}})

    (loaded,) = await _collect(gmail.handle)

    assert (loaded.file_ref, loaded.file_name) == ("m1/lote.zip/a.xml", "lote.zip")
    assert len(loaded.rows) == 1
    assert all(row.name_is_claimed for row in loaded.rows)


@pytest.mark.asyncio
async def test_pdf_only_message_gives_no_file() -> None:
    """R-C23: a message with only a PDF yields nothing."""
    gmail = _Gmail([["m1"]], {"m1": {"factura.pdf": b"%PDF-1.4"}})

    assert await _collect(gmail.handle) == []


@pytest.mark.asyncio
async def test_bad_xml_gives_one_file_with_a_problem() -> None:
    """E-D073: an unreadable XML is one LoadFile whose problem is the error's class name."""
    gmail = _Gmail([["m1"]], {"m1": {"roto.xml": b"<Invoice"}})

    (loaded,) = await _collect(gmail.handle)

    assert loaded.rows == ()
    assert loaded.problem == "XmlRejected"


@pytest.mark.asyncio
async def test_credit_note_is_ignored_not_a_problem() -> None:
    """E-D073: an XML that is not an Invoice is ignored, not reported as unreadable."""
    gmail = _Gmail([["m1"]], {"m1": {"nota.xml": CREDIT_NOTE}})

    (loaded,) = await _collect(gmail.handle)

    assert loaded.problem is None
    assert loaded.ignored is not None


@pytest.mark.asyncio
async def test_bad_zip_gives_one_file_with_a_problem() -> None:
    """E-D073: a zip attachment that is not a zip is one LoadFile with a problem."""
    gmail = _Gmail([["m1"]], {"m1": {"roto.zip": b"not a zip"}})

    (loaded,) = await _collect(gmail.handle)

    assert loaded.rows == ()
    assert loaded.problem is not None


@pytest.mark.asyncio
async def test_a_forbidden_list_is_one_problem_with_no_private_data() -> None:
    """R-C23, R-9.16: a 403 on the search is a problem that names neither the query nor the answer."""

    def forbidden(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(403, content=json.dumps({"error": {"message": PRIVATE_SEARCH}}))

    (loaded,) = await _collect(forbidden)

    assert (loaded.problem, loaded.rows) == ("GoogleError", ())
    assert PRIVATE_SEARCH not in repr(loaded)


@pytest.mark.asyncio
async def test_a_failed_second_page_keeps_the_first_pages_files() -> None:
    """R-C23: messages read before the listing failed stay."""
    gmail = _Gmail([["m1"], ["m2"]], {m: {"a.xml": INVOICE} for m in ("m1", "m2")})

    def handle(request: httpx.Request) -> httpx.Response:
        if "pageToken" in request.url.params:
            raise httpx.ConnectError("down", request=request)
        return gmail.handle(request)

    read, failed = await _collect(handle)

    assert (read.problem, len(read.rows)) == (None, 1)
    assert (failed.problem, failed.rows) == ("ConnectError", ())


@pytest.mark.asyncio
@pytest.mark.parametrize("failing", ["/m1", "/m1/attachments/attaxml"])
@pytest.mark.parametrize("failure", ["status", "network"])
async def test_a_failed_message_or_download_is_a_problem_and_the_walk_goes_on(
    failing: str, failure: str
) -> None:
    """E-D073, R-9.16: one message Gmail cannot give does not stop the next."""
    gmail = _Gmail([["m1", "m2"]], {m: {"a.xml": INVOICE} for m in ("m1", "m2")})

    def handle(request: httpx.Request) -> httpx.Response:
        if not request.url.path.endswith(failing):
            return gmail.handle(request)
        if failure == "network":
            raise httpx.ConnectError("down", request=request)
        return httpx.Response(404)

    first, second = await _collect(handle)

    assert first.problem == ("MailboxError" if failure == "status" else "ConnectError")
    assert (second.problem, len(second.rows)) == (None, 1)


@pytest.mark.asyncio
@pytest.mark.parametrize("case", sorted(FORGED_HEADERS))
async def test_unauthenticated_sender_is_skipped_and_counted(case: str) -> None:
    """R-E31: a message without a DMARC or DKIM pass for its sender's domain loads nothing and is reported."""
    gmail = _Gmail(
        [["bad", "good"]],
        {"bad": {"f.xml": INVOICE}, "good": {"f.xml": INVOICE}},
        {"bad": FORGED_HEADERS[case]},
    )

    files = await _collect(gmail.handle)

    bad, good = files
    assert (bad.file_name, bad.rows, bad.problem) == ("mensaje del correo", (), UNVERIFIED_SENDER)
    assert "proveedor" not in (bad.problem or "")
    assert good.problem is None
    assert len(good.rows) == 1
    assert not any("bad/attachments" in r.url.path for r in gmail.requests)


@pytest.mark.asyncio
async def test_unverified_message_without_xml_is_not_counted() -> None:
    """R-C23: an unverified message with no XML or zip attachment yields nothing, not a skip."""
    gmail = _Gmail([["m1"]], {"m1": {"nota.pdf": b"x"}}, {"m1": FORGED_HEADERS["no header"]})

    assert await _collect(gmail.handle) == []
