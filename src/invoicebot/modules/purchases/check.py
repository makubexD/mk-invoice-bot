"""The supplier's invoice against the final version: where they differ (R-Q68)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from decimal import Decimal

from invoicebot.kernel.registry import ModuleContext
from invoicebot.modules.catalog import api as catalog_api
from invoicebot.modules.purchases import money, records


@dataclass(frozen=True, slots=True)
class Gap:
    """One difference: quantities of ``product_id``, or, with none, the totals with IGV."""

    product_id: int | None
    bought: Decimal
    invoiced: Decimal
    #: The invoice's currency when it is not the request's.
    currency: str | None = None


def differences(
    ordered: Mapping[int, Decimal],
    invoiced: Sequence[tuple[int | None, Decimal]],
    totals: tuple[Decimal, Decimal],
    *,
    same_currency: bool,
) -> tuple[Gap, ...]:
    """Compare line by line when every invoiced line is a product, and always the totals with IGV.

    ``totals`` is what was quoted and what was invoiced. Another currency always differs.
    """
    quoted, total = totals
    gaps: list[Gap] = []
    if same_currency and invoiced and all(product is not None for product, _ in invoiced):
        got: dict[int, Decimal] = {}
        for product, quantity in invoiced:
            if product is not None:
                got[product] = got.get(product, Decimal(0)) + quantity
        for product in dict.fromkeys([*ordered, *got]):
            bought, billed = ordered.get(product, Decimal(0)), got.get(product, Decimal(0))
            if bought != billed:
                gaps.append(Gap(product, bought, billed))
    if not gaps and (not same_currency or quoted != total):
        gaps.append(Gap(None, quoted, total))
    return tuple(gaps)


async def charged(
    ctx: ModuleContext, matching: catalog_api.Matching, request: records.Request
) -> list[tuple[int | None, Decimal]]:
    """Each line of the recorded invoice as its product, by exact name or alias only, and quantity."""
    invoice = await records.invoice_of(ctx.conn, request.id)
    if invoice is None or not invoice.lines:
        return []
    names = [line.description for line in invoice.lines]
    found = await catalog_api.exact_products(ctx.conn, ctx.areas, names, matching)
    # A merged product counts as the one it became.
    live: dict[int, int] = {}
    for product_id in {item for item in found if item is not None}:
        if product := await catalog_api.get_product(ctx.conn, ctx.areas, product_id):
            live[product_id] = product.id
    return [
        (None if item is None else live.get(item), line.quantity)
        for item, line in zip(found, invoice.lines, strict=True)
    ]


async def of_request(
    ctx: ModuleContext, request: records.Request, invoiced: Sequence[tuple[int | None, Decimal]]
) -> tuple[Gap, ...]:
    """The differences of the request's recorded invoice; none when it has no invoice."""
    invoice = await records.invoice_of(ctx.conn, request.id)
    version = await records.shown_version(ctx.conn, request)
    if invoice is None or version is None or version.total_gross is None:
        return ()
    ordered: dict[int, Decimal] = {}
    for line in await records.version_lines(ctx.conn, version.id):
        if money.counted(line):
            ordered[line.product_id] = ordered.get(line.product_id, Decimal(0)) + line.quantity
    other = None if invoice.currency == request.currency else invoice.currency
    gaps = differences(ordered, invoiced, (version.total_gross, invoice.total), same_currency=other is None)
    return tuple(replace(gap, currency=other) for gap in gaps)
