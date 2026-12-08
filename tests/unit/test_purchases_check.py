"""R-Q68: where a supplier's invoice differs from the final version."""

from __future__ import annotations

from decimal import Decimal

import pytest

from invoicebot.modules.purchases.check import Gap, differences

_ORDERED = {1: Decimal(10), 2: Decimal(5)}
_ALL = [(1, Decimal(10)), (2, Decimal(5))]


@pytest.mark.parametrize(
    ("invoiced", "total", "same_currency", "expected"),
    [
        (_ALL, "100.00", True, ()),
        ([], "100.00", True, ()),
        ([(1, Decimal(8)), (2, Decimal(5))], "90.00", True, (Gap(1, Decimal(10), Decimal(8)),)),
        ([(1, Decimal(8)), (None, Decimal(5))], "90.00", True, (Gap(None, Decimal(100), Decimal(90)),)),
        (_ALL, "100.01", True, (Gap(None, Decimal(100), Decimal("100.01")),)),
        (_ALL, "100.00", False, (Gap(None, Decimal(100), Decimal(100)),)),
    ],
    ids=[
        "equal by lines",
        "equal by total",
        "a quantity short",
        "an unmatched line falls back to the total",
        "a cent apart",
        "another currency",
    ],
)
def test_differences_compares_lines_when_all_match_and_always_the_totals(
    invoiced: list[tuple[int | None, Decimal]],
    total: str,
    same_currency: bool,
    expected: tuple[Gap, ...],
) -> None:
    """R-Q68: line by line when every line is a product, else by total with IGV."""
    gaps = differences(_ORDERED, invoiced, (Decimal("100.00"), Decimal(total)), same_currency=same_currency)

    assert gaps == expected
