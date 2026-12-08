"""Accepting or refusing a REEMPLAZO, a line priced for another product (R-Q59), E-D289."""

from __future__ import annotations

from invoicebot.channels.base import InboundMessage
from invoicebot.kernel.igv import igv_pct
from invoicebot.kernel.registry import ModuleContext
from invoicebot.modules.purchases import order, records
from invoicebot.modules.purchases.audit import By
from invoicebot.modules.purchases.screens import (
    OPEN_STATES,
    SCREENS,
    Seams,
    number_in,
    product_name,
    screen,
    supplier_name,
    visible_request,
)


@screen("accept")
async def _accept(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    await _answer(ctx, seams, msg, arg, accepted=True)


@screen("refuse")
async def _refuse(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    await _answer(ctx, seams, msg, arg, accepted=False)


async def _answer(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str, *, accepted: bool) -> None:
    """CP-029 or CP-030, then the next question; a button that no longer applies shows the card."""
    request_id, _, rest = arg.partition("_")
    number, _, position = rest.partition("_")
    request = await visible_request(ctx, request_id, lock=True)
    version = None
    if request is not None and request.state in OPEN_STATES:
        version = await records.shown_version(ctx.conn, request)
    current = version is not None and str(version.version) == number and position == str(number_in(position))
    if (
        request is None
        or version is None
        or not current
        or not await records.answer_replacement(
            ctx.conn, By(ctx.person, ctx.now), request, version, number_in(position), accepted=accepted
        )
    ):
        await SCREENS["card"](ctx, seams, msg, request_id)
        return
    await records.recount(ctx.conn, version, igv_pct(ctx.settings))
    line = (await records.version_lines(ctx.conn, version.id))[int(position)]
    supplier = await supplier_name(ctx, request.supplier_id)
    record = f"{request.number} · {supplier}"
    if accepted:
        await ctx.reply("CP-029", record=record, offered=await product_name(ctx, line.product_id))
    else:
        asked = await product_name(ctx, line.asked_product_id)
        await ctx.reply("CP-030", record=record, asked=asked, supplier=supplier)
    await order.after_prices(ctx, request)
