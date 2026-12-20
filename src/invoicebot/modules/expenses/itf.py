"""The calculated ITF of the book (R-G41)."""

from __future__ import annotations

from collections.abc import Iterable
from decimal import ROUND_DOWN, Decimal
from typing import Final

ITF_CONCEPT: Final = "ITF -- calculado"
_STEP: Final = Decimal("1000")
_RATE: Final = Decimal("0.05")
_CENTS: Final = Decimal("0.01")


def charge(amount: Decimal) -> Decimal:
    """The ITF of one movement: 0.05 per full 1,000, in either direction."""
    return ((abs(amount) // _STEP) * _RATE).quantize(_CENTS, rounding=ROUND_DOWN)


def day_total(amounts: Iterable[Decimal]) -> Decimal:
    """The ITF of a day: the sum of each movement's charge, never of the sum."""
    return sum((charge(amount) for amount in amounts), Decimal("0.00")).quantize(_CENTS)
