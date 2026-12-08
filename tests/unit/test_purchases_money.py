"""What a purchase version adds up to (R-Q58, E-D161)."""

from __future__ import annotations

from decimal import Decimal

import pytest

from invoicebot.modules.purchases import money
from invoicebot.modules.purchases.records import Line

IGV = Decimal(18)


def _line(quantity: str, price: str | None, replacement: str = "none") -> Line:
    amount = None if price is None else Decimal(price)
    return Line(1, 2, Decimal(quantity), "UND", amount, replacement)


@pytest.mark.parametrize(
    ("includes_igv", "net", "gross"),
    [(False, "100.00", "118.00"), (True, "84.75", "100.00")],
)
def test_totals_derive_the_other_total_from_the_typed_one(includes_igv: bool, net: str, gross: str) -> None:
    """R-Q58: prices typed with or without IGV give both totals."""
    result = money.totals([_line("4", "25")], includes_igv, IGV)

    assert (str(result.net), str(result.gross)) == (net, gross)


def test_totals_round_each_line_half_up_before_summing() -> None:
    """R-Q58: 4-decimal prices; each line is rounded to cents, then summed."""
    result = money.totals([_line("1", "0.1250"), _line("3", "0.0050")], False, IGV)

    assert result.net == Decimal("0.15")  # 0.125 -> 0.13, 0.015 -> 0.02
    assert result.gross == Decimal("0.18")


def test_totals_leave_out_a_replacement_not_accepted() -> None:
    """R-Q59: a pending or refused REEMPLAZO, and a line with no price, count in neither total."""
    lines = [
        _line("1", "10"),
        _line("1", "20", "accepted"),
        _line("1", "400", "pending"),
        _line("1", "800", "rejected"),
        _line("1", None),
    ]

    assert money.totals(lines, False, IGV).net == Decimal("30.00")
