"""What ``sales``, and only ``sales``, asks of purchases (R-Q78)."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any

from psycopg import AsyncConnection

from invoicebot.channels.base import Button
from invoicebot.kernel.registry import ModuleContext, TaskContext
from invoicebot.modules.purchases import figures, ids, money, records, rights, sale_changes, screens_supplier
from invoicebot.modules.purchases.screens import CLOSED_STATES, button

__all__ = [
    "Cost",
    "SaleRequest",
    "cancel_button",
    "cancellable",
    "costs",
    "figures",
    "open_request",
    "requests_of",
    "sale_changed",
    "start_request",
]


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


async def cancellable(ctx: ModuleContext, number: str) -> tuple[int, list[SaleRequest]]:
    """How many requests of the sale ``number`` are not closed, and those this person may cancel."""
    still = [r for r in await requests_of(ctx.conn, number) if r.state not in CLOSED_STATES]
    visible = await rights.creators(ctx.conn, ctx.person, ctx.areas, ctx.now)
    mine = []
    for found in still:
        request = await records.get_request(ctx.conn, found.id)
        if request is not None and rights.allowed(visible, request.created_by):
            mine.append(found)
    return len(still), mine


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


async def sale_changed(
    task: TaskContext,
    conn: AsyncConnection[Any],
    number: str,
    version: int,
    sold: Sequence[tuple[int | None, Decimal]],
) -> None:
    """A sale sent its version ``version`` with the lines ``sold`` (R-Q66), in the caller's transaction."""
    await sale_changes.tell(task, conn, number, version, sold)


def open_request(request_id: int, title: str) -> Button:
    """A button that opens the request's card, which checks the presser's rights (R-Q77)."""
    return button(f"card_{request_id}", title)


def cancel_button(request_id: int, title: str, description: str | None) -> Button:
    """A button that asks before it cancels the request; Compras checks the presser (R-Q47, R-Q75)."""
    return button(f"cancel_{request_id}", title, description=description)
