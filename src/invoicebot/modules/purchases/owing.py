"""Por pagar: which requests still owe money or an invoice, oldest order first (R-Q72)."""

from __future__ import annotations

from collections.abc import Set as AbstractSet
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from psycopg import AsyncConnection

from invoicebot.modules.expenses import api as expenses_api
from invoicebot.modules.purchases import money, records


@dataclass(frozen=True, slots=True)
class Owing:
    """A request on the list: ``owed`` above zero, or paid with its invoice still to come."""

    order: records.Order
    owed: Decimal
    #: The expense's folder when only the invoice is missing, else None.
    folder: str | None = None


async def listing(conn: AsyncConnection[Any], creators: AbstractSet[str] | None) -> list[Owing]:
    """Return the confirmed requests of ``creators`` (None: everyone) that are not settled."""
    orders = await records.orders(conn, creators)
    standings = await expenses_api.standings(
        conn, [order.expense_id for order in orders if order.expense_id is not None]
    )
    found = []
    for order in orders:
        owed = money.owed(order.gross, order.paid, order.refunded, order.noted)
        if owed > 0:
            found.append(Owing(order, owed))
            continue
        standing = None if order.expense_id is None else standings.get(order.expense_id)
        if order.paid and not order.invoiced and standing is not None and standing.invoice_missing:
            found.append(Owing(order, Decimal(0), standing.folder))
    return found
