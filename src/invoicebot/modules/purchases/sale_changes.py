"""A sale that changed after its goods were ordered (R-Q66). Nothing is sent by itself."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import replace
from decimal import Decimal
from typing import Any

from psycopg import AsyncConnection

from invoicebot.kernel.registry import TaskContext
from invoicebot.modules.catalog import api as catalog_api
from invoicebot.modules.purchases import ids, records
from invoicebot.modules.purchases.screens import button, listing_of

_AREAS = frozenset({ids.AREA})


async def _wanted(
    conn: AsyncConnection[Any], sold: Sequence[tuple[int | None, Decimal]]
) -> dict[int, Decimal]:
    """The sale's (product, quantity sold) by product, in purchase units, as ``suggest.to_buy`` asks."""
    wanted: dict[int, Decimal] = {}
    for product_id, quantity in sold:
        if product_id is None:
            continue
        if product := await catalog_api.get_product(conn, _AREAS, product_id):
            total = wanted.get(product.id, Decimal(0)) + quantity * product.factor
            wanted[product.id] = min(total, records.QUANTITY_MAX)
    return wanted


async def _grouped(
    conn: AsyncConnection[Any], lines: Sequence[records.Line]
) -> dict[int, list[records.Line]]:
    """The lines by the catalog product asked for; the asked id when it is gone."""
    grouped: dict[int, list[records.Line]] = {}
    for line in lines:
        product = await catalog_api.get_product(conn, _AREAS, line.asked_product_id)
        key = line.asked_product_id if product is None else product.id
        grouped.setdefault(key, []).append(line)
    return grouped


async def requantified(
    conn: AsyncConnection[Any], lines: Sequence[records.Line], wanted: Mapping[int, Decimal]
) -> list[records.Line]:
    """The lines at the quantities the sale asks now; a product it dropped is not asked.

    A product whose lines already add up to what the sale asks keeps them; one with a new
    quantity keeps its first line at that quantity; one absent from the sale is dropped.
    """
    grouped = await _grouped(conn, lines)
    kept: list[records.Line] = []
    for key, group in grouped.items():
        quantity = wanted.get(key, Decimal(0))
        if quantity == sum((line.quantity for line in group), Decimal(0)):
            kept.extend(group)
        elif quantity > 0:
            kept.append(replace(group[0], quantity=quantity))
    return kept or list(lines)


async def difference(
    conn: AsyncConnection[Any], request: records.Request, texts: Mapping[str, str]
) -> tuple[str, str] | None:
    """What the sale now asks and what was ordered, for the products that differ; None when none do."""
    wanted = await records.sale_wanted(conn, request.id)
    version = await records.shown_version(conn, request)
    if wanted is None or version is None or request.state != "accepted":
        return None
    ordered: dict[int, records.Line] = {}
    grouped = await _grouped(conn, await records.version_lines(conn, version.id))
    for key, group in grouped.items():
        total = sum((line.quantity for line in group), Decimal(0))
        ordered[key] = replace(group[0], quantity=total)
    asked, bought = [], []
    for key, line in ordered.items():
        if (quantity := wanted.get(key, Decimal(0))) != line.quantity:
            asked.append(replace(line, quantity=quantity))
            bought.append(line)
    if not asked:
        return None
    return await listing_of(conn, _AREAS, asked, texts), await listing_of(conn, _AREAS, bought, texts)


async def tell(
    task: TaskContext,
    conn: AsyncConnection[Any],
    number: str,
    version: int,
    sold: Sequence[tuple[int | None, Decimal]],
) -> None:
    """Keep the new quantities and tell each purchase's creator what no longer matches (CP-047)."""
    wanted = await _wanted(conn, sold)
    for request_id in await records.ordered_of(conn, number):
        await records.set_sale_wanted(conn, request_id, wanted)
        request = await records.get_request(conn, request_id)
        if request is None or (found := await difference(conn, request, task.texts)) is None:
            continue
        supplier = await catalog_api.get_supplier(conn, _AREAS, request.supplier_id)
        name = "" if supplier is None else supplier.short_name
        await task.notify(
            conn,
            request.created_by,
            "CP-047",
            record=f"{request.number} · {name}",
            buttons=(
                button("salechange", task.texts["CP-137"], request.id),
                button("later", task.texts["CP-131"], request.id),
            ),
            version=version,
            changes=found[0],
            supplier=name,
            ordered=found[1],
        )
