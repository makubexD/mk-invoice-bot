"""R-E43: an attempt stores its document as JSON without the series and number, and gives it back whole."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from invoicebot.modules.exports import issue_codec
from invoicebot.sunat.issue_port import CreditNote, Document, Guide, Invoice, InvoiceLine, Plate

_INVOICE = Invoice(
    series="F001",
    number=7,
    issued_on=date(2026, 12, 9),
    customer_name="Buyer Inc",
    customer_tax_id="12-3456789",
    customer_address="1 Main St",
    customer_country="US",
    currency="USD",
    lines=(InvoiceLine(Decimal(400), "CAJA", "Agua 625ml", Decimal("2.50"), Decimal("1000.00")),),
    total=Decimal("1000.00"),
    observation="400 CAJAS -- FOB CALLAO",
)
_GUIDE = Guide(
    series="T001",
    number=3,
    issued_at=datetime(2026, 12, 9, 15, 0, tzinfo=UTC),
    origin_address="Calle Demo 1",
    origin_annex="0001",
    terminal_name="Terminal Demo",
    terminal_ruc="20100000002",
    terminal_address="",
    dam="118-2026-40-123456",
    container="MSKU1234567",
    seals=("C1", "L1"),
    gross_kg=Decimal("22000"),
    pallets=20,
    cases=400,
    carrier_name="Transportes Demo",
    carrier_ruc="20100000001",
    carrier_mtc="MTC-1",
    plates=(Plate("ABC123", "TUC-A"), Plate("XYZ789", "TUC-B")),
    driver_name="Juan Perez",
    driver_dni="12345678",
    driver_licence="Q12345678",
)
_NOTE = CreditNote(
    series="F002", number=1, issued_on=date(2026, 12, 10), invoice_doc="F001-7", invoice=_INVOICE
)


@pytest.mark.parametrize(
    ("kind", "document"), [("guide", _GUIDE), ("invoice", _INVOICE), ("credit_note", _NOTE)]
)
def test_a_document_comes_back_whole_through_json(kind: str, document: Document) -> None:
    """R-E43: money stays exact, dates and tuples return as such, the row's series and number are given."""
    stored = json.loads(json.dumps(issue_codec.encode(document)))

    assert "series" not in stored
    assert "number" not in stored
    assert issue_codec.decode(kind, document.series, document.number, stored) == document
