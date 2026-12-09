"""Accepting or refusing a REEMPLAZO, a line priced for another product (R-Q59), E-D289."""

from __future__ import annotations

from invoicebot.channels.base import InboundMessage
from invoicebot.kernel.igv import igv_pct
from invoicebot.kernel.registry import ModuleContext
from invoicebot.modules.purchases import order, records, thread_mail
from invoicebot.modules.purchases.audit import By
from invoicebot.modules.purchases.screens import (
    PRICEABLE_STATES,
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
    if request is not None and request.state in PRICEABLE_STATES:
        version = await records.newest_version(ctx.conn, request)
    current = (
        version is not None
        and version.state == "open"
        and str(version.version) == number
        and position == str(number_in(position))
    )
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


@screen("original")
async def _ask_original(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    """ "Pedir el original": CP-208 in the thread on this tap, once for a line (R-Q59)."""
    request_id, _, rest = arg.partition("_")
    number, _, position = rest.partition("_")
    request = await visible_request(ctx, request_id, lock=True)
    version = None
    if request is not None and request.state in PRICEABLE_STATES:
        version = await records.newest_version(ctx.conn, request)
    thread, line = None, None
    if request is not None and version is not None and str(version.version) == number:
        lines = await records.version_lines(ctx.conn, version.id)
        index = number_in(position)
        if position == str(index) and index < len(lines) and lines[index].replacement == "pending":
            thread, line = await thread_mail.of(ctx, request), lines[index]
    if thread is None or line is None:
        await SCREENS["card"](ctx, seams, msg, request_id)
        return
    asked = await product_name(ctx, line.asked_product_id)
    kind = f"{thread_mail.ORIGINAL}-{number}-{position}"
    if not await thread_mail.already_sent(ctx, thread.request.id, kind):
        draft = await thread_mail.compose(ctx, thread, "CP-208", asked=asked)
        if not await thread_mail.post(ctx, seams, thread, kind, draft):
            return
    await ctx.reply("CP-028", record=thread.heading, asked=asked, supplier=thread.supplier.short_name)
