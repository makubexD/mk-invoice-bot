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
    text = f"F001-9\nRUC {BUYER}\nRUC {OTHER}\nImporte Total: S/ 30.00"

    assert read_invoice(text, BUYER, TODAY) == PdfUnreadable("buyer")


def test_only_issuer_ruc_is_unreadable_issuer() -> None:
    """R-9.16: a text with a single RUC cannot tell issuer and buyer apart, so it fails on issuer."""
    text = f"F001-9\nRUC {ISSUER}\nImporte Total: S/ 30.00"

    assert read_invoice(text, BUYER, TODAY) == PdfUnreadable("issuer")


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
        "Importe Total: S/ 118.00\nFecha: 2026-11-30\nMoneda: PEN\nCondición: contado\n"
        "Forma de pago: transferencia\nGuía de remisión: EG01-5"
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


def test_sub_total_venta_is_not_a_total_label() -> None:
    """R-9.16: SUB TOTAL VENTA is not a total label, and a bare TOTAL is no label either."""
    text = f"F001-9\nRUC {ISSUER}\nRUC {BUYER}\nSUB TOTAL VENTA S/ 1,000.00\nTOTAL S/ 1,180.00"

    assert read_invoice(text, BUYER, TODAY) == PdfUnreadable("total")


def test_label_line_with_only_a_detraction_below_is_unreadable_total() -> None:
    """R-9.16: the reader never takes the money from the line after the label."""
    text = f"F001-9\nRUC {ISSUER}\nRUC {BUYER}\nIMPORTE TOTAL\nMonto detraccion S/ 94.40"

    assert read_invoice(text, BUYER, TODAY) == PdfUnreadable("total")


def test_label_line_without_money_is_unreadable_total() -> None:
    """R-9.16: a label line with no money on it reads no total."""
    text = f"F001-9\nRUC {ISSUER}\nRUC {BUYER}\nIMPORTE TOTAL\nS/ 118.00"

    assert read_invoice(text, BUYER, TODAY) == PdfUnreadable("total")


def test_header_holding_a_label_over_a_money_line_is_unreadable_total() -> None:
    """R-9.16: a label in a column header with no money on its line reads no total."""
    text = f"F001-9\nRUC {ISSUER}\nRUC {BUYER}\nValor venta Importe Total\nS/ 118.00"

    assert read_invoice(text, BUYER, TODAY) == PdfUnreadable("total")


def test_two_moneys_on_the_label_line_are_unreadable_total() -> None:
    """R-9.16: two moneys on the label line are not guessed."""
    text = f"F001-9\nRUC {ISSUER}\nRUC {BUYER}\nImporte Total S/ 100.00 S/ 118.00"

    assert read_invoice(text, BUYER, TODAY) == PdfUnreadable("total")


def test_colon_after_label_reads_the_total_on_that_line() -> None:
    """R-9.16: IMPORTE TOTAL: S/ 118.00 reads 118.00."""
    text = f"F001-9\nRUC {ISSUER}\nRUC {BUYER}\nIMPORTE TOTAL: S/ 118.00"

    assert read_invoice(text, BUYER, TODAY) == PdfInvoice(
        doc="F001-9", kind="Factura", issuer=ISSUER, total=Decimal("118.00"), currency="PEN"
    )


def test_fiscal_on_the_total_line_still_reads_the_total() -> None:
    """R-9.16: the isc word matches whole, so fiscal does not refuse the total line."""
    text = f"F001-9\nRUC {ISSUER}\nRUC {BUYER}\nIMPORTE TOTAL FISCAL S/ 118.00"

    assert read_invoice(text, BUYER, TODAY) == PdfInvoice(
        doc="F001-9", kind="Factura", issuer=ISSUER, total=Decimal("118.00"), currency="PEN"
    )


@pytest.mark.parametrize("doc", ["FC01-45", "F001-45"])
def test_credit_note_title_is_unreadable_credit_note(doc: str) -> None:
    """R-9.16: a credit note is refused by its title, whatever its series."""
    text = f"NOTA DE CRÉDITO ELECTRÓNICA {doc}\nRUC {ISSUER}\nRUC {BUYER}\nImporte Total: S/ 118.00"

    assert read_pdf(text, BUYER, TODAY) == PdfUnreadable("credit note")


def test_debit_note_title_is_unreadable_credit_note() -> None:
    """R-9.16: a debit note is refused as a credit note by its title."""
    text = f"NOTA DE DÉBITO ELECTRÓNICA F001-45\nRUC {ISSUER}\nRUC {BUYER}\nImporte Total: S/ 118.00"

    assert read_pdf(text, BUYER, TODAY) == PdfUnreadable("credit note")


def test_invoice_mentioning_guia_remitente_below_title_stays_invoice() -> None:
    """R-9.16: a guía remitente line below an invoice's title does not make it a guía."""
    text = (
        f"FACTURA ELECTRONICA F001-123\nRUC {ISSUER}\nRUC {BUYER}\n"
        "Importe Total: S/ 118.00\nMoneda: PEN\nCondición: contado\nForma de pago: transferencia\n"
        "Fecha: 2026-11-30\nGuia de remision remitente: T001-45"
    )

    assert read_pdf(text, BUYER, TODAY) == PdfInvoice(
        doc="F001-123", kind="Factura", issuer=ISSUER, total=Decimal("118.00"), currency="PEN"
    )


def test_guia_number_comes_from_the_title_before_an_address_number() -> None:
    """R-9.16: the first guía number in the title wins over an address number after it."""
    text = f"GUÍA DE REMISIÓN ELECTRÓNICA T001-45\nDirección: Mz T101-5\nRUC {BUYER}"

    assert read_pdf(text, BUYER, TODAY) == PdfGuia("T001-45")


def test_buyer_printed_third_is_unreadable_buyer() -> None:
    """R-9.16: the buyer RUC must be the second distinct RUC in the text."""
    text = f"F001-9\nRUC {ISSUER}\nRUC {OTHER}\nRUC {BUYER}\nImporte Total: S/ 118.00"

    assert read_invoice(text, BUYER, TODAY) == PdfUnreadable("buyer")


def _credit_note_text(extra: str) -> str:
    return f"{extra}\nRUC {ISSUER}\nRUC {BUYER}\nImporte Total: S/ 118.00"


@pytest.mark.parametrize(
    "extra",
    [
        "\n".join(["Renglón"] * 8) + "\nNOTA DE CRÉDITO ELECTRÓNICA F001-45",
        "NOTA DE\nCRÉDITO F001-45",
        "NOTA  DE  CRÉDITO F001-45",
        "Documento que modifica F001-45",
    ],
)
def test_credit_note_wording_anywhere_is_unreadable_credit_note(extra: str) -> None:
    """R-9.16: a credit note's folded wording anywhere in the text is refused."""
    assert read_pdf(_credit_note_text(extra), BUYER, TODAY) == PdfUnreadable("credit note")


def test_credit_note_series_is_unreadable_credit_note() -> None:
    """R-9.16: a document number with an FC, FD, BC or BD series is a credit note."""
    text = f"FACTURA ELECTRÓNICA\nDocumento FC01-12\nRUC {ISSUER}\nRUC {BUYER}\nImporte Total: S/ 118.00"

    assert read_pdf(text, BUYER, TODAY) == PdfUnreadable("credit note")


def test_apostrophe_thousands_in_total_is_unreadable_total() -> None:
    """R-9.16: a total written with an apostrophe thousands separator is not read."""
    text = f"F001-9\nRUC {ISSUER}\nRUC {BUYER}\nImporte Total S/ 1'180.00"

    assert read_invoice(text, BUYER, TODAY) == PdfUnreadable("total")


def test_unsymbolled_candidate_next_to_a_not_total_line_is_unreadable_total() -> None:
    """R-9.16: an unsymbolled candidate fails the total even beside a cuota line."""
    text = f"F001-9\nRUC {ISSUER}\nRUC {BUYER}\nImporte Total: 118.00\nCuota 1 importe a pagar S/ 59.00"

    assert read_invoice(text, BUYER, TODAY) == PdfUnreadable("total")


def test_total_venta_is_no_label_and_unsymbolled_candidate_fails_total() -> None:
    """R-9.16: total venta is no label, so the unsymbolled Importe Total line fails."""
    text = f"F001-9\nRUC {ISSUER}\nRUC {BUYER}\nTotal Venta S/ 100.00\nImporte Total 118.00"

    assert read_invoice(text, BUYER, TODAY) == PdfUnreadable("total")


def test_two_agreeing_candidates_read_the_total() -> None:
    """R-9.16: two candidates that agree on the same total are read."""
    text = f"F001-9\nRUC {ISSUER}\nRUC {BUYER}\nImporte Total S/ 118.00\nTotal a pagar S/ 118.00"

    assert read_invoice(text, BUYER, TODAY) == PdfInvoice(
        doc="F001-9", kind="Factura", issuer=ISSUER, total=Decimal("118.00"), currency="PEN"
    )


def test_order_number_before_buyer_is_unreadable_buyer() -> None:
    """R-9.16: a long order number printed as a RUC makes three RUCs, so it fails on buyer."""
    text = f"F001-9\nRUC {ISSUER}\nPedido 20241234567\nRUC {BUYER}\nImporte Total: S/ 118.00"

    assert read_invoice(text, BUYER, TODAY) == PdfUnreadable("buyer")


def test_issuer_printed_after_buyer_is_unreadable_buyer() -> None:
    """R-9.16: with only two RUCs printed buyer-first, the second is not the buyer's."""
    text = f"F001-9\nRUC {BUYER}\nRUC {ISSUER}\nImporte Total: S/ 118.00"

    assert read_invoice(text, BUYER, TODAY) == PdfUnreadable("buyer")


def test_address_number_and_invoice_number_is_unreadable_number() -> None:
    """R-9.16: two distinct document-number matches in the text are not guessed."""
    text = (
        f"FACTURA ELECTRÓNICA F001-5\nDirección: B201-3\nRUC {ISSUER}\nRUC {BUYER}\nImporte Total: S/ 118.00"
    )

    assert read_invoice(text, BUYER, TODAY) == PdfUnreadable("number")


def test_guia_wording_in_invoice_title_is_unreadable_guia_or_invoice() -> None:
    """R-9.16: a guía phrase in the title with factura anywhere is ambiguous."""
    text = (
        f"RUC {ISSUER}\nCliente\nGuia de remision: T001-45\n"
        f"FACTURA ELECTRÓNICA F001-1\nRUC {BUYER}\nImporte Total: S/ 118.00"
    )

    assert read_pdf(text, BUYER, TODAY) == PdfUnreadable("guia or invoice")


def test_guia_citing_factura_is_unreadable_guia_or_invoice() -> None:
    """R-9.16: a guía title with the word factura anywhere is ambiguous."""
    text = "GUÍA DE REMISIÓN ELECTRÓNICA T001-45\nDoc. relacionado: Factura F001-1"

    assert read_pdf(text, BUYER, TODAY) == PdfUnreadable("guia or invoice")


def test_plain_guia_reads_its_number() -> None:
    """R-9.16: a plain guía title with a number and no invoice word reads as a guía."""
    text = f"GUÍA DE REMISIÓN ELECTRÓNICA T001-45\nRUC {BUYER}"

    assert read_pdf(text, BUYER, TODAY) == PdfGuia("T001-45")
