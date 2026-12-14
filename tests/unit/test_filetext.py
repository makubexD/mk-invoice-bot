"""E-D045, R-G2: the ERP's file reader, on synthetic files and the real text helper."""

from __future__ import annotations

import asyncio
import sys
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from bank_pdfs import range_lines, statement_pdf
from invoicebot.config.loader import load_config
from invoicebot.filetext import HELPER_MODULE, MAX_OUTPUT_BYTES, HelperReader
from invoicebot.kernel.files import CreditNote, FileText, MediaFile

_EMPTY = FileText("")


def _reader(*prefix: str, timeout_s: float | None = None) -> HelperReader:
    cfg = load_config(Path("config/example.yaml"))
    extraction = cfg.extraction
    if timeout_s is not None:
        extraction = extraction.model_copy(update={"helper_timeout_s": timeout_s})
    return HelperReader(extraction, cfg.limits.media, prefix, asyncio.Semaphore(1))


def _stub(script: str) -> tuple[str, ...]:
    """A prefix that runs ``script`` instead of the helper whose argv follows it."""
    return (sys.executable, "-c", script)


def _pdf(data: bytes) -> MediaFile:
    return MediaFile(data, "application/pdf", "a.pdf")


def _xml(currency: str = "PEN", prolog: str = "", extra: str = "") -> MediaFile:
    body = f"""<?xml version="1.0" encoding="UTF-8"?>{prolog}
<Invoice xmlns="urn:oasis:names:specification:ubl:schema:xsd:Invoice-2">
  <ID>F001-123</ID>{extra}
  <DocumentCurrencyCode>{currency}</DocumentCurrencyCode>
  <LegalMonetaryTotal><PayableAmount>118.00</PayableAmount></LegalMonetaryTotal>
</Invoice>"""
    return MediaFile(body.encode(), "text/xml", "a.xml")


async def test_a_pdf_gives_its_text() -> None:
    """E-D045: a PDF's text layer comes back from the helper."""
    pdf = statement_pdf(range_lines("1234", "SOLES", date(2026, 11, 1), date(2026, 11, 30)))

    read = await _reader().read(_pdf(pdf))

    assert "Moneda" in read.text
    assert (read.doc, read.total, read.currency) == (None, None, None)


async def test_an_invoice_xml_gives_its_document_total_and_currency() -> None:
    """E-D045: an invoice XML fills the document, total and currency."""
    read = await _reader().read(_xml())

    stated = {"stated_total": Decimal("118.00"), "stated_currency": "PEN"}
    assert read == FileText("", doc="F001-123", total=Decimal("118.00"), currency="PEN", **stated)


@pytest.mark.parametrize(("tipo", "kind"), [("01", "factura"), ("03", "boleta"), ("08", None)])
async def test_an_invoice_xml_names_its_issuer_and_kind(tipo: str, kind: str | None) -> None:
    """R-G20: whose document it is and whether an expense can be backed by it."""
    party = "<AccountingSupplierParty><Party><PartyIdentification><ID>20999999991</ID>"
    party += "</PartyIdentification></Party></AccountingSupplierParty>"

    read = await _reader().read(_xml(extra=f"<InvoiceTypeCode>{tipo}</InvoiceTypeCode>{party}"))

    assert (read.issuer, read.kind) == ("20999999991", kind)


async def test_a_currency_an_expense_cannot_hold_leaves_the_total_empty() -> None:
    """E-D045: only the document is taken from an invoice in another currency; R-E24 keeps what it states."""
    stated = FileText("", doc="F001-123", stated_total=Decimal("118.00"), stated_currency="EUR")
    assert await _reader().read(_xml("EUR")) == stated


async def test_an_invoice_xml_names_a_foreign_buyer_as_written() -> None:
    """R-E24: a foreign tax id has no fixed shape."""
    party = "<AccountingCustomerParty><Party><PartyIdentification><ID>12-3456789</ID>"
    party += "</PartyIdentification></Party></AccountingCustomerParty>"

    assert (await _reader().read(_xml(extra=party))).buyer == "12-3456789"


@pytest.mark.parametrize(
    "file",
    [
        _pdf(b"%PDF-1.4 broken"),
        _xml(prolog='<!DOCTYPE x [<!ENTITY a "aaaa"><!ENTITY b "&a;&a;&a;">]>'),
        MediaFile(b"x", "application/zip", "a.zip"),
    ],
    ids=["broken-pdf", "billion-laughs", "other-type"],
)
async def test_an_unreadable_file_gives_an_empty_text(file: MediaFile) -> None:
    """E-D045: reading never fails the caller."""
    assert await _reader().read(file) == _EMPTY


@pytest.mark.parametrize(
    "reader",
    [
        _reader(*_stub("import time; time.sleep(30)"), timeout_s=0.2),
        _reader(*_stub(f"print('x' * {MAX_OUTPUT_BYTES + 1})")),
        _reader(*_stub("print('not json')")),
        _reader(*_stub("raise SystemExit(1)")),
    ],
    ids=["timeout", "oversized-output", "bad-answer", "crash"],
)
async def test_a_failing_helper_gives_an_empty_text(reader: HelperReader) -> None:
    """E-D045: a helper that hangs, floods or crashes is not an error."""
    assert await reader.read(_pdf(b"%PDF-1.4")) == _EMPTY


async def test_the_helper_runs_behind_the_sandbox_prefix() -> None:
    """D147: the prefix comes first in the argv, then the helper."""
    echo = _stub("import json, sys; print(json.dumps({'text': ' '.join(sys.argv[1:])}))")

    read = await _reader(*echo).read(_pdf(b"%PDF-1.4"))

    assert f"-P -m {HELPER_MODULE} pdf " in read.text


async def test_a_credit_note_xml_is_never_read_as_an_invoice() -> None:
    """R-Q71, D11: its values are apart, so the invoice fields stay empty."""
    note = (
        b'<CreditNote xmlns:cbc="urn:cbc"><cbc:ID>FC01-7</cbc:ID>'
        b"<cbc:DocumentCurrencyCode>PEN</cbc:DocumentCurrencyCode></CreditNote>"
    )

    read = await _reader().read(MediaFile(note, "application/xml", "nota.xml"))

    assert read == FileText("", kind="nota_credito", credit_note=CreditNote("FC01-7", None, None, "PEN"))


async def test_a_pdf_named_xml_is_still_read_as_a_pdf() -> None:
    """D227: the sender's file name never turns a PDF into an XML."""
    lines = range_lines("1234", "SOLES", date(2026, 11, 1), date(2026, 11, 30))
    pdf = _pdf(statement_pdf(lines))

    named = MediaFile(pdf.data, pdf.mime, "factura.xml")

    assert await _reader().read(named) == await _reader().read(pdf) != FileText("")
