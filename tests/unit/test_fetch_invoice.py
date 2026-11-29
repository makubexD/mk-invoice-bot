"""Tests for the buyer values on the fetch invoice (D218)."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path

from invoicebot.config.models import MediaMaxBytes, Portal
from invoicebot.extract.fields import Field, Reading
from invoicebot.fetchers.base import FetchInvoice
from invoicebot.fetchers.browser.protocol import HelperRequest
from invoicebot.pipeline.fetch import fetch_invoice

#: From tests/synthetic_rucs.txt; no real RUC may appear here.
SYNTHETIC_RUC = "20000000001"


def _reading(**extra: str) -> Reading:
    """Return a reading with the required fields plus ``extra``."""
    values = {
        "ruc_emisor": SYNTHETIC_RUC,
        "tipo": "01",
        "serie": "F001",
        "numero": "123",
        "fecha_emision": "2026-11-05",
        "total": "118.00",
    } | extra
    return Reading(
        fields={name: Field(value=value, source="qr", confidence=1.0) for name, value in values.items()},
        document_url=None,
    )


def test_buyer_values_reach_the_fetch_invoice() -> None:
    """D218: the buyer document type and number are copied from the reading."""
    invoice = fetch_invoice(_reading(tipo_doc_adq="6", num_doc_adq="20000000002"), 1)

    assert (invoice.tipo_doc_adq, invoice.num_doc_adq) == ("6", "20000000002")


def test_missing_buyer_values_are_none() -> None:
    """D218: a reading without buyer fields still gives a fetch invoice."""
    invoice = fetch_invoice(_reading(), 1)

    assert (invoice.tipo_doc_adq, invoice.num_doc_adq) == (None, None)


def test_buyer_values_survive_the_helper_request() -> None:
    """D218: the helper request round-trips the buyer values."""
    request = HelperRequest(
        portal=Portal(key="synthetic", adapter="generic_form"),
        invoice=FetchInvoice(
            ruc_emisor=SYNTHETIC_RUC,
            tipo="01",
            serie="F001",
            numero="123",
            fecha=date(2026, 11, 5),
            total=Decimal("118.00"),
            tipo_doc_adq="6",
            num_doc_adq="20000000002",
        ),
        out_dir=Path("out"),
        max_bytes=MediaMaxBytes(image=10, pdf=20, xml=5, zip=50),
        page_timeout_ms=1000,
    )

    assert HelperRequest.model_validate_json(request.model_dump_json()) == request
