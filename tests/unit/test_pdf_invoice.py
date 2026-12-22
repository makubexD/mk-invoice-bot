"""Reading an invoice or a guía from a PDF's text alone (R-9.16)."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from invoicebot.modules.expenses.pdf_invoice import PdfInvoice, PdfUnreadable, guia_number, read_invoice

TODAY = date(2026, 11, 30)
ISSUER = "20000000001"
BUYER = "20000000002"
OTHER = "20000000003"


def test_full_invoice_reads_every_field() -> None:
    """R-9.16: number, kind, issuer, total and currency come from the text."""
    text = f"FACTURA ELECTRÓNICA F001-0000123\nRUC {ISSUER}\nCliente RUC {BUYER}\nTotal: S/ 1,200.50"

    assert read_invoice(text, BUYER, TODAY) == PdfInvoice(
        doc="F001-123",
        kind="Factura",
        issuer=ISSUER,
        total=Decimal("1200.50"),
        currency="PEN",
    )


def test_boleta_text_gives_kind_boleta() -> None:
    """R-9.16: a B-series document is a boleta."""
    text = f"BOLETA B001-5\nRUC {ISSUER}\nRUC {BUYER}\nTotal: S/ 30.00"

    assert read_invoice(text, BUYER, TODAY) == PdfInvoice(
        doc="B001-5", kind="Boleta", issuer=ISSUER, total=Decimal("30.00"), currency="PEN"
    )


def test_no_number_is_unreadable_number() -> None:
    """R-9.16: a text without a series and number fails on number."""
    text = f"RUC {ISSUER}\nRUC {BUYER}\nTotal: S/ 30.00"

    assert read_invoice(text, BUYER, TODAY) == PdfUnreadable("number")


def test_two_amounts_without_total_label_is_unreadable_total() -> None:
    """R-9.16: two amounts and no total label are not guessed."""
    text = f"F001-9\nRUC {ISSUER}\nRUC {BUYER}\nS/ 20.00\nS/ 5.00"

    assert read_invoice(text, BUYER, TODAY) == PdfUnreadable("total")


def test_no_ruc_besides_buyer_is_unreadable_issuer() -> None:
    """R-9.16: only the buyer's RUC leaves no issuer."""
    text = f"F001-9\nRUC {BUYER}\nTotal: S/ 30.00"

    assert read_invoice(text, BUYER, TODAY) == PdfUnreadable("issuer")


def test_buyer_absent_is_unreadable_buyer() -> None:
    """R-9.16: a text with the issuer but no buyer RUC fails on buyer."""
    text = f"F001-9\nRUC {ISSUER}\nTotal: S/ 30.00"

    assert read_invoice(text, BUYER, TODAY) == PdfUnreadable("buyer")


def test_other_buyer_ruc_is_unreadable_buyer() -> None:
    """R-9.16: a different buyer RUC is not the company's, so it fails on buyer."""
    text = f"F001-9\nRUC {ISSUER}\nRUC {OTHER}\nTotal: S/ 30.00"

    assert read_invoice(text, BUYER, TODAY) == PdfUnreadable("buyer")


def test_usd_text_gives_usd() -> None:
    """R-9.16: a dollar amount reads as USD."""
    text = f"F001-9\nRUC {ISSUER}\nRUC {BUYER}\nTotal: US$ 350.50"

    assert read_invoice(text, BUYER, TODAY) == PdfInvoice(
        doc="F001-9", kind="Factura", issuer=ISSUER, total=Decimal("350.50"), currency="USD"
    )


def test_guia_number_reads_series_and_strips_zeros() -> None:
    """R-9.16: a guía number reads as EG01-123."""
    assert guia_number("GUÍA DE REMISIÓN ELECTRÓNICA EG01-0000123") == "EG01-123"


def test_guia_number_is_none_when_text_also_has_invoice() -> None:
    """R-9.16: an invoice text is never a guía."""
    assert guia_number("F001-9\nEG01-0000123") is None


def test_guia_words_alone_give_none() -> None:
    """R-9.16: the words "guía de remisión" alone are not a number."""
    assert guia_number("GUÍA DE REMISIÓN ELECTRÓNICA") is None


@pytest.mark.parametrize("text", ["EG01-0000123", "GUÍA DE REMISIÓN ELECTRÓNICA EG01 - 0000123"])
def test_guia_number_ignores_spaces_and_case(text: str) -> None:
    """R-9.16: spaces around the dash and lower case still read the guía."""
    assert guia_number(text) == "EG01-123"
