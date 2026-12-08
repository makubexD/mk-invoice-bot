"""What Compras tells results about money (R-W8, R-W11, R-W18). Reads only."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from psycopg import AsyncConnection

from invoicebot.modules.purchases import money, records

_CENTS = Decimal("0.01")
#: A sale's requests that are still alive, with the order each confirmed.
_BOUGHT_SQL = """
    SELECT p.short_name, r.currency, r.invoice_doc, r.invoice_total,
           r.invoice_lines->>'currency', v.total_net, v.total_gross,
           coalesce((SELECT sum(n.amount) FROM purchases_credit_notes n WHERE n.request_id = r.id), 0)
    FROM purchases_requests r
    JOIN catalog_parties p ON p.id = r.supplier_id
    LEFT JOIN purchases_versions v ON v.request_id = r.id AND v.version = r.final_version
    WHERE r.number = %s AND r.from_sale AND r.state NOT IN ('cancelled', 'rejected')
    ORDER BY r.id
"""


@dataclass(frozen=True)
class Bought:
    """What one supplier was bought for a sale, in the invoice's currency, else the request's.

    ``net`` is without IGV and ``gross`` with it; both are None while no order is confirmed.
    ``invoice`` is the supplier invoice's number, None while it has not arrived.
    """

    supplier: str
    currency: str
    invoice: str | None
    net: Decimal | None
    gross: Decimal | None


def _of(
    invoiced: Decimal | None, order_net: Decimal | None, order_gross: Decimal | None, noted: Decimal
) -> tuple[Decimal | None, Decimal | None]:
    """The invoice in the order's net to gross proportion, else the order, less the credit notes."""
    if order_net is None or order_gross is None or order_gross == 0:
        return None, None
    gross = (order_gross if invoiced is None else invoiced) - noted
    return (gross * order_net / order_gross).quantize(_CENTS, rounding=ROUND_HALF_UP), gross


async def bought(conn: AsyncConnection[Any], number: str) -> list[Bought]:
    """The goods of the sale ``number``, one per supplier request, oldest first."""
    cur = await conn.execute(_BOUGHT_SQL, (number,))
    found = []
    for supplier, currency, doc, invoiced, billed, order_net, order_gross, noted in await cur.fetchall():
        net, gross = _of(invoiced, order_net, order_gross, noted)
        # A credit note is in its invoice's currency; the order only gives the net to gross proportion.
        if invoiced is not None and billed:
            currency = billed
        found.append(Bought(supplier, currency, doc, net, gross))
    return found


async def supplier_expenses(conn: AsyncConnection[Any]) -> list[int]:
    """The ids of every gasto Compras opened: goods, never a gasto of their own (R-W8)."""
    cur = await conn.execute("SELECT expense_id FROM purchases_requests WHERE expense_id IS NOT NULL")
    return [row[0] for row in await cur.fetchall()]


async def to_pay(conn: AsyncConnection[Any]) -> dict[str, Decimal]:
    """What is still to pay suppliers, per currency: confirmed requests with a balance."""
    total: defaultdict[str, Decimal] = defaultdict(Decimal)
    for order in await records.orders(conn, None):
        owed = money.owed(order.gross, order.paid, order.refunded, order.noted)
        if owed > 0:
            total[order.currency] += owed
    return dict(total)
