"""Edge review 6 of expenses: what the reading rules take from foreign-looking receipts and names."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from invoicebot.modules.expenses import reading

TODAY = date(2026, 12, 15)


@pytest.mark.parametrize(
    "text",
    ["F001-١٢٣", "F001-123４", "Factura F001-１２３", "B001-٠٠٥"],
)
def test_series_number_with_non_ascii_digits_is_no_document(text: str) -> None:
    """R-G13: a number written in other scripts' digits is never filed as the invoice number."""
    assert reading.doc_from_text(text) is None


def test_series_number_in_ascii_digits_still_reads_beside_other_digits() -> None:
    """R-G13: the plain form is unchanged."""
    assert reading.doc_from_text("Factura F001-00123 gracias") == ("factura", "F001-123")


@pytest.mark.parametrize(
    ("text", "amount"),
    [
        ("Subtotal S/ 10.00\nIGV S/ 1.80\nTotal S/ 11.80", Decimal("11.80")),
        ("SUBTOTAL: S/ 10.00\nTOTAL: S/ 11.80", Decimal("11.80")),
        ("SUB TOTAL S/ 10.00\nIGV S/ 1.80\nTOTAL S/ 11.80", Decimal("11.80")),
        ("Sub-total S/ 10.00\nTotal S/ 11.80", Decimal("11.80")),
        ("TotalS/ 11.80\nIGV S/ 1.80", Decimal("11.80")),
        ("Monto total S/ 20.00", Decimal("20.00")),
    ],
)
def test_subtotal_is_not_the_total(text: str, amount: Decimal) -> None:
    """R-G4: only the whole word names the total, so a subtotal line is not the amount paid."""
    assert reading.read_proof(text, TODAY).amount == amount


def test_only_a_subtotal_with_other_money_is_asked() -> None:
    """R-G4: a subtotal and another unlabelled money give no amount."""
    assert reading.read_proof("Subtotal S/ 10.00\nS/ 11.80", TODAY).amount is None


@pytest.mark.parametrize(
    "text",
    ["Importe: S/ 1 234.50", "S/ 1 234.50", "Total S/ 1 234.50\nS/ 99.00", "USD 12 500"],
)
def test_thousands_set_apart_by_a_space_are_asked_not_cut(text: str) -> None:
    """R-G4: "S/ 1 234.50" is never read as S/ 1; the amount is asked."""
    assert reading.read_proof(text, TODAY).amount is None


@pytest.mark.parametrize(
    ("text", "amount"),
    [("S/ 15.00 123", Decimal("15.00")), ("S/ 15 1234", Decimal("15")), ("S/ 15 12", Decimal("15"))],
)
def test_a_following_number_that_is_no_thousands_group_is_left_alone(
    text: str, amount: Decimal | None
) -> None:
    """R-G4: cents already written, or a group that is not three digits, keep the money as read."""
    assert reading.read_proof(text, TODAY).amount == amount
