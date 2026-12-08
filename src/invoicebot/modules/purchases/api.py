"""What ``sales``, and only ``sales``, asks of purchases (R-Q78)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any

from psycopg import AsyncConnection

from invoicebot.channels.base import Button
from invoicebot.modules.purchases import money, records
from invoicebot.modules.purchases.screens import button

__all__ = ["Cost", "SaleRequest", "costs", "open_request", "requests_of"]


@dataclass(frozen=True, slots=True)
class Cost:
    """What one purchase unit was ordered at, without IGV."""

    price: Decimal
    currency: str
    confirmed_at: datetime


@dataclass(frozen=True, slots=True)
class SaleRequest:
    """One request made for a sale."""

    id: int
    supplier_id: int
    state: str


async def costs(conn: AsyncConnection[Any], number: str, igv_pct: Decimal) -> dict[int, Cost]:
    """The cost of each product the sale ``number`` has ordered, the newest order winning (R-Q26).

    Keyed by the product asked for, so an accepted REEMPLAZO still prices the sale's line. It asks
    no ``compras`` right: a seller sees the cost inside their own quotation, which ``sales`` checks
    (R-Q49).
    """
    found: dict[int, Cost] = {}
    for line in await records.ordered_lines(conn, number):
        if line.price is None or not money.counted(line):
            continue
        net = money.net_price(line.price, line.includes_igv, igv_pct)
        found[line.asked_product_id] = Cost(net, line.currency, line.confirmed_at)
    return found


async def requests_of(conn: AsyncConnection[Any], number: str) -> list[SaleRequest]:
    """Every request of the sale ``number``, oldest first (R-Q47)."""
    return [SaleRequest(*row) for row in await records.states_of(conn, number)]


def open_request(request_id: int, title: str) -> Button:
    """A button that opens the request's card, which checks the presser's rights (R-Q77)."""
    return button(f"card_{request_id}", title)
