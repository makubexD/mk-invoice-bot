"""What ``sales``, and only ``sales``, asks of purchases (R-Q78)."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any

from psycopg import AsyncConnection

from invoicebot.channels.base import Button
from invoicebot.kernel.registry import ModuleContext
from invoicebot.modules.purchases import ids, money, records, rights, screens_supplier
from invoicebot.modules.purchases.screens import button

__all__ = ["Cost", "SaleRequest", "costs", "open_request", "requests_of", "start_request"]


@dataclass(frozen=True, slots=True)
class Cost:
    """What one purchase unit was ordered at, without IGV."""

    price: Decimal
    currency: str
    confirmed_at: datetime
    supplier_id: int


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
        found[line.asked_product_id] = Cost(net, line.currency, line.confirmed_at, line.supplier_id)
    return found


async def requests_of(conn: AsyncConnection[Any], number: str) -> list[SaleRequest]:
    """Every request of the sale ``number``, oldest first (R-Q47)."""
    return [SaleRequest(*row) for row in await records.states_of(conn, number)]


async def start_request(
    ctx: ModuleContext, number: str, folder_id: str | None, wanted: Sequence[tuple[int | None, Decimal]]
) -> bool:
    """Hand the person over to Compras to ask for what the sale still needs (R-Q52).

    ``wanted`` is each of the sale's lines: its product, if it has one, and the quantity sold.
    False, with nothing done, for a person who may not buy (R-Q77), whatever button was shown.
    """
    visible = await rights.creators(ctx.conn, ctx.person, ctx.areas, ctx.now)
    if not rights.allowed(visible, ctx.person):
        return False
    await screens_supplier.start(ctx.hand_over(ids.NAME), number, folder_id, wanted)
    return True


def open_request(request_id: int, title: str) -> Button:
    """A button that opens the request's card, which checks the presser's rights (R-Q77)."""
    return button(f"card_{request_id}", title)
