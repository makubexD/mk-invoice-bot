"""The cost, suggested price and margin of a quotation's lines (R-Q26, R-Q27).

Cost is in soles without IGV, per export unit. A rate is soles per unit of the quotation's currency;
None means the quotation is in soles.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from invoicebot.modules.catalog import api as catalog_api
from invoicebot.modules.sales.records import Line

_COST_STEP = Decimal("0.0001")
_CENT = Decimal("0.01")
_HUNDRED = Decimal(100)


@dataclass(frozen=True, slots=True)
class LineCost:
    """A product's cost and the supplier whose price gave it."""

    cost_pen: Decimal
    supplier: str


@dataclass(frozen=True, slots=True)
class Summary:
    """The cost of the lines that have one, and the margin on those that also have a price."""

    cost_pen: Decimal | None
    margin_pct: Decimal | None


def line_cost(
    found: catalog_api.CostPrices, igv_pct: Decimal, usd_rates: Mapping[date, Decimal]
) -> LineCost | None:
    """The lowest of the newest prices, per export unit.

    A price in dollars takes the rate of its date. Without that rate, or in another currency, a
    price gives no cost.
    """
    costs = []
    for price in found.prices:
        rate = Decimal(1) if price.currency == "PEN" else None
        if price.currency == "USD":
            rate = usd_rates.get(price.priced_on)
        if rate is None:
            continue
        net = price.amount * _HUNDRED / (_HUNDRED + igv_pct) if price.includes_igv else price.amount
        cost = (net * rate * found.factor).quantize(_COST_STEP, rounding=ROUND_HALF_UP)
        costs.append(LineCost(cost, price.supplier))
    return min(costs, key=lambda cost: cost.cost_pen, default=None)


def suggested(cost_pen: Decimal, margin_pct: Decimal, rate: Decimal | None) -> Decimal:
    """Cost plus the margin, in the quotation's currency, rounded half up to cents."""
    price = cost_pen * (_HUNDRED + margin_pct) / _HUNDRED / (rate or Decimal(1))
    return price.quantize(_CENT, rounding=ROUND_HALF_UP)


def summary(lines: Iterable[Line], rate: Decimal | None) -> Summary:
    """Total cost and resulting margin; a line without a cost counts in neither."""
    cost = compared = sale = Decimal(0)
    costed = False
    for line in lines:
        if line.cost_pen is None:
            continue
        costed = True
        cost += line.quantity * line.cost_pen
        if line.price is not None:
            compared += line.quantity * line.cost_pen
            sale += line.quantity * line.price * (rate or Decimal(1))
    if not costed:
        return Summary(None, None)
    margin = None if not compared else (sale - compared) * _HUNDRED / compared
    return Summary(
        cost.quantize(_CENT, rounding=ROUND_HALF_UP),
        None if margin is None else margin.quantize(_CENT, rounding=ROUND_HALF_UP),
    )
