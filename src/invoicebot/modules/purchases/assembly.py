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
from invoicebot.modules.purchases import money, records, rights

_CENT = Decimal("0.01")
#: Who reads the catalog for a setting's list, which only /admin opens.
_ADMIN = frozenset({"admin"})


@dataclass(frozen=True, slots=True)
class Shortfall:
    """Units of ``product_id`` bought and not assembled, and what they cost with IGV."""

    product_id: int
    bought: Decimal
    assembled: Decimal
    #: ``(currency, amount)``: the purchases of a sale may be in more than one.
    values: tuple[tuple[str, Decimal], ...]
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
    request: records.Request,
    pairs: Sequence[tuple[str, str]],
    charged: Sequence[tuple[int | None, Decimal]],
) -> tuple[Shortfall, ...]:
    """What the request's invoice shows was bought for its sale and not assembled.

    Only an XML invoice has lines to read. Quantities are compared in units, by each product's factor.
    """
    if not charged or not pairs:
        return ()
    ordered = await records.ordered_lines(ctx.conn, request.number)
    visible = await rights.creators(ctx.conn, ctx.person, ctx.areas, ctx.now)
    found = []
    for service_id, assembled_id in ((int(first), int(second)) for first, second in pairs):
        quantity = sum((q for product, q in charged if product == service_id), Decimal(0))
        lines = [line for line in ordered if line.product_id == assembled_id and money.counted(line)]
        service = await catalog_api.get_product(ctx.conn, ctx.areas, service_id)
        product = await catalog_api.get_product(ctx.conn, ctx.areas, assembled_id)
        if not quantity or not lines or service is None or product is None:
            continue
        bought = sum((line.quantity for line in lines), Decimal(0)) * product.factor
        assembled = quantity * service.factor
        if bought <= assembled:
            continue
        # The counts are the whole sale's; suppliers and money only of requests this person sees.
        seen = [line for line in lines if rights.allowed(visible, line.created_by)]
        suppliers = tuple(dict.fromkeys(line.supplier_id for line in seen))
        whole = len(seen) == len(lines)
        values = _values(lines, (bought - assembled) / bought, igv_pct(ctx.settings)) if whole else ()
        found.append(Shortfall(assembled_id, bought, assembled, values, suppliers))
    return tuple(found)


def _values(
    lines: Sequence[records.OrderedLine], share: Decimal, rate: Decimal
) -> tuple[tuple[str, Decimal], ...]:
    """The share of what the lines cost with IGV, by currency, each line by its own IGV flag."""
    paid: dict[str, Decimal] = {}
    for line in lines:
        gross = money.totals([line], line.includes_igv, rate).gross
        paid[line.currency] = paid.get(line.currency, Decimal(0)) + gross
    return tuple(
        (currency, (amount * share).quantize(_CENT, rounding=ROUND_HALF_UP))
        for currency, amount in paid.items()
    )
