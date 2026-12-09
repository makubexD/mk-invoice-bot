"""Por pagar and the screen of a paid request whose invoice is missing (R-Q72)."""

from __future__ import annotations

from invoicebot.channels.base import InboundMessage
from invoicebot.kernel.amounts import money
from invoicebot.kernel.registry import ModuleContext
from invoicebot.modules.catalog import api as catalog_api
from invoicebot.modules.purchases import owing, reminders, rights
from invoicebot.modules.purchases.screens import (
    SCREENS,
    Seams,
    button,
    may_pay,
    number_in,
    paged,
    screen,
    supplier_name,
    visible_request,
)


async def _listing(ctx: ModuleContext) -> list[owing.Owing]:
    visible = await rights.creators(ctx.conn, ctx.person, ctx.areas, ctx.now)
    return await owing.listing(ctx.conn, visible)


@screen("owed")
async def _owed(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """CP-091 with a row a request, or CP-092 when nothing is owed."""
    back = button("home", ctx.texts["CP-112"])
    rows = []
    for entry in await _listing(ctx):
        order = entry.order
        supplier = await supplier_name(ctx, order.supplier_id)
        if entry.folder is None:
            owed = money(entry.owed, order.currency)
            described = ctx.texts["CP-504"].format(supplier=supplier, owed=owed)
            rows.append(button("card", order.number, order.id, described))
        else:
            described = ctx.texts["CP-505"].format(supplier=supplier)
            rows.append(button("missing", order.number, order.id, described))
    if not rows:
        await ctx.reply("CP-092", buttons=(back,))
        return
    await ctx.reply("CP-091", buttons=paged(ctx, rows, number_in(arg), [back], more="owed"))


@screen("missing")
async def _missing(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    """CP-074 with the ways to bring the invoice; without ``gastos``, or once it is in, the card."""
    entry = next((e for e in await _listing(ctx) if e.order.id == number_in(arg) and e.folder), None)
    if entry is None or not may_pay(ctx):
        await SCREENS["card"](ctx, seams, msg, arg)
        return
    order = entry.order
    supplier = await catalog_api.get_supplier(ctx.conn, ctx.areas, order.supplier_id)
    rows = [button("invhave", ctx.texts["CP-146"], order.id)]
    if supplier is not None and supplier.ruc is not None:
        rows.append(button("invsunat", ctx.texts["CP-147"], order.id))
    request = await visible_request(ctx, arg)
    if request is not None and await reminders.offered(ctx, request):
        rows.append(button("remind", ctx.texts["CP-148"], order.id))
    rows.append(button("owed", ctx.texts["CP-122"]))
    paid_on = "" if order.paid_on is None else f"{order.paid_on:%d/%m}"
    await ctx.reply(
        "CP-074",
        record=f"{order.number} · {await supplier_name(ctx, order.supplier_id)}",
        buttons=tuple(rows),
        folder=entry.folder,
        date=paid_on,
    )
