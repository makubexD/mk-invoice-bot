"""Reading a payment proof and an invoice number (R-G4, R-G13, E-D045)."""

from __future__ import annotations

import time
from datetime import date
from decimal import Decimal

import pytest

from invoicebot.modules.expenses import reading
from invoicebot.modules.expenses.reading import (
    ProofReading,
    doc_from_name,
    doc_from_text,
    read_proof,
    typed_amount,
    typed_date,
    usable_total,
)

TODAY = date(2026, 11, 30)


@pytest.mark.parametrize("amount", ["0.00", "120000000000", "10.505"])
def test_read_proof_unstorable_amount_is_left_out(amount: str) -> None:
    """R-G4: such an amount is asked instead of read."""
    found = read_proof(f"Monto: S/ {amount}", TODAY)

    assert (found.amount, found.currency) == (None, None)


def test_transfer_receipt_with_labels_on_their_own_lines() -> None:
    """R-G4: amount after a label line, spanish month date, payee on the next line."""
    text = (
        "Constancia de transferencia\nMonto transferido\nS/ 1,200.00\n"
        "Fecha\n14 nov 2026 10:32\nDestinatario\nGrifo Sur SAC"
    )
    assert read_proof(text, TODAY) == ProofReading(
        Decimal("1200.00"), "PEN", date(2026, 11, 14), "Grifo Sur SAC"
    )


def test_dollar_amount_slash_date_and_inline_payee() -> None:
    """R-G4: US$ means USD, dd/mm/yyyy date, payee after a colon."""
    text = "Importe: US$ 350.50\nFecha: 03/11/2026\nBeneficiario: Peaje Norte"
    assert read_proof(text, TODAY) == ProofReading(Decimal("350.50"), "USD", date(2026, 11, 3), "Peaje Norte")


def test_several_unlabelled_amounts_give_none() -> None:
    """E-D045: two amounts and no label is not guessed."""
    found = read_proof("S/ 20.00\nS/ 5.00", TODAY)
    assert found.amount is None
    assert found.currency is None


def test_only_money_without_label_and_set_month() -> None:
    """R-G4: the only money counts; `set` is September."""
    text = "Yape\nS/ 45\n12 set 2026\nPara: Ana"
    assert read_proof(text, TODAY) == ProofReading(Decimal(45), "PEN", date(2026, 9, 12), "Ana")


def test_future_date_gives_none() -> None:
    """R-G4: a date after today is not read."""
    assert read_proof("Fecha 01/12/2026", TODAY).paid_on is None


def test_no_payee_label_gives_none() -> None:
    """R-G4: without a label there is no payee."""
    assert read_proof("S/ 10.00", TODAY).payee is None


def test_doc_from_name() -> None:
    """R-G13: series and number from a file name, zeros dropped, case ignored."""
    assert doc_from_name("F001-00000123.pdf") == ("factura", "F001-123")
    assert doc_from_name("b001-9 boleta.pdf") == ("boleta", "B001-9")
    assert doc_from_name("scan.pdf") is None


def test_doc_from_text() -> None:
    """R-G13: series and number from the PDF text, spaces around the dash allowed."""
    assert doc_from_text("FACTURA ELECTRÓNICA\nE001 - 45") == ("factura", "E001-45")


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("1200", (Decimal("1200"), None)),
        ("1,200.50", (Decimal("1200.50"), None)),
        ("S/ 1200", (Decimal("1200"), "PEN")),
        ("US$ 5.5", (Decimal("5.5"), "USD")),
        ("0", None),
        ("119,90", None),
        ("123456789", None),
        ("mil", None),
    ],
)
def test_typed_amount(text: str, expected: tuple[Decimal, str | None] | None) -> None:
    """R-G4: what a person types as an amount."""
    assert typed_amount(text) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("14/11/2026", date(2026, 11, 14)),
        ("14/11", date(2026, 11, 14)),
        ("25/12", date(2025, 12, 25)),
        ("25/12/2026", None),
        ("31/02", None),
        ("ayer", None),
    ],
)
def test_typed_date(text: str, expected: date | None) -> None:
    """R-G4: a typed day is never in the future."""
    assert typed_date(text, date(2026, 11, 20)) == expected


def test_a_typographic_dash_in_the_series_number_is_read() -> None:
    """R-G13: a phone keyboard's en dash or em dash still reads as ``F001-123``."""
    assert doc_from_text("F001–123") == ("factura", "F001-123")
    assert doc_from_text("B002—7") == ("boleta", "B002-7")


@pytest.mark.parametrize("total", ["-5", "10000000000", "1.005", "0"])
def test_a_file_total_the_column_cannot_hold_counts_as_unread(total: str) -> None:
    """R-G13: a negative, huge or sub-cent total from a file is asked, never stored."""
    assert usable_total(Decimal(total)) is None


def test_a_file_total_that_fits_is_kept() -> None:
    """R-G13: a plain total of at most two decimals is used."""
    assert usable_total(Decimal("1180.50")) == Decimal("1180.50")
    assert usable_total(None) is None


@pytest.mark.parametrize("text", ["01/01/0001", "15/12/0226", "01/01/1999"])
def test_a_typed_year_before_2000_is_not_a_date(text: str) -> None:
    """R-G11: a slip such as 0001 would not read back from the book, so it is refused."""
    assert typed_date(text, TODAY) is None


def test_the_year_2000_is_still_a_date() -> None:
    """R-G11: the first accepted year is 2000."""
    assert typed_date("01/01/2000", TODAY) == date(2000, 1, 1)


def test_an_eb_series_is_a_boleta() -> None:
    """R-G13: EB01 is a boleta series, like B001."""
    assert doc_from_name("Boleta EB01-123.pdf") == ("boleta", "EB01-123")


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Fecha: 15 dic. 2025", date(2025, 12, 15)),
        ("Fecha: 15 DIC 2025", date(2025, 12, 15)),
        ("Fecha: 15 de diciembre de 2025", date(2025, 12, 15)),
        ("Fecha: 15 de diciembre del 2025", date(2025, 12, 15)),
        ("Fecha: 3 setiembre 2026", date(2026, 9, 3)),
        ("Fecha: 3 sept. 2026", date(2026, 9, 3)),
        ("Date: 15 Dec 2025", date(2025, 12, 15)),
        ("Date: 15 December 2025", date(2025, 12, 15)),
        ("Date: 2 Aug 2026", date(2026, 8, 2)),
        ("Date: 4 Apr 2026", date(2026, 4, 4)),
        ("Date: 9 Jan 2026", date(2026, 1, 9)),
        ("Fecha: 31 foo 2026", None),
    ],
)
def test_read_proof_reads_the_month_in_every_written_form(text: str, expected: date | None) -> None:
    """R-G4: a written month is read short or full, Spanish or English, with or without a point or "de"."""
    assert read_proof(text, TODAY).paid_on == expected


@pytest.mark.parametrize(
    ("text", "payee"),
    [
        ("Para pagar el servicio de agua", None),
        ("Para pagar el servicio de agua\nDestinatario: Ana", "Ana"),
        ("Para: Juan Perez", "Juan Perez"),
        ("Para\nJuan Perez", "Juan Perez"),
        ("Para    Juan Perez", "Juan Perez"),
    ],
)
def test_read_proof_para_is_a_payee_label_only_on_its_own(text: str, payee: str | None) -> None:
    """R-G4: "Para pagar ..." is a sentence, not the payee; "Para:" or "Para" alone is a label."""
    assert read_proof(text, TODAY).payee == payee


def test_read_proof_a_zero_total_before_the_real_total_does_not_blank_the_amount() -> None:
    """R-G4: a first labelled "Total S/ 0.00" is skipped, the next labelled money is the amount."""
    found = read_proof("Total S/ 0.00\nComision S/ 0.00\nTotal S/ 150.00", TODAY)

    assert (found.amount, found.currency) == (Decimal("150.00"), "PEN")


@pytest.mark.parametrize("year", ["0001", "1987", "1999"])
def test_a_proof_date_before_2000_is_not_read(year: str) -> None:
    """R-G11: a misread or unrelated old year is asked for, as a typed one is refused."""
    assert read_proof(f"Constancia 01/01/{year} Total S/ 10.00", TODAY).paid_on is None


def test_a_proof_date_after_an_old_one_is_still_read() -> None:
    """R-G11: the old year is skipped, not the whole proof."""
    assert read_proof("Emitido 01/01/1987\nFecha 03/04/2026", TODAY).paid_on == date(2026, 4, 3)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Fecha 03/04/2027 Fecha de operacion 03/04/2026", date(2026, 4, 3)),
        ("Vence 15/12/2026\nOperacion 20/11/2026", date(2026, 11, 20)),
        ("Vence 15/12/2026 Pago 20/12/2026", None),
    ],
    ids=["future then past", "due date first", "every date in the future"],
)
def test_read_proof_skips_a_future_date_for_a_later_past_one(text: str, expected: date | None) -> None:
    """R-G4: a future date (a due date) is passed over when a past one follows; all future asks the person."""
    assert read_proof(text, TODAY).paid_on == expected


@pytest.mark.parametrize(
    ("text", "today", "expected"),
    [
        ("29/02", date(2028, 3, 1), date(2028, 2, 29)),
        ("29/02", date(2027, 3, 1), date(2024, 2, 29)),
        ("29/02", date(2026, 11, 30), date(2024, 2, 29)),
        ("29/02", date(2025, 1, 10), date(2024, 2, 29)),
        ("29/02", date(2028, 1, 10), date(2024, 2, 29)),
        ("29/02", date(2028, 2, 29), date(2028, 2, 29)),
        ("31/04", date(2026, 11, 30), None),
    ],
    ids=[
        "leap",
        "after a leap",
        "two after",
        "early in a year",
        "leap, not yet",
        "leap day itself",
        "no such day",
    ],
)
def test_typed_date_without_a_year_finds_the_last_past_day(
    text: str, today: date, expected: date | None
) -> None:
    """R-G4: ``29/02`` falls back to the last past leap year, up to four years back; ``31/04`` never."""
    assert typed_date(text, today) == expected


def test_a_guia_series_is_no_invoice_number() -> None:
    """R-G13: EG01 and EV01 are guía series; the invoice's own number is the one read."""
    assert doc_from_text("Guia de remision EG01-000123\nFactura F001-45") == ("factura", "F001-45")
    assert doc_from_text("Ref: EV01-5  F001-45") == ("factura", "F001-45")
    assert doc_from_text("Guía EG01-123") is None
    assert doc_from_name("EG01-5.pdf") is None


def test_full_width_typed_amount_and_date_are_read_as_plain_ones() -> None:
    """Edge review e3-2: a full-width amount and date are read as the plain ones."""
    assert reading.typed_amount("１５０") == reading.typed_amount("150")
    assert reading.typed_date("１５／１２", date(2026, 12, 20)) == date(2026, 12, 15)


@pytest.mark.parametrize(
    ("text", "other"),
    [
        ("Total excluding tax $20.00\nTax $1.20\nTotal $21.20", True),
        ("Monto: S/ 300.00\nComisión: S/ 3.50", True),
        ("Monto: S/ 300.00\nComisión: S/ 3,50", True),
        ("Total 21.20 USD\nTax $1.20", True),
        ("Subtotal $20.00\nTotal 21.20", True),
        ("Monto S/ 300.00\nTotal cargado 303.50", True),
        ("Total $20.00\nTotal S/ 20.00", True),
        ("Total S/ 1.00\nSaldo S/ 1 234.50", True),
        ("Monto: S/ 1,200.00\nSaldo 15,300.25", True),
        ("Total $20.00\nTotal:21.20", True),
        ("Monto: S/ 300.00\nTotal:303.50", True),
        ("Monto: S/ 300.00\nHora 10:45.20", False),
        ("Monto: S/ 300.00\nTotal: S/ 300.00", False),
        ("Monto: S/ 300.00\nComisión: S/ 0.00", False),
        ("Monto: S/ 300.00\nComisión 0.00", False),
        ("Monto: S/ 1,200.00", False),
        ("Monto: S/ 300.00\nFecha 14/11/2026 10:32\nOperación 01467901", False),
        ("Monto: S/ 300.00\nTipo de cambio 3.4710\nIGV 18.00%", False),
    ],
)
def test_read_proof_says_when_the_text_shows_another_amount(text: str, other: bool) -> None:
    """R-G4, E-D885: another positive money than the one read is told; the same one or a zero is not."""
    assert read_proof(text, TODAY).other_amounts is other


def test_read_proof_with_several_amounts_still_reads_the_first_labelled_one() -> None:
    """E-D885: which line is the final total is not guessed; the amount read is only flagged."""
    found = read_proof("Total excluding tax $20.00\nTax $1.20\nTotal $21.20", TODAY)

    assert (found.amount, found.currency, found.other_amounts) == (Decimal("20.00"), "USD", True)


def test_read_proof_with_no_amount_read_flags_nothing() -> None:
    """R-G4: several moneys and no label read no amount; there is nothing to confirm, the amount is asked."""
    found = read_proof("S/ 300.00\nS/ 3.50", TODAY)

    assert (found.amount, found.other_amounts) == (None, False)


# --- A receipt from a seller abroad (R-G78) ---

DECEMBER = date(2026, 12, 20)
RECEIPT_NO = "ab12cd34ab12cd34ab12cd34ab12cd34"
ABROAD = (
    "Receipt\nReceipt number {number}\nDate paid December 15, 2026\n$21.20 paid on December 15, 2026\n"
    "Subtotal $20.00\nTotal excluding tax $20.00\nVAT 6% on $20.00 $1.20\nTotal $21.20\n{paid}"
)


def _abroad(number: str = RECEIPT_NO, paid: str = "Amount paid $21.20") -> ProofReading:
    return read_proof(ABROAD.format(number=number, paid=paid), DECEMBER)


def test_a_receipt_from_abroad_gives_what_was_paid_and_its_number() -> None:
    """R-G78: the "Amount paid" and not the first total, with no other amount to ask about."""
    assert _abroad() == ProofReading(
        Decimal("21.20"),
        "USD",
        date(2026, 12, 15),
        None,
        other_amounts=False,
        receipt_no=RECEIPT_NO,
        paid=True,
    )


def test_an_invoice_number_goes_before_the_receipt_number() -> None:
    """R-G78: with both printed, the invoice's is the document's number."""
    text = "Receipt number 2345-6789-0123\nInvoice number ABCDEFGH-0001\nAmount paid $21.20"
    assert read_proof(text, DECEMBER).receipt_no == "ABCDEFGH-0001"


@pytest.mark.parametrize("paid", ["", "Amount paid $0.00"])
def test_a_receipt_with_nothing_paid_keeps_the_first_total(paid: str) -> None:
    """R-G78, E-D885: with no "Amount paid" above zero the first labelled line is read, and flagged."""
    found = _abroad(paid=paid)

    assert (found.amount, found.other_amounts, found.receipt_no) == (Decimal("20.00"), True, RECEIPT_NO)


def test_an_amount_paid_with_a_decimal_comma_is_asked() -> None:
    """R-G78, E-D045: its cents are not read, so no other line's amount is taken for it."""
    assert _abroad(paid="Amount paid $21,20").amount is None


def test_an_amount_paid_without_a_receipt_number_changes_nothing() -> None:
    """R-G78: only a receipt from abroad is read by its "Amount paid" line."""
    found = read_proof("Total $20.00\nAmount paid $21.20", DECEMBER)

    assert (found.amount, found.other_amounts, found.receipt_no) == (Decimal("20.00"), True, None)


@pytest.mark.parametrize(
    ("number", "read"),
    [
        ("A" * 39 + "1", "A" * 39 + "1"),
        ("A" * 40 + "1", None),
        ("AB1", None),
        ("ABCD/0001", None),
        ("ABCDEFGH", None),
        ("ABCD EFGH 0001", None),
        ("ABCDEFGH‑0001", "ABCDEFGH-0001"),
        ("\nABCDEFGH-0001", "ABCDEFGH-0001"),
    ],
)
def test_what_a_receipt_number_may_be(number: str, read: str | None) -> None:
    """R-G78: 4 to 40 letters, digits and dashes with a digit, on the label's line or the next one."""
    assert _abroad(number=number).receipt_no == read


def test_a_peruvian_document_is_no_receipt_from_abroad() -> None:
    """R-G78: a text that holds a series and number is read as before."""
    found = _abroad(paid="Amount paid $21.20\nRef F001-123")

    assert (found.receipt_no, found.amount, found.other_amounts) == (None, Decimal("20.00"), True)


@pytest.mark.parametrize(
    ("text", "day"),
    [
        ("Dec 15, 2026", date(2026, 12, 15)),
        ("Date paid: December 5, 2026", date(2026, 12, 5)),
        ("Foo 15, 2026", None),
        ("February 30, 2026", None),
        ("Due December 31, 2026\nPaid December 15, 2026", date(2026, 12, 15)),
    ],
)
def test_a_date_with_its_month_first(text: str, day: date | None) -> None:
    """R-G78, R-G4: "December 15, 2026" is read; no real date, or a future one, is passed over."""
    assert read_proof(text, DECEMBER).paid_on == day


@pytest.mark.parametrize(
    ("line", "amount"),
    [
        ("Subtotal $20.00 Total $21.20 Amount due $0.00 Amount paid $21.20", Decimal("21.20")),
        ("Total $21.20 Amount due $0.00 Amount paid $20.50", Decimal("20.50")),
        ("Amount paid\n$21.20", Decimal("21.20")),
        ("Amount paid: $21.20", Decimal("21.20")),
        ("Amount paid\n\n$21.20", Decimal("21.20")),
    ],
)
def test_the_amount_paid_is_the_money_after_its_label(line: str, amount: Decimal) -> None:
    """R-G78: a line may hold every total, so the first money of the line is not the one paid."""
    found = read_proof(f"Invoice number ABCDEFGH-0001\n{line}", DECEMBER)

    assert (found.amount, found.other_amounts) == (amount, False)


@pytest.mark.parametrize(
    ("text", "day"),
    [
        ("Date paid 12/05/2026", None),
        ("Date of issue November 28, 2026\nDate paid 12/05/2026", None),
        ("Date of issue November 28, 2026\nDate paid December 5, 2026", date(2026, 12, 5)),
        ("Date of issue November 28, 2026\nDate paid\nDecember 5, 2026", date(2026, 12, 5)),
        ("Date of issue November 28, 2026", date(2026, 11, 28)),
        ("Date paid\nInvoice total\nDecember 5, 2026", date(2026, 12, 5)),
        ("Date of issue November 28, 2026 Date paid December 5, 2026", date(2026, 12, 5)),
        ("Date of issue November 28, 2026\nDate paid\n\nDecember 5, 2026", date(2026, 12, 5)),
        ("Date of issue Date paid\nNovember 28, 2026 December 5, 2026", None),
        ("Date of issue November 28, 2026\nDate paid 2026-12-05", None),
    ],
)
def test_a_receipt_from_abroad_gives_the_day_it_was_paid(text: str, day: date | None) -> None:
    """R-G78: "Date paid" goes before other dates; a month in digits may be the day, so it is asked."""
    assert read_proof(f"Invoice number ABCDEFGH-0001\n{text}", DECEMBER).paid_on == day


@pytest.mark.parametrize("sign", ["CA$", "A$", "AU$", "AU$ ", "NZ$", "HK$", "MX$", "CAD$", "CAD $", "CA $"])
def test_another_countrys_dollar_is_not_read_as_us_dollars(sign: str) -> None:
    """R-G78: only soles and US dollars are read; any other money is asked."""
    found = read_proof(f"Invoice number ABCDEFGH-0001\nTotal {sign}21.20\nAmount paid {sign}21.20", DECEMBER)

    assert (found.amount, found.currency) == (None, None)


@pytest.mark.parametrize(
    "money", ["US$21.20", "U$ 21.20", "Total U$21.20", "Total$21.20", "USD 21.20", "USD $21.20", "$21.20"]
)
def test_us_dollars_are_read_however_they_are_written(money: str) -> None:
    """R-G4: a label glued to the "$" is no country."""
    assert read_proof(money, DECEMBER).currency == "USD"


def test_a_row_of_columns_gives_no_amount_paid() -> None:
    """R-G78, E-D885: which amount is the one paid is not known, so the reading is flagged and asked."""
    found = read_proof("Invoice number ABCDEFGH-0001\nTotal Amount paid\n$20.00 $21.20", DECEMBER)

    assert found.other_amounts


def _seconds_to_read(label: str, lines: int) -> float:
    text = "Invoice number: X1234\n" + (label + "\n") * lines
    started = time.perf_counter()
    reading.read_proof(text, date(2026, 12, 31))
    return time.perf_counter() - started


@pytest.mark.parametrize("label", ["amount paid", "date paid"])
def test_a_proof_of_endless_labels_is_read_in_linear_time(label: str) -> None:
    """Weekly audit 2026-12-31: a label with no value must not copy the rest of the lines each time.

    It checks the growth (12x the lines: about 12x the time, the quadratic scan about 144x), so a slow
    runner or coverage tracing does not matter.
    """
    small = float("inf")
    large = float("inf")
    for _ in range(4):  # interleaved, so a burst of load hits both sizes
        small = min(small, _seconds_to_read(label, 2_000))
        large = min(large, _seconds_to_read(label, 24_000))
    assert large / small < 48
