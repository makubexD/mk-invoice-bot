"""Saving a supplier's prices: the new version and the catalog's history (R-Q58)."""

from __future__ import annotations

from dataclasses import replace
from decimal import Decimal

from invoicebot.kernel.igv import igv_pct
from invoicebot.kernel.registry import ModuleContext
from invoicebot.modules.catalog import api as catalog_api
from invoicebot.modules.purchases import money, records
from invoicebot.modules.purchases.audit import By
from invoicebot.modules.purchases.screens import today

#: What the ``numeric(12, 2)`` totals of a version hold.
_TOTAL_MAX = Decimal("9999999999.99")


def fits(offer: records.Offer, igv_pct: Decimal) -> bool:
    """Whether the offer's totals can be stored, every REEMPLAZO accepted."""
    lines = [replace(line, replacement="none") for line in offer.lines]
    totals = money.totals(lines, offer.includes_igv, igv_pct)
    return max(totals.net, totals.gross) <= _TOTAL_MAX


async def save_offer(
    ctx: ModuleContext, request: records.Request, offer: records.Offer
) -> tuple[records.Version, int]:
    """Add the next version and each price to the history; return it and how many prices.

    The caller holds the request's lock; the message's transaction keeps both or neither.
    """
    by = By(ctx.person, ctx.now)
    version = await records.add_version(ctx.conn, by, request, offer, igv_pct(ctx.settings))
    priced = [(line.product_id, line.price) for line in offer.lines if line.price is not None]
    for product_id, price in priced:
        added = catalog_api.PriceRequest(
            product_id,
            request.supplier_id,
            price,
            request.currency,
            today(ctx),
            "typed" if offer.reference is None else "quotation",
            offer.reference,
            offer.includes_igv,
        )
        await catalog_api.add_price(ctx.conn, ctx.areas, added, actor=by.actor, now=by.at)
    return version, len(priced)
