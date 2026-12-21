"""R-PD6, R-PD7: markup parsing and USD margin figures on Decimal."""

from decimal import Decimal

import pytest

from invoicebot.modules.partner.margin import (
    line_total,
    parse_markup,
    quote_total,
    unit_price_usd,
)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("12", "12"),
        ("12,5", "12.5"),
        ("12.5", "12.5"),
        ("0", "0"),
        ("99.9", "99.9"),
        (" 12,5 ", "12.5"),
    ],
)
def test_parse_markup_valid(text: str, expected: str) -> None:
    """R-PD6: valid markup texts parse to their Decimal value."""
    assert parse_markup(text) == Decimal(expected)


@pytest.mark.parametrize("text", ["-1", "100", "abc", "12,55", "", "12.", ",5", "100.0"])
def test_parse_markup_invalid(text: str) -> None:
    """R-PD6: invalid markup texts give None."""
    assert parse_markup(text) is None


def test_unit_and_line_price() -> None:
    """R-PD7: cost 3100 PEN, 15%, rate 3.75, quantity 3 gives unit 950.67 and line 2852.01."""
    unit = unit_price_usd(Decimal("3100"), Decimal("15"), Decimal("3.75"))
    assert unit == Decimal("950.67")
    assert line_total(Decimal("3"), unit) == Decimal("2852.01")


def test_quote_total_is_sum_of_rounded_lines() -> None:
    """R-PD7: the sum of rounded lines wins over rounding the unrounded sum."""
    unit = unit_price_usd(Decimal("10.00"), Decimal("0"), Decimal("3.00"))
    assert unit == Decimal("3.33")
    lines = [line_total(Decimal("1"), unit), line_total(Decimal("1"), unit)]
    assert quote_total(lines) == Decimal("6.66")
