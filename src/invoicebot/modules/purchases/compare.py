"""Comparing the offers of suppliers asked for the same goods (R-Q61), E-D291."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from invoicebot.kernel.amounts import money as shown_money
from invoicebot.kernel.registry import ModuleContext
from invoicebot.modules.purchases import money, records, rights, thread_mail
from invoicebot.modules.purchases.screens import ROWS, button, supplier_name


@dataclass(frozen=True, slots=True)
class _Offer:
    request: records.Request
    version: records.Version
    net: Decimal
    missing: int


async def rivals(
    ctx: ModuleContext, request: records.Request, *, lock: bool = False
) -> list[records.Request]:
    """The open requests of the same number asking for the same products, ``request`` among them."""
    wanted = await _asked_products(ctx, request)
    found = await records.open_of(ctx.conn, request.number, lock=lock)
    visible = await rights.creators(ctx.conn, ctx.person, ctx.areas, ctx.now)
    return [
        other
        for other in found
        if rights.allowed(visible, other.created_by) and await _asked_products(ctx, other) == wanted
    ]


async def show(ctx: ModuleContext, asked: list[records.Request]) -> bool:
    """CP-038 once two have prices: a row a supplier, cheapest first; before that, nothing and False.

    A row confirms that offer. An incomplete one is never "la menor", and offers in different
    currencies have none.
    """
    offers = [offer for request in asked if (offer := await _offer(ctx, request)) is not None]
    if len(offers) < 2:
        return False
    offers.sort(key=lambda offer: offer.net)
    lowest = None
    # shortcut: no "la menor" across currencies, since no rate is wired in here (R-Q15).
    if len({offer.request.currency for offer in offers}) == 1:
        lowest = next((offer.net for offer in offers if not offer.missing), None)
    rows = []
    with_mail: _Offer | None = None
    for offer in offers:
        if await thread_mail.of(ctx, offer.request) is not None:
            with_mail = offer
            break
    for offer in offers[: ROWS - 1 - (1 if with_mail is not None else 0)]:
        name = await supplier_name(ctx, offer.request.supplier_id)
        described = ctx.texts["CP-512"].format(
            total=shown_money(offer.net, offer.request.currency), mark=_mark(ctx, offer, lowest)
        )
        arg = f"{offer.request.id}_{offer.version.version}"
        rows.append(button("choose", name, arg, described.removesuffix(" · ")))
    if with_mail is not None:
        rows.append(button("changewho", ctx.texts["CP-132"], with_mail.request.id))
    rows.append(button("card", ctx.texts["CP-112"], asked[0].id))
    await ctx.reply(
        "CP-038",
        buttons=tuple(rows),
        record=asked[0].number,
        answered=len(offers),
        asked=len(asked),
    )
    return True


async def _offer(ctx: ModuleContext, request: records.Request) -> _Offer | None:
    version = await records.shown_version(ctx.conn, request)
    if version is None or version.total_net is None:
        return None
    lines = await records.version_lines(ctx.conn, version.id)
    missing = sum(1 for line in lines if not money.counted(line))
    return _Offer(request, version, version.total_net, missing)


def _mark(ctx: ModuleContext, offer: _Offer, lowest: Decimal | None) -> str:
    if offer.missing == 1:
        return ctx.texts["CP-510"]
    if offer.missing:
        return ctx.texts["CP-511"].format(n=offer.missing)
    return ctx.texts["CP-509"] if offer.net == lowest else ""


async def _asked_products(ctx: ModuleContext, request: records.Request) -> frozenset[int]:
    version = await records.get_version(ctx.conn, request.id, 0)
    lines = [] if version is None else await records.version_lines(ctx.conn, version.id)
    return frozenset(line.asked_product_id for line in lines)
