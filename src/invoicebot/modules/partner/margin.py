"""R-PD6, R-PD7: markup parsing and USD margin figures, pure Decimal math."""

import re
from collections.abc import Iterable
from decimal import ROUND_HALF_UP, Decimal

_CENT = Decimal("0.01")
_MARKUP = re.compile(r"^\d{1,2}(?:[.,]\d)?$")
_MAX_MARKUP = Decimal("99.9")


def parse_markup(text: str) -> Decimal | None:
    """R-PD6: parse a markup of 0 to 99.9 with at most one decimal, ',' or '.'; else None."""
    cleaned = text.strip()
    if not _MARKUP.fullmatch(cleaned):
        return None
    value = Decimal(cleaned.replace(",", "."))
    return value if value <= _MAX_MARKUP else None


def unit_price_usd(cost_pen: Decimal, markup_pct: Decimal, rate: Decimal) -> Decimal:
    """R-PD7: unit price in USD from a PEN cost, a markup percentage and a PEN/USD rate."""
    price = cost_pen * (Decimal("1") + markup_pct / Decimal("100")) / rate
    return price.quantize(_CENT, rounding=ROUND_HALF_UP)


def line_total(quantity: Decimal, unit_price: Decimal) -> Decimal:
    """R-PD7: line total from a quantity and a USD unit price, rounded to 2 decimals half-up."""
    return (quantity * unit_price).quantize(_CENT, rounding=ROUND_HALF_UP)


def quote_total(line_totals: Iterable[Decimal]) -> Decimal:
    """R-PD7: quotation total as the plain sum of the line totals."""
    return sum(line_totals, Decimal("0"))
