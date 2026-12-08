"""The supplier's invoice against the final version: where they differ (R-Q68)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal

from invoicebot.kernel.files import InvoiceLine
from invoicebot.kernel.registry import ModuleContext
from invoicebot.modules.catalog import api as catalog_api
from invoicebot.modules.purchases import money, records


@dataclass(frozen=True, slots=True)
class Gap:
    """One difference: quantities of ``product_id``, or, with none, the totals with IGV."""

    product_id: int | None
    bought: Decimal
    invoiced: Decimal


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


async def products_of(
    ctx: ModuleContext, matching: catalog_api.Matching, lines: Sequence[InvoiceLine]
) -> list[tuple[int | None, Decimal]]:
    """Each invoiced line's product, by exact name or alias only, with its quantity."""
    names = [line.description for line in lines]
    found = await catalog_api.match_names(ctx.conn, ctx.areas, names, matching)
    return [
        (None if match.product is None else match.product.id, line.quantity)
        for match, line in zip(found, lines, strict=True)
    ]


async def of_request(
    ctx: ModuleContext, matching: catalog_api.Matching, request: records.Request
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
    return differences(
        ordered,
        await products_of(ctx, matching, invoice.lines),
        (version.total_gross, invoice.total),
        same_currency=invoice.currency == request.currency,
    )
