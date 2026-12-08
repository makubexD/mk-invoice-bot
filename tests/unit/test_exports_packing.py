"""The packing list's weights (R-E22, R-E23)."""

from __future__ import annotations

from decimal import Decimal

import pytest

from invoicebot.modules.exports.packing import spread, typed_net_weight


def _kg(*values: str) -> list[Decimal]:
    return [Decimal(value) for value in values]


def test_spread_rounds_half_up_and_the_last_line_takes_the_rest() -> None:
    """R-E23: the gross weights add up to the ticket."""
    gross = spread(_kg("7200", "1872", "2240", "2000"), Decimal("22100"))

    assert gross == _kg("11953.13", "3107.81", "3718.75", "3320.31")
    assert sum(gross) == Decimal("22100.00")


def test_spread_of_one_line_is_the_ticket() -> None:
    """R-E23: one line carries the whole weight."""
    assert spread(_kg("7200"), Decimal("22100")) == _kg("22100")


def test_spread_of_a_net_total_equal_to_the_ticket_keeps_each_net() -> None:
    """R-E22: the net total may equal the ticket's weight."""
    assert spread(_kg("10", "20"), Decimal("30")) == _kg("10", "20")


@pytest.mark.parametrize("nets", [[], ["0"], ["22100.001"]])
def test_spread_refuses_what_it_cannot_share(nets: list[str]) -> None:
    """R-E22: no line, no weight, or more net than the ticket."""
    with pytest.raises(ValueError, match="cannot spread"):
        spread(_kg(*nets), Decimal("22100"))


@pytest.mark.parametrize(
    ("text", "kg"),
    [("7.2", "7.2"), (" 12 KG ", "12"), ("0.001kg", "0.001"), ("999.999", "999.999")],
)
def test_typed_net_weight_reads_kilograms(text: str, kg: str) -> None:
    """R-E22: above 0 and under 1,000 kg."""
    assert typed_net_weight(text) == Decimal(kg)


@pytest.mark.parametrize("text", ["0", "1000", "7,2", "-1", "1.0001", "doce", ""])
def test_typed_net_weight_refuses_the_rest(text: str) -> None:
    """R-E22: out of range or not a number with a decimal point."""
    assert typed_net_weight(text) is None
