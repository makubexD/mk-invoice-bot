"""Accepting or refusing a REEMPLAZO, a line priced for another product (R-Q59), E-D289."""

from __future__ import annotations

from invoicebot.channels.base import InboundMessage
from invoicebot.kernel.amounts import money
from invoicebot.kernel.igv import igv_pct
from invoicebot.kernel.registry import ModuleContext
from invoicebot.modules.purchases import records
from invoicebot.modules.purchases.audit import By
from invoicebot.modules.purchases.screens import (
    OPEN_STATES,
    SCREENS,
    Seams,
    button,
    product_name,
    screen,
    supplier_name,
    visible_request,
)


async def ask_pending(ctx: ModuleContext, request: records.Request) -> bool:
    """CP-027 for the first REEMPLAZO of the newest version not answered; False when there is none."""
    if (version := await records.shown_version(ctx.conn, request)) is None:
        return False
    lines = await records.version_lines(ctx.conn, version.id)
    pending = ((index, line) for index, line in enumerate(lines) if line.replacement == "pending")
    index, line = next(pending, (0, None))
    if line is None or line.price is None:
        return False
    arg = f"{request.id}_{version.version}_{index}"
    buttons = (
        button("accept", ctx.texts["CP-125"], arg),
        button("refuse", ctx.texts["CP-126"], arg),
    )
    await ctx.reply(
        "CP-027",
        buttons=buttons,
        record=f"{request.number} · {await supplier_name(ctx, request.supplier_id)}",
        asked=await product_name(ctx, line.asked_product_id),
        offered=await product_name(ctx, line.product_id),
        price=money(line.price, request.currency),
    )
    return True


@screen("accept")
async def _accept(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    await _answer(ctx, seams, msg, arg, accepted=True)


@screen("refuse")
async def _refuse(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    await _answer(ctx, seams, msg, arg, accepted=False)


async def _answer(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str, *, accepted: bool) -> None:
    """CP-029 or CP-030, then the next REEMPLAZO; a button that no longer applies shows the card."""
    request_id, _, rest = arg.partition("_")
    number, _, position = rest.partition("_")
    request = await visible_request(ctx, request_id, lock=True)
    version = None
    if request is not None and request.state in OPEN_STATES:
        version = await records.shown_version(ctx.conn, request)
    current = version is not None and str(version.version) == number and position.isdecimal()
    if (
        request is None
        or version is None
        or not current
        or not await records.answer_replacement(
            ctx.conn, By(ctx.person, ctx.now), request, version, int(position), accepted=accepted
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
    await ask_pending(ctx, request)
