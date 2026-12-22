"""Reading an invoice or a guía from a PDF's text alone (R-9.16)."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from invoicebot.modules.expenses.pdf_invoice import (
    PdfGuia,
    PdfInvoice,
    PdfUnreadable,
    read_invoice,
    read_pdf,
)

TODAY = date(2026, 11, 30)
ISSUER = "20000000001"
BUYER = "20000000002"
OTHER = "20000000003"


def test_full_invoice_reads_every_field() -> None:
    """R-9.16: number, kind, issuer, total and currency come from the text."""
    text = f"FACTURA ELECTRÓNICA F001-0000123\nRUC {ISSUER}\nCliente RUC {BUYER}\nImporte Total: S/ 1,200.50"

    assert read_invoice(text, BUYER, TODAY) == PdfInvoice(
        doc="F001-123",
        kind="Factura",
        issuer=ISSUER,
        total=Decimal("1200.50"),
        currency="PEN",
    )


def test_boleta_text_gives_kind_boleta() -> None:
    """R-9.16: a B-series document is a boleta."""
    text = f"BOLETA B001-5\nRUC {ISSUER}\nRUC {BUYER}\nTotal a pagar: S/ 30.00"

    assert read_invoice(text, BUYER, TODAY) == PdfInvoice(
        doc="B001-5", kind="Boleta", issuer=ISSUER, total=Decimal("30.00"), currency="PEN"
    )


def test_no_number_is_unreadable_number() -> None:
    """R-9.16: a text without a series and number fails on number."""
    text = f"RUC {ISSUER}\nRUC {BUYER}\nImporte Total: S/ 30.00"

    assert read_invoice(text, BUYER, TODAY) == PdfUnreadable("number")


def test_two_amounts_without_total_label_is_unreadable_total() -> None:
    """R-9.16: two amounts and no total label are not guessed."""
    text = f"F001-9\nRUC {ISSUER}\nRUC {BUYER}\nS/ 20.00\nS/ 5.00"

    assert read_invoice(text, BUYER, TODAY) == PdfUnreadable("total")


def test_no_ruc_is_unreadable_issuer() -> None:
    """R-9.16: a text with no RUC at all has no issuer."""
    text = "F001-9\nImporte Total: S/ 30.00"

    assert read_invoice(text, BUYER, TODAY) == PdfUnreadable("issuer")


def test_owner_ruc_first_is_unreadable_buyer() -> None:
    """R-9.16: a PDF whose first RUC is the company's own is its sale, not a purchase."""
    text = f"F001-9\nRUC {BUYER}\nImporte Total: S/ 30.00"

    assert read_invoice(text, BUYER, TODAY) == PdfUnreadable("buyer")


def test_buyer_absent_is_unreadable_buyer() -> None:
    """R-9.16: a text with the issuer but no buyer RUC fails on buyer."""
    text = f"F001-9\nRUC {ISSUER}\nImporte Total: S/ 30.00"

    assert read_invoice(text, BUYER, TODAY) == PdfUnreadable("buyer")


def test_other_buyer_ruc_is_unreadable_buyer() -> None:
    """R-9.16: a different buyer RUC is not the company's, so it fails on buyer."""
    text = f"F001-9\nRUC {ISSUER}\nRUC {OTHER}\nImporte Total: S/ 30.00"

    assert read_invoice(text, BUYER, TODAY) == PdfUnreadable("buyer")


def test_usd_text_gives_usd() -> None:
    """R-9.16: a dollar amount reads as USD."""
    text = f"F001-9\nRUC {ISSUER}\nRUC {BUYER}\nImporte Total: US$ 350.50"

    assert read_invoice(text, BUYER, TODAY) == PdfInvoice(
        doc="F001-9", kind="Factura", issuer=ISSUER, total=Decimal("350.50"), currency="USD"
    )


def test_taxable_base_before_labelled_total_reads_the_total() -> None:
    """R-9.16: the taxable-base line is not the total; the labelled line is."""
    text = f"F001-9\nRUC {ISSUER}\nRUC {BUYER}\nTotal Op. Gravada S/ 100.00\nImporte Total S/ 118.00"

    assert read_invoice(text, BUYER, TODAY) == PdfInvoice(
        doc="F001-9", kind="Factura", issuer=ISSUER, total=Decimal("118.00"), currency="PEN"
    )


def test_igv_line_alone_is_unreadable_total() -> None:
    """R-9.16: an IGV line is not the total, so no total is read."""
    text = f"F001-9\nRUC {ISSUER}\nRUC {BUYER}\nTotal IGV: S/ 7.20"

    assert read_invoice(text, BUYER, TODAY) == PdfUnreadable("total")


def test_detraction_before_labelled_total_reads_the_total() -> None:
    """R-9.16: the detraction line is not the total; the labelled line is."""
    text = f"F001-9\nRUC {ISSUER}\nRUC {BUYER}\nMonto de detracción: S/ 120.00\nImporte Total S/ 1,000.00"

    assert read_invoice(text, BUYER, TODAY) == PdfInvoice(
        doc="F001-9", kind="Factura", issuer=ISSUER, total=Decimal("1000.00"), currency="PEN"
    )


def test_advances_line_alone_is_unreadable_total() -> None:
    """R-9.16: an advances line is not the total, so no total is read."""
    text = f"F001-9\nRUC {ISSUER}\nRUC {BUYER}\nTotal Anticipos S/ 50.00"

    assert read_invoice(text, BUYER, TODAY) == PdfUnreadable("total")


def test_bare_importe_header_is_not_a_total() -> None:
    """R-9.16: a bare Importe header is no total label."""
    text = f"F001-9\nRUC {ISSUER}\nRUC {BUYER}\nImporte\n2 Tornillos S/ 40.00"

    assert read_invoice(text, BUYER, TODAY) == PdfUnreadable("total")


def test_two_different_labelled_totals_are_unreadable_total() -> None:
    """R-9.16: two different labelled totals are not guessed."""
    text = f"F001-9\nRUC {ISSUER}\nRUC {BUYER}\nImporte Total S/ 100.00\nImporte Total S/ 118.00"

    assert read_invoice(text, BUYER, TODAY) == PdfUnreadable("total")


def test_same_labelled_total_twice_is_read() -> None:
    """R-9.16: the same labelled total repeated reads as one total."""
    text = f"F001-9\nRUC {ISSUER}\nRUC {BUYER}\nImporte Total S/ 118.00\nTotal a pagar S/ 118.00"

    assert read_invoice(text, BUYER, TODAY) == PdfInvoice(
        doc="F001-9", kind="Factura", issuer=ISSUER, total=Decimal("118.00"), currency="PEN"
    )


def test_guia_reads_number_despite_related_invoice() -> None:
    """R-9.16: a guía's title and number win over a related invoice number."""
    text = "GUÍA DE REMISIÓN ELECTRÓNICA\nT001-45\nDoc. relacionado: F001-123"

    assert read_pdf(text, BUYER, TODAY) == PdfGuia("T001-45")


def test_invoice_mentioning_guia_below_title_stays_invoice() -> None:
    """R-9.16: a guía mention below an invoice's title does not make it a guía."""
    text = (
        f"FACTURA ELECTRÓNICA F001-123\nRUC {ISSUER}\nRUC {BUYER}\n"
        "Importe Total: S/ 118.00\nFecha: 2026-11-30\nGuía de remisión: EG01-5"
    )

    assert read_pdf(text, BUYER, TODAY) == PdfInvoice(
        doc="F001-123", kind="Factura", issuer=ISSUER, total=Decimal("118.00"), currency="PEN"
    )


def test_guia_number_strips_zeros() -> None:
    """R-9.16: a guía number reads as EG01-5 without leading zeros."""
    text = "GUÍA DE REMISIÓN ELECTRÓNICA EG01-0000005\nRUC " + BUYER

    assert read_pdf(text, BUYER, TODAY) == PdfGuia("EG01-5")


def test_guia_title_without_number_is_unreadable_guia_number() -> None:
    """R-9.16: a guía title with no number fails on guia number."""
    text = f"GUÍA DE REMISIÓN ELECTRÓNICA\nRUC {BUYER}"

    assert read_pdf(text, BUYER, TODAY) == PdfUnreadable("guia number")


@pytest.mark.parametrize("title", ["GUIA DE REMISION", "GUIA REMISION"])
def test_guia_title_words_identify_a_guia(title: str) -> None:
    """R-9.16: a folded title with either guía wording marks the PDF as a guía."""
    text = f"{title} ELECTRÓNICA EG01 - 0000123"

    assert read_pdf(text, BUYER, TODAY) == PdfGuia("EG01-123")
