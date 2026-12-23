"""Tests for matching an invoice in a PDF's text (R-5.1)."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from invoicebot.fetchers.base import FetchInvoice
from invoicebot.fetchers.pdf_match import names_invoice
from invoicebot.kernel.files import FileText, MediaFile

# From tests/synthetic_rucs.txt.
SYNTHETIC_RUC = "20000000001"
PDF = b"%PDF-1.4 synthetic"


class FakeReader:
    """Returns one text for every file and records the files it was given."""

    def __init__(self, text: str) -> None:
        self.text = text
        self.files: list[MediaFile] = []

    async def read(self, file: MediaFile) -> FileText:
        self.files.append(file)
        return FileText(self.text)


def _invoice(serie: str = "F001", numero: str = "123") -> FetchInvoice:
    return FetchInvoice(
        ruc_emisor=SYNTHETIC_RUC,
        tipo="01",
        serie=serie,
        numero=numero,
        fecha=date(2026, 11, 13),
        total=Decimal("118.50"),
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "text",
    [
        "Factura Electronica F001-123 S/ 118.50",
        "Factura Electronica F001-00000123 S/ 118.50",
        "Factura F001 - 123 S/ 118.50",
        "Factura f001-123 S/ 118.50",
        "Factura F001-123 S/.118.50",
        "Factura F001-123 S/118.50",
        "Factura F001-123 US$118.50",
    ],
)
async def test_pdf_naming_the_invoice_matches(text: str) -> None:
    """R-5.1: F001-123 and F001-00000123 match numero 123, in any case and with spaces around the hyphen."""
    assert await names_invoice(FakeReader(text), PDF, _invoice(), need_issuer=False) is True


@pytest.mark.asyncio
async def test_pdf_with_longer_numero_does_not_match() -> None:
    """R-5.1: F001-1234 does not match numero 123."""
    assert await names_invoice(FakeReader("F001-1234"), PDF, _invoice(), need_issuer=False) is False


@pytest.mark.asyncio
@pytest.mark.parametrize("text", ["F002-123", "AF001-123"])
async def test_pdf_with_another_serie_does_not_match(text: str) -> None:
    """R-5.1: F002-123 and AF001-123 do not match serie F001."""
    assert await names_invoice(FakeReader(text), PDF, _invoice(), need_issuer=False) is False


@pytest.mark.asyncio
async def test_need_issuer_with_ruc_present_matches() -> None:
    """R-5.1: with need_issuer, the text holding the RUC is True."""
    text = f"F001-123 RUC {SYNTHETIC_RUC} TOTAL 118.50"
    assert await names_invoice(FakeReader(text), PDF, _invoice(), need_issuer=True) is True


@pytest.mark.asyncio
async def test_need_issuer_without_ruc_is_false() -> None:
    """R-5.1: with need_issuer, the text lacking the RUC is False."""
    assert await names_invoice(FakeReader("F001-123"), PDF, _invoice(), need_issuer=True) is False


@pytest.mark.asyncio
async def test_no_need_issuer_without_ruc_matches() -> None:
    """R-5.1: without need_issuer, the text lacking the RUC is True."""
    assert await names_invoice(FakeReader("F001-123 118.50"), PDF, _invoice(), need_issuer=False) is True


@pytest.mark.asyncio
async def test_empty_text_does_not_match() -> None:
    """R-5.1: a PDF with no text, encrypted or broken, is False."""
    assert await names_invoice(FakeReader(""), PDF, _invoice(), need_issuer=False) is False


@pytest.mark.asyncio
async def test_pdf_is_read_as_pdf() -> None:
    """R-5.1: the bytes are read as a PDF through the FileReader port."""
    reader = FakeReader("F001-123")
    await names_invoice(reader, PDF, _invoice(), need_issuer=False)
    assert [(file.data, file.mime) for file in reader.files] == [(PDF, "application/pdf")]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "text",
    [
        "FACTURA F001-123 TOTAL 999.00",
        "FACTURA F001-123 TOTAL 1118.50",
        "FACTURA F001-123",
        "NOTA DE CREDITO ELECTRONICA\nModifica la factura F001-123 TOTAL 118.50",
        "NOTA DE DÉBITO F001-123 TOTAL 118.50",
        "Documento que modifica: FACTURA F001-123\nNOTA DE CREDITO 118.50",
        "FACTURA F001-123 NOTA CREDITO 118.50",
        "GUÍA DE REMISIÓN ELECTRÓNICA RUC: 20000000001\nF001-123 118.50",
        "GUÍA DE REMISIÓN REMITENTE\nDoc. relacionado F001-123 118.50",
    ],
)
async def test_pdf_without_the_total_or_citing_the_invoice_does_not_match(text: str) -> None:
    """R-5.6: another total, a credit or debit note, or a guia is not the invoice."""
    assert await names_invoice(FakeReader(text), PDF, _invoice(), need_issuer=False) is False


@pytest.mark.asyncio
async def test_invoice_that_cites_its_guia_matches() -> None:
    """R-5.6: a factura that mentions a guia below its title is still the invoice."""
    text = "Guia de remision: T001-5\nFACTURA ELECTRONICA F001-123\nTOTAL 118.50"
    assert await names_invoice(FakeReader(text), PDF, _invoice(), need_issuer=False) is True
