"""The assembly check: units an assembler charged against units bought for the same sale (R-Q69)."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from psycopg import AsyncConnection

from invoicebot.kernel.igv import igv_pct
from invoicebot.kernel.registry import ModuleContext
from invoicebot.modules.catalog import api as catalog_api
from invoicebot.modules.purchases import check, money, records

_CENT = Decimal("0.01")
#: Who reads the catalog for a setting's list, which only /admin opens.
_ADMIN = frozenset({"admin"})


@dataclass(frozen=True, slots=True)
class Shortfall:
    """Units of ``product_id`` bought and not assembled, and what they cost with IGV."""

    product_id: int
    bought: Decimal
    assembled: Decimal
    value: Decimal
    currency: str
    supplier_ids: tuple[int, ...]


async def search(conn: AsyncConnection[Any], _side: int, text: str) -> Sequence[tuple[str, str]]:
    """The catalog products a side of a pair may be (R-A21)."""
    hits = await catalog_api.search(conn, _ADMIN, text)
    return [(str(hit.id), hit.title) for hit in hits if hit.kind == "product"]


async def names(conn: AsyncConnection[Any], product_ids: Sequence[str]) -> dict[str, str]:
    """The name of each product of a stored pair that still exists."""
    found = {}
    for product_id in product_ids:
        if product := await catalog_api.get_product(conn, _ADMIN, int(product_id)):
            found[product_id] = product.name
    return found


async def shortfalls(
    ctx: ModuleContext,
    matching: catalog_api.Matching,
    request: records.Request,
    pairs: Sequence[tuple[str, str]],
) -> tuple[Shortfall, ...]:
    """What the request's invoice shows was bought for its sale and not assembled.

    Only an XML invoice has lines to read. Quantities are compared in units, by each product's factor.
    """
    invoice = await records.invoice_of(ctx.conn, request.id)
    if invoice is None or not pairs:
        return ()
    charged = await check.products_of(ctx, matching, invoice.lines)
    ordered = await records.ordered_lines(ctx.conn, request.number)
    found = []
    for service_id, assembled_id in ((int(first), int(second)) for first, second in pairs):
        quantity = sum((q for product, q in charged if product == service_id), Decimal(0))
        lines = [line for line in ordered if line.product_id == assembled_id and money.counted(line)]
        service = await catalog_api.get_product(ctx.conn, ctx.areas, service_id)
        product = await catalog_api.get_product(ctx.conn, ctx.areas, assembled_id)
        if not quantity or not lines or service is None or product is None:
            continue
        bought = sum((line.quantity for line in lines), Decimal(0))
        assembled = quantity * service.factor
        gap = bought * product.factor - assembled
        if gap <= 0:
            continue
        paid = money.totals(lines, lines[-1].includes_igv, igv_pct(ctx.settings)).gross
        value = (paid * gap / (bought * product.factor)).quantize(_CENT, rounding=ROUND_HALF_UP)
        suppliers = tuple(dict.fromkeys(line.supplier_id for line in lines))
        units = bought * product.factor
        found.append(Shortfall(assembled_id, units, assembled, value, lines[-1].currency, suppliers))
    return tuple(found)
