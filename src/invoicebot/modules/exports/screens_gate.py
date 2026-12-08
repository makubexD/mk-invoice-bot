"""The gate's two buttons: "Confirmar" and "Aún no" (R-E4, R-E6)."""

from __future__ import annotations

from zoneinfo import ZoneInfo

from invoicebot.channels.base import InboundMessage
from invoicebot.kernel import store
from invoicebot.kernel.registry import ModuleContext
from invoicebot.modules.exports import gate, records, rights
from invoicebot.modules.exports.audit import By
from invoicebot.modules.exports.screens import screen
from invoicebot.modules.sales import api as sales_api


async def _asked_sale(ctx: ModuleContext, arg: str) -> sales_api.Sale | None:
    """The quotation a gate button names, for someone who may confirm it; else None."""
    if not arg.isdecimal() or not rights.allowed(ctx.areas, "confirm"):
        return None
    return await sales_api.sale(ctx.conn, int(arg))


@screen("ok")
async def _confirm(ctx: ModuleContext, _msg: InboundMessage, arg: str) -> None:
    sale = await _asked_sale(ctx, arg)
    if sale is None:
        await ctx.reply("EM-001")
        return
    operation = await gate.confirm(ctx.conn, By(ctx.person, ctx.now), sale.id)
    if operation is None:
        await _refused(ctx, sale.id)
        return
    names = {p.profile_id: p.display_name for p in await store.list_people(ctx.conn)}
    held = await sales_api.sale(ctx.conn, sale.id)
    await ctx.reply(
        "EM-008",
        record=operation.number,
        person=names.get(ctx.person, ctx.person),
        version=None if held is None else held.agreed_version,
    )


async def _refused(ctx: ModuleContext, quote_id: int) -> None:
    """Say why: already confirmed, naming no one, or cancelled; else the home."""
    if (operation := await records.live_operation(ctx.conn, quote_id)) is not None:
        day = operation.confirmed_at.astimezone(ZoneInfo(ctx.timezone))
        await ctx.reply("EM-004", record=operation.number, date=f"{day:%d/%m/%Y}")
        return
    sale = await sales_api.sale(ctx.conn, quote_id)  # read again: a cancellation may have just landed
    if sale is not None and sale.state == "cancelled":
        await ctx.reply("EM-033", record=sale.number)
        return
    await ctx.reply("EM-001")


@screen("later")
async def _later(ctx: ModuleContext, _msg: InboundMessage, arg: str) -> None:
    """EM-005: nothing changes, and the quotation stays listed as unconfirmed."""
    sale = await _asked_sale(ctx, arg)
    if sale is None:
        await ctx.reply("EM-001")
        return
    await ctx.reply("EM-005", record=sale.number)
