"""Reading a payment proof and an invoice number (R-G4, R-G13, E-D045)."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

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
