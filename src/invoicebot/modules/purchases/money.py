"""What a purchase version adds up to, without and with IGV (R-Q58, E-D161)."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from typing import Protocol

_CENT = Decimal("0.01")
_PRICE = Decimal("0.0001")
_HUNDRED = Decimal(100)
#: A REEMPLAZO that is still pending, or refused, is not part of the offer (R-Q59).
_COUNTED = frozenset({"none", "accepted"})


class Priced(Protocol):
    """A line as the totals read it; no ``price`` means the supplier gave none."""

    @property
    def quantity(self) -> Decimal: ...
    @property
    def price(self) -> Decimal | None: ...
    @property
    def replacement(self) -> str: ...


@dataclass(frozen=True, slots=True)
class Totals:
    """A version's total without IGV (the sale's cost) and with it (what is owed)."""

    net: Decimal
    gross: Decimal


def _cents(amount: Decimal) -> Decimal:
    return amount.quantize(_CENT, rounding=ROUND_HALF_UP)


def counted(line: Priced) -> bool:
    """Whether the line is part of the offer: priced, and no REEMPLAZO still open or refused."""
    return line.price is not None and line.replacement in _COUNTED


def net_price(price: Decimal, includes_igv: bool, igv_pct: Decimal) -> Decimal:
    """A unit price without IGV, to the four decimals a price keeps (E-D161)."""
    if not includes_igv:
        return price
    return (price * _HUNDRED / (_HUNDRED + igv_pct)).quantize(_PRICE, rounding=ROUND_HALF_UP)


def totals(lines: Iterable[Priced], includes_igv: bool, igv_pct: Decimal) -> Totals:
    """Sum the rounded line amounts as typed, and derive the other total from the IGV rate."""
    typed = sum(
        (_cents(line.quantity * line.price) for line in lines if counted(line) and line.price is not None),
        Decimal("0.00"),
    )
    with_igv = _HUNDRED + igv_pct
    if includes_igv:
        return totals_of(typed, igv_pct)
    return Totals(net=typed, gross=_cents(typed * with_igv / _HUNDRED))


def totals_of(gross: Decimal, igv_pct: Decimal) -> Totals:
    """A total that includes IGV, with the amount without it."""
    return Totals(net=_cents(gross * _HUNDRED / (_HUNDRED + igv_pct)), gross=gross)


def returnable(paid: Decimal, refunded: Decimal) -> Decimal:
    """What was paid and has not come back: the most a refund may be (R-Q70, E-D386)."""
    return max(paid - refunded, Decimal(0))


def owed(gross: Decimal, paid: Decimal, refunded: Decimal, noted: Decimal) -> Decimal:
    """What is still to pay on a request, in its currency; below zero the supplier owes it back (R-Q64).

    ``noted`` is the credit notes' total. A note counts only toward a return, and moves the balance up to
    zero at most, so one for an already lowered quotation is never counted twice (E-D295).
    """
    balance = gross - paid + refunded
    if balance >= 0:
        return balance
    return min(balance + noted, Decimal(0))
