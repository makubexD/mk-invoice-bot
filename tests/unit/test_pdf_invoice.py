"""Reading an invoice or a guía from a PDF's text alone (R-9.16)."""

from __future__ import annotations

import time
from datetime import date
from decimal import Decimal

import pytest

from invoicebot.modules.expenses.pdf_invoice import (
    PdfGuia,
    PdfInvoice,
    PdfUnreadable,
    read_invoice,
    read_pdf,
    stated_currency,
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
    text = f"FACTURA F001-9\nRUC {ISSUER}\nRUC {BUYER}\nS/ 20.00\nS/ 5.00"

    assert read_invoice(text, BUYER, TODAY) == PdfUnreadable("total")


def test_no_ruc_is_unreadable_issuer() -> None:
    """R-9.16: a text with no RUC at all has no issuer."""
    text = "FACTURA F001-9\nImporte Total: S/ 30.00"

    assert read_invoice(text, BUYER, TODAY) == PdfUnreadable("issuer")


def test_owner_ruc_first_is_unreadable_buyer() -> None:
    """R-9.16: a PDF whose first RUC is the company's own is its sale, not a purchase."""
    text = f"FACTURA F001-9\nRUC {BUYER}\nRUC {OTHER}\nImporte Total: S/ 30.00"

    assert read_invoice(text, BUYER, TODAY) == PdfUnreadable("buyer")


def test_only_issuer_ruc_is_unreadable_issuer() -> None:
    """R-9.16: a text with a single RUC cannot tell issuer and buyer apart, so it fails on issuer."""
    text = f"FACTURA F001-9\nRUC {ISSUER}\nImporte Total: S/ 30.00"

    assert read_invoice(text, BUYER, TODAY) == PdfUnreadable("issuer")


def test_other_buyer_ruc_is_unreadable_buyer() -> None:
    """R-9.16: a different buyer RUC is not the company's, so it fails on buyer."""
    text = f"FACTURA F001-9\nRUC {ISSUER}\nRUC {OTHER}\nImporte Total: S/ 30.00"

    assert read_invoice(text, BUYER, TODAY) == PdfUnreadable("buyer")


def test_usd_text_gives_usd() -> None:
    """R-9.16: a dollar amount reads as USD."""
    text = f"FACTURA F001-9\nRUC {ISSUER}\nRUC {BUYER}\nImporte Total: US$ 350.50"

    assert read_invoice(text, BUYER, TODAY) == PdfInvoice(
        doc="F001-9", kind="Factura", issuer=ISSUER, total=Decimal("350.50"), currency="USD"
    )


def test_taxable_base_before_labelled_total_reads_the_total() -> None:
    """R-9.16: the taxable-base line is not the total; the labelled line is."""
    text = f"FACTURA F001-9\nRUC {ISSUER}\nRUC {BUYER}\nTotal Op. Gravada S/ 100.00\nImporte Total S/ 118.00"

    assert read_invoice(text, BUYER, TODAY) == PdfInvoice(
        doc="F001-9", kind="Factura", issuer=ISSUER, total=Decimal("118.00"), currency="PEN"
    )


def test_igv_line_alone_is_unreadable_total() -> None:
    """R-9.16: an IGV line is not the total, so no total is read."""
    text = f"FACTURA F001-9\nRUC {ISSUER}\nRUC {BUYER}\nTotal IGV: S/ 7.20"

    assert read_invoice(text, BUYER, TODAY) == PdfUnreadable("total")


def test_detraction_before_labelled_total_reads_the_total() -> None:
    """R-9.16: the detraction line is not the total; the labelled line is."""
    text = (
        f"FACTURA F001-9\nRUC {ISSUER}\nRUC {BUYER}\nMonto de detracción: S/ 120.00\n"
        "Importe Total S/ 1,000.00"
    )

    assert read_invoice(text, BUYER, TODAY) == PdfInvoice(
        doc="F001-9", kind="Factura", issuer=ISSUER, total=Decimal("1000.00"), currency="PEN"
    )


def test_advances_line_alone_is_unreadable_total() -> None:
    """R-9.16: an advances line is not the total, so no total is read."""
    text = f"FACTURA F001-9\nRUC {ISSUER}\nRUC {BUYER}\nTotal Anticipos S/ 50.00"

    assert read_invoice(text, BUYER, TODAY) == PdfUnreadable("total")


def test_bare_importe_header_is_not_a_total() -> None:
    """R-9.16: a bare Importe header is no total label."""
    text = f"FACTURA F001-9\nRUC {ISSUER}\nRUC {BUYER}\nImporte\n2 Tornillos S/ 40.00"

    assert read_invoice(text, BUYER, TODAY) == PdfUnreadable("total")


def test_two_different_labelled_totals_are_unreadable_total() -> None:
    """R-9.16: two different labelled totals are not guessed."""
    text = f"FACTURA F001-9\nRUC {ISSUER}\nRUC {BUYER}\nImporte Total S/ 100.00\nImporte Total S/ 118.00"

    assert read_invoice(text, BUYER, TODAY) == PdfUnreadable("total")


def test_same_labelled_total_twice_is_read() -> None:
    """R-9.16: the same labelled total repeated reads as one total."""
    text = f"FACTURA F001-9\nRUC {ISSUER}\nRUC {BUYER}\nImporte Total S/ 118.00\nTotal a pagar S/ 118.00"

    assert read_invoice(text, BUYER, TODAY) == PdfInvoice(
        doc="F001-9", kind="Factura", issuer=ISSUER, total=Decimal("118.00"), currency="PEN"
    )


def test_guia_citing_an_invoice_number_is_ambiguous() -> None:
    """R-9.16: a guía that cites an invoice number is ambiguous, not read."""
    text = "GUÍA DE REMISIÓN ELECTRÓNICA\nT001-45\nDoc. relacionado: F001-123"

    assert read_pdf(text, BUYER, TODAY) == PdfUnreadable("guia or invoice")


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
    text = f"FACTURA F001-9\nRUC {ISSUER}\nRUC {BUYER}\nSUB TOTAL VENTA S/ 1,000.00\nTOTAL S/ 1,180.00"

    assert read_invoice(text, BUYER, TODAY) == PdfUnreadable("total")


def test_label_line_with_only_a_detraction_below_is_unreadable_total() -> None:
    """R-9.16: the reader never takes the money from the line after the label."""
    text = f"FACTURA F001-9\nRUC {ISSUER}\nRUC {BUYER}\nIMPORTE TOTAL\nMonto detraccion S/ 94.40"

    assert read_invoice(text, BUYER, TODAY) == PdfUnreadable("total")


def test_label_line_without_money_is_unreadable_total() -> None:
    """R-9.16: a label line with no money on it reads no total."""
    text = f"FACTURA F001-9\nRUC {ISSUER}\nRUC {BUYER}\nIMPORTE TOTAL\nS/ 118.00"

    assert read_invoice(text, BUYER, TODAY) == PdfUnreadable("total")


def test_header_holding_a_label_over_a_money_line_is_unreadable_total() -> None:
    """R-9.16: a label in a column header with no money on its line reads no total."""
    text = f"FACTURA F001-9\nRUC {ISSUER}\nRUC {BUYER}\nValor venta Importe Total\nS/ 118.00"

    assert read_invoice(text, BUYER, TODAY) == PdfUnreadable("total")


def test_two_moneys_on_the_label_line_are_unreadable_total() -> None:
    """R-9.16: two moneys on the label line are not guessed."""
    text = f"FACTURA F001-9\nRUC {ISSUER}\nRUC {BUYER}\nImporte Total S/ 100.00 S/ 118.00"

    assert read_invoice(text, BUYER, TODAY) == PdfUnreadable("total")


def test_colon_after_label_reads_the_total_on_that_line() -> None:
    """R-9.16: IMPORTE TOTAL: S/ 118.00 reads 118.00."""
    text = f"FACTURA F001-9\nRUC {ISSUER}\nRUC {BUYER}\nIMPORTE TOTAL: S/ 118.00"

    assert read_invoice(text, BUYER, TODAY) == PdfInvoice(
        doc="F001-9", kind="Factura", issuer=ISSUER, total=Decimal("118.00"), currency="PEN"
    )


def test_word_between_the_label_and_money_is_unreadable_total() -> None:
    """R-9.16: the total line must be the label then one money and nothing else."""
    text = f"FACTURA F001-9\nRUC {ISSUER}\nRUC {BUYER}\nIMPORTE TOTAL FISCAL S/ 118.00"

    assert read_invoice(text, BUYER, TODAY) == PdfUnreadable("total")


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


def test_address_number_with_the_guia_number_is_unreadable_guia_number() -> None:
    """R-9.16: two guía numbers in the title (the guía's and an address) are not guessed."""
    text = f"GUÍA DE REMISIÓN ELECTRÓNICA T001-45\nDirección: Mz T101-5\nRUC {BUYER}"

    assert read_pdf(text, BUYER, TODAY) == PdfUnreadable("guia number")


def test_buyer_printed_third_is_unreadable_buyer() -> None:
    """R-9.16: the buyer RUC must be the second distinct RUC in the text."""
    text = f"FACTURA F001-9\nRUC {ISSUER}\nRUC {OTHER}\nRUC {BUYER}\nImporte Total: S/ 118.00"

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
    text = f"FACTURA F001-9\nRUC {ISSUER}\nRUC {BUYER}\nImporte Total S/ 1'180.00"

    assert read_invoice(text, BUYER, TODAY) == PdfUnreadable("total")


def test_unsymbolled_candidate_next_to_a_not_total_line_is_unreadable_total() -> None:
    """R-9.16: an unsymbolled candidate fails the total even beside a cuota line."""
    text = (
        f"FACTURA F001-9\nRUC {ISSUER}\nRUC {BUYER}\nImporte Total: 118.00\nCuota 1 importe a pagar S/ 59.00"
    )

    assert read_invoice(text, BUYER, TODAY) == PdfUnreadable("total")


def test_total_venta_is_no_label_and_unsymbolled_candidate_fails_total() -> None:
    """R-9.16: total venta is no label, so the unsymbolled Importe Total line fails."""
    text = f"FACTURA F001-9\nRUC {ISSUER}\nRUC {BUYER}\nTotal Venta S/ 100.00\nImporte Total 118.00"

    assert read_invoice(text, BUYER, TODAY) == PdfUnreadable("total")


def test_two_agreeing_candidates_read_the_total() -> None:
    """R-9.16: two candidates that agree on the same total are read."""
    text = f"FACTURA F001-9\nRUC {ISSUER}\nRUC {BUYER}\nImporte Total S/ 118.00\nTotal a pagar S/ 118.00"

    assert read_invoice(text, BUYER, TODAY) == PdfInvoice(
        doc="F001-9", kind="Factura", issuer=ISSUER, total=Decimal("118.00"), currency="PEN"
    )


def test_order_number_before_buyer_is_unreadable_buyer() -> None:
    """R-9.16: a long order number printed as a RUC makes three RUCs, so it fails on buyer."""
    text = f"FACTURA F001-9\nRUC {ISSUER}\nPedido 20241234567\nRUC {BUYER}\nImporte Total: S/ 118.00"

    assert read_invoice(text, BUYER, TODAY) == PdfUnreadable("buyer")


def test_issuer_printed_after_buyer_is_unreadable_buyer() -> None:
    """R-9.16: with only two RUCs printed buyer-first, the second is not the buyer's."""
    text = f"FACTURA F001-9\nRUC {BUYER}\nRUC {ISSUER}\nImporte Total: S/ 118.00"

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


def _invoice(total: str) -> str:
    """Return a factura text with the standard issuer and buyer and the given total line(s)."""
    return f"FACTURA F001-1\nRUC {ISSUER}\nRUC {BUYER}\n{total}"


def test_total_line_with_extra_words_is_unreadable_total() -> None:
    """R-9.16: a total line must be the label then one money and nothing else."""
    assert read_invoice(_invoice("TOTAL A PAGAR 59.00 EFECTIVO S/ 100.00"), BUYER, TODAY) == PdfUnreadable(
        "total"
    )


def test_total_line_with_change_after_the_money_is_unreadable_total() -> None:
    """R-9.16: change printed after the total's money is not read as the total."""
    assert read_invoice(
        _invoice("Importe Total: 1,180.00   Vuelto: S/ 20.00"), BUYER, TODAY
    ) == PdfUnreadable("total")


def test_total_label_with_collapsed_whitespace_reads_the_total() -> None:
    """R-9.16: whitespace inside the label is collapsed before the label search."""
    text = _invoice("IMPORTE  TOTAL\tS/ 118.00")

    assert read_invoice(text, BUYER, TODAY) == PdfInvoice(
        doc="F001-1", kind="Factura", issuer=ISSUER, total=Decimal("118.00"), currency="PEN"
    )


def test_negated_total_is_unreadable_total() -> None:
    """R-9.16: a total written with a minus sign is not read."""
    assert read_invoice(_invoice("IMPORTE TOTAL -S/ 1,180.00"), BUYER, TODAY) == PdfUnreadable("total")


def test_parenthesized_total_is_unreadable_total() -> None:
    """R-9.16: a total written in parentheses is not read."""
    assert read_invoice(_invoice("IMPORTE TOTAL (S/ 1,180.00)"), BUYER, TODAY) == PdfUnreadable("total")


def test_bare_total_line_competes_with_a_labelled_total() -> None:
    """R-9.16: a bare TOTAL line with a money competes with the labelled total, so it is refused."""
    text = _invoice("TOTAL S/ 5,000.00\n...importe total S/ 10,000.00")

    assert read_invoice(text, BUYER, TODAY) == PdfUnreadable("total")


def test_bare_total_competing_with_an_en_soles_total_is_unreadable_total() -> None:
    """R-9.16: a bare TOTAL line with a money is refused, and an en soles total is no candidate."""
    text = _invoice("TOTAL US$ 100.00\nImporte total en soles S/ 375.00")

    assert read_invoice(text, BUYER, TODAY) == PdfUnreadable("total")


def test_statement_title_is_unreadable_number() -> None:
    """R-9.16: a statement whose title names no factura or boleta is not read as an invoice."""
    text = f"ESTADO DE CUENTA\nCliente RUC {BUYER}\nImporte Total: S/ 118.00"

    assert read_invoice(text, BUYER, TODAY) == PdfUnreadable("number")


def test_quote_referencing_an_earlier_factura_is_unreadable_number() -> None:
    """R-9.16: a quotation whose title is not a factura is not read, even citing an earlier one."""
    text = (
        "COTIZACIÓN\nProveedor Uno\n"
        f"RUC {ISSUER}\nCliente RUC {BUYER}\n"
        "Ítem 1\n2 Tornillos S/ 40.00\nVálida 30 días\nTérminos\n"
        "Ref. factura anterior F001-99\nImporte Total: S/ 80.00"
    )

    assert read_invoice(text, BUYER, TODAY) == PdfUnreadable("number")


def test_serie_and_numero_labels_are_unreadable_number() -> None:
    """R-9.16: Serie and Numero labels with no joined series-number are not read."""
    text = (
        f"FACTURA ELECTRÓNICA\nSerie: F001 Numero: 777\nRUC {ISSUER}\nRUC {BUYER}\nImporte Total: S/ 118.00"
    )

    assert read_invoice(text, BUYER, TODAY) == PdfUnreadable("number")


def test_glued_ruc_label_is_read_as_the_issuer() -> None:
    """R-9.16: an issuer RUC glued to its RUC label is read, not part of a longer number."""
    text = f"FACTURA ELECTRÓNICA F001-1\nRUC{ISSUER}\nCliente RUC {BUYER}\nImporte Total: S/ 118.00"

    assert read_invoice(text, BUYER, TODAY) == PdfInvoice(
        doc="F001-1", kind="Factura", issuer=ISSUER, total=Decimal("118.00"), currency="PEN"
    )


def test_ruc_on_a_transportista_line_is_never_the_issuer() -> None:
    """R-9.16: a first party RUC on a Transportista line is refused as issuer, never swapped."""
    text = f"FACTURA F001-1\nTransportista RUC {ISSUER}\nRUC {BUYER}\nImporte Total: S/ 118.00"

    assert read_invoice(text, BUYER, TODAY) == PdfUnreadable("issuer")


def test_two_guia_numbers_in_the_title_are_unreadable_guia_number() -> None:
    """R-9.16: two different guía numbers in the title are not guessed."""
    text = f"GUÍA DE REMISIÓN ELECTRÓNICA\nGuia remitente: EG01-5\nV001-9\nRUC {BUYER}"

    assert read_pdf(text, BUYER, TODAY) == PdfUnreadable("guia number")


def test_guia_citing_a_letter_spaced_factura_is_ambiguous() -> None:
    """R-9.16: a guía that cites an invoice number is ambiguous even when the word is letter-spaced."""
    text = "GUÍA DE REMISIÓN ELECTRÓNICA EG01-5\nF A C T U R A F001-1"

    assert read_pdf(text, BUYER, TODAY) == PdfUnreadable("guia or invoice")


def test_guia_citing_an_abbreviated_factura_is_ambiguous() -> None:
    """R-9.16: a guía that cites a document number is ambiguous even with an abbreviated factura label."""
    text = "GUÍA DE REMISIÓN ELECTRÓNICA EG01-5\nFACT. F001-1"

    assert read_pdf(text, BUYER, TODAY) == PdfUnreadable("guia or invoice")


def test_title_spelling_out_its_number_is_unreadable_number() -> None:
    """R-9.16: a title with Serie/Numero words may hide the real number behind a related one: refused."""
    text = (
        f"FACTURA ELECTRÓNICA\nSerie: F001 Número: 00000777\nRUC {ISSUER}\nRUC {BUYER}\n"
        "Documento relacionado: F001-45\nImporte Total: S/ 500.00"
    )

    assert read_invoice(text, BUYER, TODAY) == PdfUnreadable("number")


_RIVAL_TITLE = (
    f"ACME SERVICIOS S.A.C.\nRUC: {ISSUER}\nFACTURA ELECTRONICA\nF001-00000123\n"
    f"Senor(es): COMPRADOR SAC\nRUC: {BUYER}\n"
)


@pytest.mark.parametrize(
    "body",
    [
        "Op. Gravada S/ 1,000.00\nIGV 18% S/ 180.00\nMonto total S/ 1,180.00\nDetraccion 12% S/ 141.60\n"
        "Importe a pagar S/ 1,038.40",
        "OP. GRAVADA S/ 1,000.00\nIGV S/ 180.00\nTOTAL C/IGV S/ 1,180.00\nRetencion 3% S/ 35.40\n"
        "TOTAL A PAGAR S/ 1,144.60",
        "Valor de venta S/ 1,000.00\nIGV S/ 180.00\nPrecio de venta total S/ 1,180.00\n"
        "Importe a pagar S/ 590.00",
        "Moneda: DOLARES AMERICANOS\nMonto total US$ 1,180.00\nTipo de cambio 3.70\n"
        "Total a pagar S/ 4,366.00",
    ],
)
def test_total_under_another_label_that_disagrees_is_unreadable_total(body: str) -> None:
    """R-9.16: a total under an unlisted label that differs from the labelled line is refused."""
    assert read_invoice(_RIVAL_TITLE + body, BUYER, TODAY) == PdfUnreadable("total")


def test_subtotal_line_does_not_compete_with_the_total() -> None:
    """R-9.16: a subtotal line is no rival, the labelled total is read."""
    body = "Sub total S/ 1,000.00\nIGV S/ 180.00\nImporte Total: S/ 1,180.00"

    result = read_invoice(_RIVAL_TITLE + body, BUYER, TODAY)

    assert isinstance(result, PdfInvoice)
    assert result.total == Decimal("1180.00")


_STEP11_ISSUER = "20999999991"
_STEP11_BUYER = "20100000001"
_STEP11_HEADER = (
    "ACME SERVICIOS S.A.C.\n"
    f"RUC: {_STEP11_ISSUER}\n"
    "FACTURA ELECTRONICA\n"
    "F001-00000123\n"
    "Senor(es): COMPRADOR SAC\n"
    f"RUC: {_STEP11_BUYER}\n"
)


def test_total_label_mid_line_after_text_is_unreadable_total() -> None:
    """R-9.16: text before a total label refuses the whole read of the total."""
    body = "Valor venta S/ 1,180.00\nFondo de garantia 5% del importe total: S/ 59.00"

    assert read_invoice(_STEP11_HEADER + body, _STEP11_BUYER, TODAY) == PdfUnreadable("total")


def test_total_label_after_a_purchase_order_is_unreadable_total() -> None:
    """R-9.16: a total label preceded by another field on its line refuses the total."""
    body = "Orden de compra 4500 importe total: S/ 5.00"

    assert read_invoice(_STEP11_HEADER + body, _STEP11_BUYER, TODAY) == PdfUnreadable("total")


def test_payable_total_beside_a_deduction_is_no_candidate() -> None:
    """R-9.16: with a deduction line, only importe total or total general is a candidate."""
    body = "Importe Total (IGV incluido): S/ 1,180.00\nDetraccion 12%: S/ 141.60\nTotal a pagar: S/ 1,038.40"

    assert read_invoice(_STEP11_HEADER + body, _STEP11_BUYER, TODAY) == PdfUnreadable("total")


def test_payable_total_beside_a_retention_is_no_candidate() -> None:
    """R-9.16: with a retention line, a total a pagar line is no candidate, so no total is read."""
    body = "Precio de venta S/ 1,180.00\nRetencion 3% S/ 35.40\nTotal a pagar: S/ 1,144.60"

    assert read_invoice(_STEP11_HEADER + body, _STEP11_BUYER, TODAY) == PdfUnreadable("total")


def test_total_line_with_a_money_less_amount_is_unreadable_total() -> None:
    """R-9.16: a total word with a money-less amount refuses the whole total read."""
    body = "Importe Total: S/ 1,180.00\nTOTAL 1,180.00"

    assert read_invoice(_STEP11_HEADER + body, _STEP11_BUYER, TODAY) == PdfUnreadable("total")


def test_total_word_with_its_money_on_the_next_line_competes() -> None:
    """R-9.16: a total word whose money is on the next non-blank line competes with the labelled total."""
    body = "TOTAL\nS/ 1,180.00\nTotal a pagar: S/ 1,038.40"

    assert read_invoice(_STEP11_HEADER + body, _STEP11_BUYER, TODAY) == PdfUnreadable("total")


@pytest.mark.parametrize(
    "igv_line",
    [
        "Total IGV: S/ 180.00",
        "IGV Total: S/ 180.00",
    ],
)
def test_plain_tax_line_does_not_compete_with_the_labelled_total(igv_line: str) -> None:
    """R-9.16: a plain total IGV or IGV total tax line does not compete; the labelled total is read."""
    body = f"Op. Gravada: S/ 1,000.00\n{igv_line}\nImporte Total: S/ 1,180.00"

    result = read_invoice(_STEP11_HEADER + body, _STEP11_BUYER, TODAY)

    assert isinstance(result, PdfInvoice)
    assert result.total == Decimal("1180.00")


@pytest.mark.parametrize(
    "body",
    [
        "Total incl. IGV: S/ 1,180.00\nRet. 3%: S/ 35.40\nTotal a pagar: S/ 1,144.60",
        "Total inc IGV: US$ 100.00\nImporte total: S/ 370.00",
        "Total + IGV: S/ 1,180.00\nImporte total: S/ 1,000.00",
        "IGV S/ 180.00   TOTAL S/ 1,180.00\nImporte total: S/ 1,000.00",
    ],
)
def test_igv_line_with_total_word_and_money_competes(body: str) -> None:
    """R-9.16: an igv line with a total word and a money competes unless it is a plain tax line."""
    assert read_invoice(_STEP11_HEADER + body, _STEP11_BUYER, TODAY) == PdfUnreadable("total")


@pytest.mark.parametrize(
    "igv_line",
    [
        "Total IGV incluido: S/ 180.00",
        "Total IGV inc.: S/ 180.00",
        "Total IGV incluye: S/ 180.00",
        "Total con IGV: S/ 180.00",
        "Total c/igv: S/ 180.00",
    ],
)
def test_igv_line_with_includes_word_competes_with_the_labelled_total(igv_line: str) -> None:
    """R-9.16: an igv line that is not a plain tax line competes with the labelled total."""
    body = f"{igv_line}\nImporte Total: S/ 1,180.00"

    assert read_invoice(_STEP11_HEADER + body, _STEP11_BUYER, TODAY) == PdfUnreadable("total")


def test_total_label_en_dolares_competes_with_a_soles_total() -> None:
    """R-9.16: a total label naming dolares is not dropped and competes with a soles total."""
    body = "Importe total en dolares: US$ 100.00\nTotal a pagar: S/ 370.00"

    assert read_invoice(_STEP11_HEADER + body, _STEP11_BUYER, TODAY) == PdfUnreadable("total")


def test_moneda_dolares_disagreeing_with_a_soles_total_is_unreadable_total() -> None:
    """R-9.16: a Moneda line naming dolares that disagrees with the read currency refuses the total."""
    body = "Moneda: DOLARES\nImporte Total: S/ 100.00"

    assert read_invoice(_STEP11_HEADER + body, _STEP11_BUYER, TODAY) == PdfUnreadable("total")


@pytest.mark.parametrize("split_ruc", ["20 999 999 991", "20.555.555.551"])
def test_split_ruc_like_group_next_to_two_rucs_is_unreadable_buyer(split_ruc: str) -> None:
    """R-9.16: eleven digits split by spaces or dots count as a third RUC-like group."""
    body = f"Referencia: {split_ruc}\nImporte Total: S/ 118.00"

    assert read_invoice(_STEP11_HEADER + body, _STEP11_BUYER, TODAY) == PdfUnreadable("buyer")


@pytest.mark.parametrize("word", ["Transportes", "Transporte", "OSE", "Proveedor de servicios electronicos"])
def test_forbidden_issuer_word_on_the_issuer_line_is_unreadable_issuer(word: str) -> None:
    """R-9.16: a first RUC on a transportes, transporte, ose or PSE line fails as issuer."""
    text = (
        "ACME SERVICIOS S.A.C.\n"
        f"{word} RUC: {_STEP11_ISSUER}\n"
        "FACTURA ELECTRONICA\n"
        "F001-00000123\n"
        "Senor(es): COMPRADOR SAC\n"
        f"RUC: {_STEP11_BUYER}\n"
        "Importe Total: S/ 118.00"
    )

    assert read_invoice(text, _STEP11_BUYER, TODAY) == PdfUnreadable("issuer")


def test_second_invoice_number_below_the_title_is_unreadable_number() -> None:
    """R-9.16: another document number anywhere in the text than the title's refuses the number."""
    body = "Importe Total: S/ 118.00\n" + "\n".join(["Relleno"] * 3) + "\nF001-00000456"

    assert read_invoice(_STEP11_HEADER + body, _STEP11_BUYER, TODAY) == PdfUnreadable("number")


@pytest.mark.parametrize(
    "doc_line",
    [
        "Factura de anticipo: F001-00000123",
        "Documento relacionado: F001-00000123",
        "Referencia: F001-00000123",
        "Comprobante que modifica: F001-00000123",
    ],
)
def test_title_line_naming_a_related_document_is_unreadable_number(doc_line: str) -> None:
    """R-9.16: a title line holding the number as an advance, related, reference or modifying doc refuses."""
    text = (
        "ACME SERVICIOS S.A.C.\n"
        f"RUC: {_STEP11_ISSUER}\n"
        "FACTURA ELECTRONICA\n"
        f"{doc_line}\n"
        "Senor(es): COMPRADOR SAC\n"
        f"RUC: {_STEP11_BUYER}\n"
        "Importe Total: S/ 118.00"
    )

    assert read_invoice(text, _STEP11_BUYER, TODAY) == PdfUnreadable("number")


def test_advance_number_in_title_with_the_real_number_after_the_title_is_unreadable_number() -> None:
    """R-9.16: an advance invoice number in the title is refused even when the real one is below line 8."""
    text = (
        "ACME SERVICIOS S.A.C.\n"
        f"RUC: {_STEP11_ISSUER}\n"
        "FACTURA ELECTRONICA\n"
        "Factura de anticipo: F001-00000099\n"
        "Senor(es): COMPRADOR SAC\n"
        f"RUC: {_STEP11_BUYER}\n"
        "Relleno uno\n"
        "Relleno dos\n"
        "Relleno tres\n"
        "F001-00000123\n"
        "Importe Total: S/ 118.00"
    )

    assert read_invoice(text, _STEP11_BUYER, TODAY) == PdfUnreadable("number")


def test_guia_title_with_transportista_is_unreadable_guia_number() -> None:
    """R-9.16: a guía title naming a transportista refuses its number."""
    text = f"GUÍA DE REMISIÓN ELECTRÓNICA\nTransportista: TRANSPORTES UNO\nEG01-0000005\nRUC {_STEP11_BUYER}"

    assert read_pdf(text, _STEP11_BUYER, TODAY) == PdfUnreadable("guia number")


def test_all_zero_guia_number_is_unreadable_guia_number() -> None:
    """R-9.16: an all-zero guía number is refused."""
    text = f"GUÍA DE REMISIÓN ELECTRÓNICA EG01-00000000\nRUC {_STEP11_BUYER}"

    assert read_pdf(text, _STEP11_BUYER, TODAY) == PdfUnreadable("guia number")


@pytest.mark.parametrize(
    "item_line",
    [
        "1 NIU 2 500.00 1000.00",
        "Cta. Banco de la Nacion 00 123 456789",
    ],
)
def test_non_ruc_split_number_line_reads_the_invoice(item_line: str) -> None:
    """R-9.16: a split group without a RUC prefix or with a money shape is ignored."""
    text = _STEP11_HEADER + f"{item_line}\nImporte Total: S/ 118.00"

    assert read_invoice(text, _STEP11_BUYER, TODAY) == PdfInvoice(
        doc="F001-123", kind="Factura", issuer=_STEP11_ISSUER, total=Decimal("118.00"), currency="PEN"
    )


def test_split_issuer_ruc_is_never_returned_as_issuer() -> None:
    """R-9.16: a split RUC group is never returned as the issuer."""
    text = (
        "ACME SERVICIOS S.A.C.\n"
        "R.U.C. 20.999.999.991\n"
        "FACTURA ELECTRONICA\n"
        "F001-00000123\n"
        "Senor(es): COMPRADOR SAC\n"
        f"RUC: {_STEP11_BUYER}\n"
        "Importe Total: S/ 118.00"
    )

    assert read_invoice(text, _STEP11_BUYER, TODAY) == PdfUnreadable("issuer")


def test_item_row_with_no_issuer_ruc_is_unreadable_issuer() -> None:
    """R-9.16: an item row split group is ignored, so the issuer RUC is missing."""
    text = (
        "FACTURA ELECTRONICA\n"
        "F001-00000123\n"
        "Senor(es): COMPRADOR SAC\n"
        f"RUC: {_STEP11_BUYER}\n"
        "1 NIU 2 500.00 1000.00\n"
        "Importe Total: S/ 118.00"
    )

    assert read_invoice(text, _STEP11_BUYER, TODAY) == PdfUnreadable("issuer")


def test_guia_title_line_with_related_number_is_unreadable_guia_number() -> None:
    """R-9.16: a title line naming a related document refuses its guía number."""
    text = (
        "GUÍA DE REMISIÓN ELECTRÓNICA\n"
        "Documento relacionado: EG01-00000055\n"
        "V001-00000045\n"
        f"RUC {_STEP11_BUYER}"
    )

    assert read_pdf(text, _STEP11_BUYER, TODAY) == PdfUnreadable("guia number")


def test_guia_title_line_with_remitente_referencia_is_unreadable_guia_number() -> None:
    """R-9.16: a title line naming a remitente or referencia refuses its guía number."""
    text = f"GUÍA DE REMISIÓN ELECTRÓNICA\nGuia remitente referencia EG01-00000055\nRUC {_STEP11_BUYER}"

    assert read_pdf(text, _STEP11_BUYER, TODAY) == PdfUnreadable("guia number")


def test_plain_guia_remitente_title_reads_its_number() -> None:
    """R-9.16: a plain guía remitente title line with its own number reads."""
    text = f"GUÍA DE REMISIÓN REMITENTE EG01-0000005\nRUC {_STEP11_BUYER}"

    assert read_pdf(text, _STEP11_BUYER, TODAY) == PdfGuia("EG01-5")


@pytest.mark.parametrize(
    "moneda_line",
    [
        "Moneda: DOLAR AMERICANO",
        "Moneda: USD",
        "Moneda: DOLARES",
        "Moneda: US$",
        "Moneda: DOLLAR",
        "Moneda: DOLLARS",
    ],
)
def test_moneda_dollar_word_disagreeing_with_a_soles_total_is_unreadable_total(moneda_line: str) -> None:
    """R-9.16: a moneda line naming dollars disagrees with a soles total."""
    body = f"{moneda_line}\nImporte Total: S/ 100.00"

    assert read_invoice(_STEP11_HEADER + body, _STEP11_BUYER, TODAY) == PdfUnreadable("total")


@pytest.mark.parametrize("moneda_line", ["Moneda: SOL", "Moneda: SOLES", "Moneda: PEN"])
def test_moneda_soles_word_disagreeing_with_a_dollar_total_is_unreadable_total(moneda_line: str) -> None:
    """R-9.16: a moneda line naming soles disagrees with a dollar total."""
    body = f"{moneda_line}\nImporte Total: US$ 100.00"

    assert read_invoice(_STEP11_HEADER + body, _STEP11_BUYER, TODAY) == PdfUnreadable("total")


def test_pse_authorization_ruc_is_not_the_issuer() -> None:
    """R-9.16: a RUC on an authorized PSE line is no party RUC, so the issuer stays absent."""
    text = (
        "ACME SERVICIOS S.A.C.\n"
        "Autorizado mediante PSE NUBEFACT RUC 20600000001\n"
        "FACTURA ELECTRONICA\n"
        "F001-00000123\n"
        "Senor(es): COMPRADOR SAC\n"
        f"RUC: {_STEP11_BUYER}\n"
        "Importe Total: S/ 118.00"
    )

    assert read_invoice(text, _STEP11_BUYER, TODAY) == PdfUnreadable("issuer")


def test_representacion_ruc_is_a_party_ruc() -> None:
    """R-9.16: a RUC on a representacion line is a party RUC, so a buyer-first text fails on buyer."""
    text = (
        "AGENCIA DE ADUANA SAC\n"
        "FACTURA ELECTRONICA\n"
        "F001-00000123\n"
        "Senor(es): COMPRADOR SAC\n"
        f"RUC: {_STEP11_BUYER}\n"
        "Representacion impresa emitida por EMPRESA SAC RUC 20999999991\n"
        "Importe Total: S/ 118.00"
    )

    assert read_invoice(text, _STEP11_BUYER, TODAY) == PdfUnreadable("buyer")


def test_authorized_resolution_ruc_counts_toward_three_rucs() -> None:
    """R-9.16: a RUC on an autorizado or resolucion line still counts, so three RUCs fail on buyer."""
    text = (
        "EMPRESA SAC RUC 20999999991 Autorizado mediante Resolucion 0340050005315\n"
        "FACTURA ELECTRONICA\n"
        "F001-00000123\n"
        "Senor(es): COMPRADOR SAC\n"
        f"RUC: {_STEP11_BUYER}\n"
        "NUBEFACT SA 20600000001\n"
        "Importe Total: S/ 118.00"
    )

    assert read_invoice(text, _STEP11_BUYER, TODAY) == PdfUnreadable("buyer")


def test_guia_electronica_remitente_title_reads_its_number() -> None:
    """R-9.16: a guía electronica remitente title line with its own number reads."""
    text = f"GUÍA DE REMISIÓN ELECTRÓNICA REMITENTE EG01-00000055\nRUC {_STEP11_BUYER}"

    assert read_pdf(text, _STEP11_BUYER, TODAY) == PdfGuia("EG01-55")


def test_moneda_line_reads_only_the_text_right_after_it() -> None:
    """R-9.16: on a moneda line only the text right after moneda is read, so a later US$ is ignored."""
    body = "Moneda: SOLES  Tipo de cambio US$ 1 = S/ 3.70\nImporte Total: S/ 100.00"

    result = read_invoice(_STEP11_HEADER + body, _STEP11_BUYER, TODAY)

    assert isinstance(result, PdfInvoice)
    assert result.total == Decimal("100.00")
    assert result.currency == "PEN"


def test_total_word_line_with_bare_digits_refuses_the_total() -> None:
    """R-9.16: a total-word line with a bare two-or-more digit run refuses the total."""
    body = "Importe Total: S/ 1,180.00\nTOTAL 1038"

    assert read_invoice(_STEP11_HEADER + body, _STEP11_BUYER, TODAY) == PdfUnreadable("total")


def test_first_party_ruc_on_a_cliente_line_is_unreadable_issuer() -> None:
    """R-9.16: the first party RUC on a cliente line refuses as issuer, never swapped with a later RUC."""
    text = (
        "FACTURA ELECTRONICA F001-00000123\n"
        f"Cliente: OWNER RUC {_STEP11_BUYER}\n"
        "Almacen destino RUC 20555555551\n"
        "Importe Total: S/ 1,000.00"
    )

    assert read_invoice(text, _STEP11_BUYER, TODAY) == PdfUnreadable("issuer")


def test_total_word_two_lines_above_its_money_is_unreadable_total() -> None:
    """R-9.16: a total-word line whose next non-blank line has no money or bare amount refuses the total."""
    body = "TOTAL\nSOLES\nS/ 1,180.00\nImporte Total: S/ 1,000.00"

    assert read_invoice(_STEP11_HEADER + body, _STEP11_BUYER, TODAY) == PdfUnreadable("total")


def test_hyphenated_split_ruc_next_to_two_rucs_is_unreadable_buyer() -> None:
    """R-9.16: eleven digits split by hyphens count as a third RUC-like group."""
    body = "Referencia: 20-55555555-1\nImporte Total: S/ 118.00"

    assert read_invoice(_STEP11_HEADER + body, _STEP11_BUYER, TODAY) == PdfUnreadable("buyer")


def test_split_ruc_after_a_discarded_hyphenated_group_is_unreadable_buyer() -> None:
    """R-9.16: a RUC-like group overlapping a discarded hyphenated group still counts."""
    body = "Ref: 123-20 555 555 551\nImporte Total: S/ 118.00"

    assert read_invoice(_STEP11_HEADER + body, _STEP11_BUYER, TODAY) == PdfUnreadable("buyer")


def test_split_ruc_inside_a_discarded_twelve_digit_group_is_unreadable_buyer() -> None:
    """R-9.16: a RUC-like group inside a twelve-digit hyphenated group still counts."""
    body = "Ref: 1-20-55555555-1\nImporte Total: S/ 118.00"

    assert read_invoice(_STEP11_HEADER + body, _STEP11_BUYER, TODAY) == PdfUnreadable("buyer")


def test_total_de_cuotas_count_line_does_not_compete_with_the_total() -> None:
    """R-9.16: a ``Total de Cuotas : 1`` count line is no rival total, so the Importe Total line is read."""
    text = (
        f"FACTURA ELECTRONICA F001-9\nRUC {ISSUER}\nRUC {BUYER}\nSub Total Ventas : S/ 100.00\n"
        "Importe Total : S/ 118.00\nTotal de Cuotas : 1\nEsta es una representación impresa"
    )

    assert read_invoice(text, BUYER, TODAY) == PdfInvoice(
        doc="F001-9", kind="Factura", issuer=ISSUER, total=Decimal("118.00"), currency="PEN"
    )


def test_total_de_cuotas_with_two_digit_count_does_not_compete() -> None:
    """R-9.16: a two-digit installment count is no rival total either."""
    text = (
        f"FACTURA ELECTRONICA F001-9\nRUC {ISSUER}\nRUC {BUYER}\nImporte Total : S/ 118.00\n"
        "Total de Cuotas : 12\nEsta es una representación impresa"
    )

    assert read_invoice(text, BUYER, TODAY) == PdfInvoice(
        doc="F001-9", kind="Factura", issuer=ISSUER, total=Decimal("118.00"), currency="PEN"
    )


def test_total_label_sharing_a_line_with_cuotas_still_refuses_the_read() -> None:
    """R-9.16: a total label line that also names cuotas is not skipped; the read stays refused."""
    text = (
        f"FACTURA F001-9\nRUC {ISSUER}\nRUC {BUYER}\nImporte Total : S/ 118.00   Cuotas: 1\n"
        "Total a pagar : S/ 100.00"
    )

    assert read_invoice(text, BUYER, TODAY) == PdfUnreadable("total")


def test_importe_en_letras_line_does_not_compete_with_the_total() -> None:
    """R-9.16: an ``IMPORTE EN LETRAS`` words line is no rival total, so the Importe Total line is read."""
    text = (
        f"FACTURA F001-9\nRUC {ISSUER}\nRUC {BUYER}\n"
        "IMPORTE EN LETRAS: SON CIENTO VEINTE CON 00/100 SOLES\nImporte Total: S/ 120.00"
    )

    assert read_invoice(text, BUYER, TODAY) == PdfInvoice(
        doc="F001-9", kind="Factura", issuer=ISSUER, total=Decimal("120.00"), currency="PEN"
    )


def test_importe_en_letras_header_alone_does_not_compete_with_the_total() -> None:
    """R-9.16: an ``IMPORTE EN LETRAS`` header with its words on the next line is no rival total."""
    text = (
        f"FACTURA F001-9\nRUC {ISSUER}\nRUC {BUYER}\n"
        "IMPORTE EN LETRAS\nSON CIENTO VEINTE CON 00/100 SOLES\nImporte Total: S/ 120.00"
    )

    assert read_invoice(text, BUYER, TODAY) == PdfInvoice(
        doc="F001-9", kind="Factura", issuer=ISSUER, total=Decimal("120.00"), currency="PEN"
    )


def test_importe_en_letras_header_without_labelled_total_is_unreadable_total() -> None:
    """R-9.16: an ``IMPORTE EN LETRAS`` header without a labelled total does not make the read succeed."""
    text = (
        f"FACTURA F001-9\nRUC {ISSUER}\nRUC {BUYER}\n"
        "IMPORTE EN LETRAS\nSON CIENTO VEINTE CON 00/100 SOLES\nS/ 20.00\nS/ 5.00"
    )

    assert read_invoice(text, BUYER, TODAY) == PdfUnreadable("total")


def test_importe_en_letras_line_holding_a_money_competes_with_the_total() -> None:
    """R-9.16: an ``IMPORTE EN LETRAS`` line that also holds a money competes with Importe Total."""
    text = (
        f"FACTURA F001-9\nRUC {ISSUER}\nRUC {BUYER}\n"
        "IMPORTE EN LETRAS: SON CIENTO VEINTE CON 00/100 SOLES   TOTAL S/ 999.00\n"
        "Importe Total: S/ 120.00"
    )

    assert read_invoice(text, BUYER, TODAY) == PdfUnreadable("total")


def test_split_series_and_number_lines_read_the_doc() -> None:
    """R-9.16: a series line directly followed by its number line joins into the document number."""
    text = f"FACTURA ELECTRÓNICA\nF001\n00001234\nRUC {ISSUER}\nRUC {BUYER}\nImporte Total: S/ 50.00"

    assert read_invoice(text, BUYER, TODAY) == PdfInvoice(
        doc="F001-1234", kind="Factura", issuer=ISSUER, total=Decimal("50.00"), currency="PEN"
    )


def test_split_series_and_number_with_dash_reads_the_doc() -> None:
    """R-9.16: a split number line written with a leading dash joins into the document number."""
    text = f"FACTURA ELECTRÓNICA\nF001\n- 00001234\nRUC {ISSUER}\nRUC {BUYER}\nImporte Total: S/ 50.00"

    assert read_invoice(text, BUYER, TODAY) == PdfInvoice(
        doc="F001-1234", kind="Factura", issuer=ISSUER, total=Decimal("50.00"), currency="PEN"
    )


def test_split_series_and_number_with_n_degree_reads_the_doc() -> None:
    """R-9.16: a split number line written with an N° prefix joins into the document number."""
    text = f"FACTURA ELECTRÓNICA\nF001\nN° 00001234\nRUC {ISSUER}\nRUC {BUYER}\nImporte Total: S/ 50.00"

    assert read_invoice(text, BUYER, TODAY) == PdfInvoice(
        doc="F001-1234", kind="Factura", issuer=ISSUER, total=Decimal("50.00"), currency="PEN"
    )


def test_split_series_without_number_line_is_unreadable_number() -> None:
    """R-9.16: a series line with no digits line below it is not guessed."""
    text = f"FACTURA\nF001\nRUC {ISSUER}\nRUC {BUYER}\nImporte Total: S/ 50.00"

    assert read_invoice(text, BUYER, TODAY) == PdfUnreadable("number")


def test_split_series_with_number_not_directly_below_is_unreadable_number() -> None:
    """R-9.16: a digits line below another non-blank line is not joined to the series above it."""
    text = f"FACTURA\nF001\nCliente\n00001234\nRUC {ISSUER}\nRUC {BUYER}\nImporte Total: S/ 50.00"

    assert read_invoice(text, BUYER, TODAY) == PdfUnreadable("number")


def test_two_different_split_series_and_number_pairs_are_unreadable_number() -> None:
    """R-9.16: two different split series-number pairs in the text are not guessed."""
    text = (
        "FACTURA ELECTRÓNICA\nF001\n00001234\n"
        f"RUC {ISSUER}\nRUC {BUYER}\nImporte Total: S/ 50.00\n"
        "B001\n00009999"
    )

    assert read_invoice(text, BUYER, TODAY) == PdfUnreadable("number")


def test_split_boleta_series_and_single_digit_number_reads_boleta() -> None:
    """R-9.16: a split boleta series and number line reads as a boleta."""
    text = f"BOLETA\nB001\n7\nRUC {ISSUER}\nRUC {BUYER}\nImporte Total: S/ 30.00"

    assert read_invoice(text, BUYER, TODAY) == PdfInvoice(
        doc="B001-7", kind="Boleta", issuer=ISSUER, total=Decimal("30.00"), currency="PEN"
    )


def test_read_pdf_joins_split_series_and_number() -> None:
    """R-9.16: read_pdf also reads an invoice whose series and number are split over two lines."""
    text = f"FACTURA ELECTRÓNICA\nF001\n00001234\nRUC {ISSUER}\nRUC {BUYER}\nImporte Total: S/ 50.00"

    assert read_pdf(text, BUYER, TODAY) == PdfInvoice(
        doc="F001-1234", kind="Factura", issuer=ISSUER, total=Decimal("50.00"), currency="PEN"
    )


@pytest.mark.parametrize(
    "title",
    [
        "FACTURA ELECTRONICA\nF001\n12\nN° 00001234",
        "FACTURA ELECTRONICA\nF001\n\n\n\n1",
        "FACTURA ELECTRONICA\nF001\n-\n\n7",
    ],
    ids=["two-digits-lines", "blank-lines-between", "lone-dash-line"],
)
def test_too_loose_split_series_join_is_unreadable_number(title: str) -> None:
    """R-9.16: a second digits line, blank lines or a lone dash line stop the series-number join."""
    text = f"{title}\nRUC {ISSUER}\nRUC {BUYER}\nImporte Total: S/ 50.00"

    assert read_invoice(text, BUYER, TODAY) == PdfUnreadable("number")


def test_guia_split_series_line_is_not_joined_and_unreadable_guia_number() -> None:
    """R-9.16: a guía series line is never joined with the digits line below it."""
    text = "GUIA DE REMISION ELECTRONICA\nEG01\n123"

    assert read_pdf(text, BUYER, TODAY) == PdfUnreadable("guia number")


def test_title_with_its_doc_does_not_join_a_table_item_code_and_quantity() -> None:
    """R-9.16: an item code alone above a quantity is not joined when the title already has its doc."""
    text = f"FACTURA F001-9\nRUC {ISSUER}\nRUC {BUYER}\nCodigo\nE100\n2\nImporte Total: S/ 50.00"

    assert read_invoice(text, BUYER, TODAY) == PdfInvoice(
        doc="F001-9", kind="Factura", issuer=ISSUER, total=Decimal("50.00"), currency="PEN"
    )


def test_foreign_invoice_without_series_or_ruc_is_unreadable_foreign() -> None:
    """R-9.16: read_invoice refuses an English invoice with no series-number and no RUC as foreign."""
    text = "INVOICE INV-2026-0042\nAcme Ltd, 12 High Street, London\nTotal due: USD 300.00"

    assert read_invoice(text, BUYER, TODAY) == PdfUnreadable("foreign invoice")


def test_foreign_invoice_read_pdf_is_unreadable_foreign() -> None:
    """R-9.16: read_pdf routes a foreign invoice to the foreign unreadable reason."""
    text = "INVOICE INV-2026-0042\nAcme Ltd, 12 High Street, London\nTotal due: USD 300.00"

    assert read_pdf(text, BUYER, TODAY) == PdfUnreadable("foreign invoice")


def test_english_invoice_with_ruc_is_unreadable_number_not_foreign() -> None:
    """R-9.16: a Peruvian-looking copy with a RUC but no series-number fails on number, not foreign."""
    text = f"INVOICE INV-2026-0042\nAcme Ltd, 12 High Street, London\nRUC {ISSUER}\nTotal due: USD 300.00"

    assert read_invoice(text, BUYER, TODAY) == PdfUnreadable("number")
    assert read_pdf(text, BUYER, TODAY) == PdfUnreadable("number")


def test_peruvian_copy_without_series_number_is_unreadable_number() -> None:
    """R-9.16: a Peruvian copy with RUCs but no series-number is refused on number."""
    text = f"COPIA\nFACTURA ELECTRONICA\nRUC {ISSUER}\nRUC {BUYER}\nImporte Total: S/ 30.00"

    assert read_invoice(text, BUYER, TODAY) == PdfUnreadable("number")


def test_english_invoice_with_series_and_rucs_is_not_foreign() -> None:
    """R-9.16: an English invoice that carries a series-number and RUCs is never the foreign refusal."""
    text = f"INVOICE F001-5\nRUC {ISSUER}\nRUC {BUYER}\nTotal a pagar: S/ 30.00"

    assert read_invoice(text, BUYER, TODAY) != PdfUnreadable("foreign invoice")


# --- The currency a ticket states (R-G58) ---

WORDS = "SON: CIENTO DOCE CON 80/100 Soles"
PAY = "IMPORTE A PAGAR 112.80"
#: A ticket as the one that failed: the title runs past the number, and no amount has a symbol.
TICKET = "\n".join(
    [
        "RESTAURANTE EJEMPLO",
        "RESTAURANTE EJEMPLO S.A.C.",
        f": {ISSUER}",
        "AV. EJEMPLO 123",
        "URB. EJEMPLO",
        "DISTRITO EJEMPLO",
        "LIMA - LIMA",
        "TELF: 555 0100",
        "FACTURA",
        "FF02-00002830",
        "FECHA: 07/10/2026 13:45",
        "CLIENTE: EMPRESA EJEMPLO S.A.C.",
        f": {BUYER}",
        "2 MENU EJECUTIVO 90.00",
        "1 JUGO 12.80",
        "1 POSTRE 10.00",
        "SUB TOTAL 112.80",
        "OP. GRAVADA 102.08",
        "IGV 10.5% 10.72",
        PAY,
        WORDS,
        "TARJETA 112.80",
    ]
)
NO_WORDS = TICKET.replace(f"{WORDS}\n", "")


def _stated(text: str = TICKET, doc: str = "FF02-2830", total: str = "112.80") -> str | None:
    return stated_currency(text, ISSUER, BUYER, doc, Decimal(total))


def test_stated_currency_of_a_ticket_the_strict_reading_refuses_is_its_words() -> None:
    """R-G58: a ticket with its number after the title is unreadable; its amount in words names soles."""
    assert read_pdf(TICKET, BUYER, TODAY) == PdfUnreadable("number")
    assert _stated() == "PEN"


@pytest.mark.parametrize(
    ("text", "currency"),
    [
        (TICKET.replace(WORDS, "SON: CIENTO DOCE CON 80/100 DOLARES AMERICANOS"), "USD"),
        (TICKET.replace(PAY, "IMPORTE A PAGAR S/ 112.80"), "PEN"),
        (NO_WORDS.replace(PAY, "IMPORTE A PAGAR S/ 112.80"), "PEN"),
        (NO_WORDS.replace(PAY, "IMPORTE A PAGAR S/.112.80"), "PEN"),
        (TICKET + "\nCUPON R$ 5.00", "PEN"),
        (TICKET.replace("FF02-00002830", "FF02 - 2830"), "PEN"),
        (TICKET.replace("FF02-00002830", "FF02-00012830"), None),
        (TICKET.replace("FF02-00002830", "XFF02-2830"), None),
        (TICKET.replace("112.80", "1112.80"), None),
        (TICKET.replace("112.80", "112.805"), None),
        (TICKET.replace(ISSUER, OTHER), None),
        (TICKET.replace(BUYER, OTHER), None),
        (NO_WORDS, None),
        (TICKET.replace(WORDS, "SON: CIENTO DOCE CON 80/100"), None),
        (TICKET + "\nMONEDA: DOLARES", None),
        (TICKET.replace("1 POSTRE 10.00", "1 POSTRE $ 5.00"), None),
        (NO_WORDS + "\nMESAS/12", None),
        (TICKET + "\nNOTA DE CREDITO", None),
        (NO_WORDS + "\nDETRACCION 12% S/ 45.00", None),
        (NO_WORDS.replace(PAY, "TOTAL A PAGAR (USD) 112.80") + "\nDETRACCION 12% S/ 45.00", None),
        (NO_WORDS.replace(PAY, "IMPORTE A PAGAR S/ 112.80") + "\nPAGO EN DOLARES", None),
        (TICKET + "\nIMPORTE EN LETRAS: CIENTO DOCE CON 80/100 DOLARES AMERICANOS", None),
        (NO_WORDS.replace(PAY, "IMPORTE A PAGAR S/ 112.80") + "\nPROPINA S/ 10.00", "PEN"),
        (NO_WORDS.replace(PAY, "TOTAL $\nVUELTO S/\n112.80\n5.00"), None),
        (NO_WORDS.replace(PAY, "TOTAL $: 112.80") + "\nDETRACCION EN MONEDA: SOLES", None),
        (NO_WORDS.replace(PAY, "TOTAL S/: 112.80") + "\nPROPINA $ 112.80", None),
        (NO_WORDS.replace(PAY, "IMPORTE A PAGAR S/ 112.80") + "\nJR. EJEMPLO S/N", "PEN"),
        (NO_WORDS.replace(PAY, "TOTAL U$S 112.80") + "\nTARJETA S/ 112.80", None),
    ],
    ids=[
        "words-dollars",
        "words-and-symbol-agree",
        "symbol-alone",
        "symbol-with-dot",
        "symbol-after-a-letter-is-none",
        "number-with-spaces",
        "another-number",
        "number-inside-a-word",
        "amount-with-a-digit-before",
        "amount-with-a-digit-after",
        "no-issuer-ruc",
        "no-buyer-ruc",
        "no-words-line",
        "words-with-no-currency",
        "words-and-moneda-disagree",
        "words-and-symbol-disagree",
        "slash-after-a-letter",
        "credit-note",
        "symbol-of-another-amount-names-none",
        "dollars-in-a-label-soles-on-a-deduction",
        "symbol-of-the-total-and-dollars-in-a-word",
        "words-in-soles-and-dollars-on-another-line",
        "symbol-of-the-total-and-of-another-amount-agree",
        "labels-before-their-amounts",
        "dollar-sign-with-no-amount-and-moneda-soles",
        "sol-sign-with-no-amount-and-dollars-on-an-equal-amount",
        "address-with-no-number-is-no-symbol",
        "dollars-spelled-with-the-sign-inside",
    ],
)
def test_stated_currency_needs_the_receipt_and_one_currency(text: str, currency: str | None) -> None:
    """R-G58: both RUCs, the number, the total, one currency named and no other in the text, or no answer."""
    assert _stated(text) == currency


@pytest.mark.parametrize(("doc", "total"), [("FF02-2831", "112.80"), ("FF02-2830", "112.90")])
def test_stated_currency_of_another_number_or_total_is_none(doc: str, total: str) -> None:
    """R-G58: a text that does not hold the number and the total asked names no currency."""
    assert _stated(doc=doc, total=total) is None


@pytest.mark.parametrize("written", ["1,234.50", "1234.50"])
def test_stated_currency_finds_a_total_with_or_without_commas(written: str) -> None:
    """R-G58: thousands are found written with a comma and without."""
    assert _stated(TICKET.replace("112.80", written), total="1234.50") == "PEN"


@pytest.mark.parametrize("written", ["1,234.50", "1234.50"])
def test_stated_currency_is_the_symbol_of_a_total_with_or_without_commas(written: str) -> None:
    """R-G58: the total's own symbol names the currency when thousands have a comma and when not."""
    text = NO_WORDS.replace("112.80", written).replace(
        f"IMPORTE A PAGAR {written}", f"IMPORTE A PAGAR US$ {written}"
    )
    assert _stated(text, total="1234.50") == "USD"


def test_stated_currency_of_a_text_made_to_be_slow_is_answered_at_once() -> None:
    """R-G58: a series followed by thousands of spaces and no number costs no time."""
    text = f"{TICKET}\nFF02{' ' * 20_000}"
    started = time.perf_counter()

    assert _stated(text) == "PEN"
    assert time.perf_counter() - started < 1


TICKET_LAYOUT = "\n".join(
    [
        "S/ ",
        "S/ ",
        "S/ ",
        "EMISOR EJEMPLO S.A.C.",
        f"RUC: {ISSUER}",
        "AV. EJEMPLO 123",
        "URB. EJEMPLO",
        "LIMA - LIMA",
        "Teléfonos : 555 0100",
        "Correo : ejemplo@example.com",
        "FACTURA ELECTRÓNICA",
        "F001-16099",
        f"RUC/RAZON SOCIAL:  {BUYER}  CLIENTE EJEMPLO",
        "S.A.C.",
        "1 SERVICIO 30.7525830.00",
        "OPERACION GRAVADA 40919.49",
        "IGV 7365.51",
        "IMPORTE TOTAL 48285.00",
        "FEC. DE EMISION 2026-11-18",
        "MONEDA SOLES",
        "FORMA DE PAGO CONTADO",
        "SON CUARENTA Y OCHO MIL DOSCIENTOS OCHENTA Y CINCO CON 00/100 SOLES",
        "Autorizado mediante la Resolución de intendencia N° 034-005-0007633/SUNAT",
    ]
)


def test_ticket_layout_with_issuer_block_first_reads_whole() -> None:
    """R-9.16: a ticket whose title follows the issuer's block, with a bare total, reads whole."""
    assert read_pdf(TICKET_LAYOUT, BUYER, TODAY) == PdfInvoice(
        doc="F001-16099", kind="Factura", issuer=ISSUER, total=Decimal("48285.00"), currency="PEN"
    )


@pytest.mark.parametrize(
    ("text", "field"),
    [
        (TICKET_LAYOUT + "\nREF. F001-16100", "number"),
        (TICKET_LAYOUT.replace(f"RUC/RAZON SOCIAL:  {BUYER}", f"RUC/RAZON SOCIAL:  {OTHER}"), "buyer"),
        (TICKET_LAYOUT.replace("MONEDA SOLES\n", "").replace(" SOLES", ""), "total"),
        (TICKET_LAYOUT.replace("MONEDA SOLES", "MONEDA DOLARES"), "total"),
    ],
)
def test_ticket_layout_variants_still_refuse(text: str, field: str) -> None:
    """R-9.16: a second number, another buyer RUC, no currency word or a disagreeing one refuse by field."""
    assert read_pdf(text, BUYER, TODAY) == PdfUnreadable(field)


def test_guia_citing_an_invoice_block_stays_ambiguous() -> None:
    """R-9.16: a guía whose later block says FACTURA ELECTRÓNICA and a number is not read as that invoice."""
    text = "\n".join(
        [
            "GUIA DE REMISION ELECTRONICA",
            "T001-55",
            f"RUC: {ISSUER}",
            *["LINEA RELLENO"] * 8,
            "FACTURA ELECTRÓNICA",
            "F001-777",
            f"RUC {BUYER}",
            "IMPORTE TOTAL 10.00",
            "SON DIEZ CON 00/100 SOLES",
        ]
    )

    assert read_pdf(text, BUYER, TODAY) == PdfUnreadable("guia or invoice")


def test_bare_total_with_a_symbol_of_the_other_currency_refuses() -> None:
    """R-9.16: soles in words but a dollar symbol on an item line is no bare total in soles."""
    text = TICKET_LAYOUT.replace("1 SERVICIO 30.7525830.00", "1 SERVICIO US$ 48285.00")

    assert read_pdf(text, BUYER, TODAY) == PdfUnreadable("total")


def _with_block_before_title(label: str) -> str:
    return TICKET_LAYOUT.replace(
        "FACTURA ELECTRÓNICA\nF001-16099", f"{label}\nFACTURA ELECTRÓNICA\nF001-16099"
    )


@pytest.mark.parametrize(
    "label", ["Anticipo relacionado:", "CONSTANCIA DE PAGO", "PROFORMA", "Documento pagado:", "Se emitirá:"]
)
def test_ticket_layout_after_another_document_label_refuses(label: str) -> None:
    """R-9.16: a document word and number after a related or other document's label are not the invoice."""
    assert read_pdf(_with_block_before_title(label), BUYER, TODAY) == PdfUnreadable("number")


def test_bare_total_with_only_words_line_refuses() -> None:
    """R-9.16: a bare total takes its currency from a moneda line, not from the words line alone."""
    text = TICKET_LAYOUT.replace("MONEDA SOLES\n", "")

    assert read_pdf(text, BUYER, TODAY) == PdfUnreadable("total")


def test_guia_with_related_factura_block_and_symbol_total_stays_ambiguous() -> None:
    """R-9.16: a guía that lists a related factura and a symbol total is not read as that factura."""
    text = "\n".join(
        [
            "GUIA DE REMISION ELECTRONICA REMITENTE",
            "EG01-123",
            f"RUC: {ISSUER}",
            "Documentos relacionados:",
            "FACTURA ELECTRONICA",
            "F001-456",
            f"RUC {BUYER}",
            "IMPORTE TOTAL: S/ 100.00",
        ]
    )

    assert read_pdf(text, BUYER, TODAY) == PdfUnreadable("guia or invoice")


def test_perception_certificate_citing_an_invoice_refuses() -> None:
    """R-9.16: a perception certificate that cites a factura is not read as that factura."""
    text = TICKET_LAYOUT.replace(
        "FACTURA ELECTRÓNICA\nF001-16099",
        "COMPROBANTE DE PERCEPCION\nELECTRONICO\nP001-45\nFACTURA ELECTRÓNICA\nF001-16099",
    )

    assert read_pdf(text, BUYER, TODAY) == PdfUnreadable("number")


def test_guia_without_remision_in_title_before_a_factura_block_refuses() -> None:
    """R-9.16: a guía with a series on a skipped line is not read as the factura it cites."""
    text = TICKET_LAYOUT.replace(
        "FACTURA ELECTRÓNICA\nF001-16099", "GUIA REMITENTE\nEG01-55\nFACTURA ELECTRÓNICA\nF001-16099"
    )

    assert read_pdf(text, BUYER, TODAY) == PdfUnreadable("number")


@pytest.mark.parametrize(
    "line",
    [
        "P001-45",
        "EG01-55",
        "Nro: R001-9",
        "PRESUPUESTO N° 0045",
        "ANULADO",
        "Concepto: pago de",
        "OC N° 4500012345",
    ],
)
def test_ticket_layout_after_another_documents_line_refuses(line: str) -> None:
    """R-9.16: any such line before the document word keeps the title where it was."""
    assert read_pdf(_with_block_before_title(line), BUYER, TODAY) == PdfUnreadable("number")


def test_ticket_layout_with_address_shapes_in_the_issuer_block_reads() -> None:
    """R-9.16: an issuer block's ``LIMA - 15`` and ``LOTE-12`` are no other document's series."""
    text = TICKET_LAYOUT.replace("LIMA - LIMA", "LIMA - 15\nLOTE-12 MZ A")

    assert isinstance(read_pdf(text, BUYER, TODAY), PdfInvoice)


# --- Real layouts: a table header line and the words line beside the total (R-9.16) ---

TICKET_WITH_HEADER = TICKET_LAYOUT.replace(
    "S.A.C.\n1 SERVICIO", "S.A.C.\nDescripción Cant. UM P. Unit. Total\n0078 \n1 SERVICIO"
)

WIDE_LAYOUT = "\n".join(
    [
        "Página 1 de 1",
        "EMISOR EJEMPLO S.A.C.",
        "- / - -",
        "Dom. Fiscal: AV. EJEMPLO 123",
        f"RUC N° {ISSUER}",
        "FACTURA ELECTRÓNICA",
        "N° FL02-00016835",
        "Nombre/Razón Social: CLIENTE EJEMPLO S.A.C. Tipo de documento de identidad: RUC "
        f"Valor de documento de identidad: {BUYER}",
        "Dirección: AV. OTRA 456 Moneda: PEN Fecha de emisión: 20/10/2026",
        "ITEM COD. DESCRIPCIÓN DEL PRODUCTO TIPO AFEC.",
        "UNID.",
        "MED.",
        "CANT.",
        "VALOR",
        "UNIT. S/",
        "PRECIO",
        "UNIT. S/",
        "IMPORTE S/",
        "1 0164 GASOHOL PREMIUM GRAV GLL 10.75012 17.703 20.890 190.31",
        "Observación: OP. GRAVADA S/ 190.31",
        "OP. EXONERADA S/ 0.00",
        "IGV (18.00 %) S/ 34.26",
        "OTROS CARGOS S/ 0.00",
        "SON: DOSCIENTOS VEINTICUATRO Y 57/100 SOLES IMPORTE TOTAL S/ 224.57",
        "Información adicional:",
    ]
)


def test_ticket_layout_with_its_table_header_reads_whole() -> None:
    """R-9.16: a column header with the word Total and no amount is no competing total."""
    assert read_pdf(TICKET_WITH_HEADER, BUYER, TODAY) == PdfInvoice(
        doc="F001-16099", kind="Factura", issuer=ISSUER, total=Decimal("48285.00"), currency="PEN"
    )


def test_wide_layout_with_words_beside_the_total_reads_whole() -> None:
    """R-9.16: a words line and the labelled total on one line, with an IMPORTE S/ cell, reads."""
    assert read_pdf(WIDE_LAYOUT, BUYER, TODAY) == PdfInvoice(
        doc="FL02-16835", kind="Factura", issuer=ISSUER, total=Decimal("224.57"), currency="PEN"
    )


@pytest.mark.parametrize(
    "text",
    [
        WIDE_LAYOUT.replace("OTROS CARGOS S/ 0.00", "IMPORTE TOTAL S/ 300.00"),
        WIDE_LAYOUT.replace("57/100 SOLES", "57/100 DOLARES"),
        WIDE_LAYOUT.replace("57/100 SOLES", "58/100 SOLES"),
        WIDE_LAYOUT.replace("Y 57/100 SOLES", "SOLES"),
        TICKET_WITH_HEADER.replace("Descripción Cant. UM P. Unit. Total", "Total 100.00"),
        TICKET_WITH_HEADER.replace("Descripción Cant. UM P. Unit. Total\n0078 ", "TOTAL\n100.00"),
    ],
)
def test_real_layout_variants_still_refuse_total(text: str) -> None:
    """R-9.16: a rival total, words naming another currency or cents, or a header with an amount refuse."""
    assert read_pdf(text, BUYER, TODAY) == PdfUnreadable("total")


def _with_before_date(*extra: str) -> str:
    return TICKET_LAYOUT.replace("FEC. DE EMISION", "\n".join([*extra, "FEC. DE EMISION"]), 1)


@pytest.mark.parametrize(
    "extra",
    [
        ("TOTAL S/", "50000.00"),
        ("IMPORTE S/", "50000.00"),
        ("TOTAL S/", "50000.00 SOLES"),
        ("PRECIO TOTAL", "S/ 50000.00"),
        ("VALOR TOTAL", "S/ 50000.00"),
        ("VALOR TOTAL", "50000.00"),
        ("TOTAL S/", "S/", "50000.00"),
        ("TOTAL S/", "50000"),
        ("TOTAL S/", "50000,00"),
        ("TOTAL S/", "PEN 50000.00"),
        ("PRECIO TOTAL (VALOR DE VENTA)", "S/ 50000.00"),
        ("CANT. 1 UNID. TOTAL", "S/ 50000.00"),
        ("CANT. TOTAL CANT", "50000.00"),
        ("TOTAL S/", "EFECTIVO S/ 50000.00"),
        ("TOTAL S/", "SON 50000.00 SOLES"),
        ("TOTAL S/", "50000.00 NUEVOS SOLES"),
        ("TOTAL S/", "EFECTIVO 50000.00"),
        ("IMPORTE S/", "PAGO 50000.00"),
        ("DESCRIPCION CANT. TOTAL", "50000"),
        ("DESCRIPCION CANT. TOTAL", "50000,00"),
        ("DESCRIPCION CANT. TOTAL", "50,000"),
        ("DESCRIPCION CANT. TOTAL S/", "50000"),
        ("CANT. UM TOTAL", "S/", "50000.00"),
        ("CANT. UM TOTAL", "GENERAL", "S/ 50000.00"),
        ("CANT. UM TOTAL", "SOLES", "50000.00"),
        ("CANT. UM MONTO", "50000"),
        ("DESCRIPCION UM IMPORTE TOTAL", "50000"),
        ("TOTAL S/", "20/10/2026 HORA 10:15", "50000.00"),
        ("TOTAL S/", "123 AV. LIMA 456 INT 7", "50000.00"),
        ("TOTAL S/", "987 654 321 CEL", "50000.00"),
        ("TOTAL S/", "2026-10-20 CUOTA 1 500.00"),
        ("DESCRIPCION CANT. TOTAL", "20/10/2026 HORA 10:15", "S/ 50000.00"),
    ],
)
def test_rival_total_split_over_two_lines_still_refuses(extra: tuple[str, ...]) -> None:
    """R-9.16: a total label with its amount on the next line, or with one column word, is a rival total."""
    assert read_pdf(_with_before_date(*extra), BUYER, TODAY) == PdfUnreadable("total")


def test_words_prefix_holding_a_money_or_total_word_refuses() -> None:
    """R-9.16: only the amount in words may precede the total label, never another money."""
    text = WIDE_LAYOUT.replace(
        "SON: DOSCIENTOS VEINTICUATRO Y 57/100 SOLES IMPORTE TOTAL S/ 224.57",
        "SON TOTAL S/ 50000.00 Y 57/100 SOLES IMPORTE TOTAL S/ 224.57",
    )

    assert read_pdf(text, BUYER, TODAY) == PdfUnreadable("total")


def test_words_prefix_agrees_on_currency_and_cents_only() -> None:
    """R-9.16: the whole-soles words are not parsed (a shortcut); currency and cents must agree."""
    text = WIDE_LAYOUT.replace("DOSCIENTOS VEINTICUATRO", "TRESCIENTOS")

    assert isinstance(read_pdf(text, BUYER, TODAY), PdfInvoice)


def test_words_prefix_with_a_not_total_word_refuses() -> None:
    """R-9.16: a words prefix naming a deduction or a net is no plain amount in words."""
    text = WIDE_LAYOUT.replace("DOSCIENTOS VEINTICUATRO Y", "NETO CIEN CON")

    assert read_pdf(text, BUYER, TODAY) == PdfUnreadable("total")


def test_deduction_word_only_in_a_table_header_still_restricts_pay_total_labels() -> None:
    """R-9.16: a deduction word in a blanked header still keeps ``total a pagar`` from being a candidate."""
    text = TICKET_WITH_HEADER.replace("P. Unit. Total", "Anticipo Total").replace(
        "IMPORTE TOTAL 48285.00", "TOTAL A PAGAR 48285.00"
    )

    assert read_pdf(text, BUYER, TODAY) == PdfUnreadable("total")
