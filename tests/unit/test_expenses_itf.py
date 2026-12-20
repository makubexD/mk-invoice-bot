"""R-G41: the calculated ITF of the book, 0.05 per full 1,000 of each movement."""

from __future__ import annotations

from decimal import Decimal

import pytest

from invoicebot.modules.expenses.book import ITF_CONCEPT, ITF_CONCEPTS, ITF_UNVERIFIED
from invoicebot.modules.expenses.itf import charge, day_total


@pytest.mark.parametrize(
    ("amount", "expected"),
    [
        ("0", "0.00"),
        ("999.99", "0.00"),
        ("1000", "0.05"),
        ("1999.99", "0.05"),
        ("2000", "0.10"),
        ("-1500", "0.05"),
    ],
)
def test_charge_is_five_cents_per_full_thousand(amount: str, expected: str) -> None:
    """R-G41: each movement pays 0.05 per full 1,000, in either direction."""
    assert charge(Decimal(amount)) == Decimal(expected)


def test_day_total_charges_each_movement_not_the_sum() -> None:
    """R-G41: two movements just under 1,000 pay 0.10, not 0.00 on their sum."""
    assert day_total([Decimal("1999.99"), Decimal("1999.99")]) == Decimal("0.10")


def test_day_total_of_no_movements_is_zero() -> None:
    """R-G41: a day without movements has no ITF."""
    assert day_total([]) == Decimal("0.00")


def test_itf_concept_text() -> None:
    """R-G41: the book names the calculated ITF row 'ITF -- calculado'."""
    assert ITF_CONCEPT == "ITF -- calculado"


def test_itf_unverified_concept_text_and_set() -> None:
    """R-G46: a closed month's ITF row reads 'ITF -- sin verificar', and ITF_CONCEPTS holds all three."""
    assert ITF_UNVERIFIED == "ITF -- sin verificar"
    assert frozenset({ITF_CONCEPT, "ITF", ITF_UNVERIFIED}) == ITF_CONCEPTS
