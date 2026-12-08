"""Por cobrar: what customers still owe, and one quotation of it (R-Q45)."""

from __future__ import annotations

from invoicebot.channels.base import BUTTONS_LABEL_MAX_CHARS, Button, InboundMessage
from invoicebot.kernel.registry import ModuleContext
from invoicebot.modules.sales import drafts, payments, records, rights
from invoicebot.modules.sales.screens import SCREENS, Seams, button, screen
from invoicebot.modules.sales.screens_card import (
    LAST_PAGE,
    PAGE,
    customer_name,
    payable,
    visible_quote,
)


@screen("owed")
async def _owed(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """VE-071 oldest first, by the rights of R-Q49; VE-072 when nothing is owed."""
    offset = int(arg) if arg.isdecimal() else 0
    visible = await rights.creators(ctx.conn, ctx.person, ctx.areas, ctx.now)
    found = await records.list_owed(ctx.conn, visible, offset, LAST_PAGE + 1)
    shown = found if len(found) <= LAST_PAGE else found[:PAGE]
    rows = [await _row(ctx, quote) for quote in shown]
    if len(shown) < len(found):
        rows.append(button("owed", ctx.texts["VE-177"], offset + PAGE))
    rows.append(button("home", ctx.texts["VE-139"]))
    await ctx.close_focus()
    await ctx.reply("VE-071" if shown else "VE-072", buttons=tuple(rows))


async def _row(ctx: ModuleContext, quote: records.Quote) -> Button:
    still = drafts.money(quote.currency, await payments.owed(ctx.conn, quote))
    description = ctx.texts["VE-522"].format(customer=await customer_name(ctx, quote), owed=still)
    return button("owing", quote.number[:BUTTONS_LABEL_MAX_CHARS], quote.id, description)


@screen("owing")
async def _owing(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    """VE-073 with "Registrar pago"; one that owes nothing any more shows its card."""
    quote = await visible_quote(ctx, arg)
    if quote is None:
        return
    paid = await payments.received(ctx.conn, quote.id)
    still = await payments.owed(ctx.conn, quote)
    if quote.state == "cancelled" or quote.pay_state not in ("pending", "partial") or still <= 0:
        await SCREENS["open"](ctx, seams, msg, arg)
        return
    rows = [button("pay", ctx.texts["VE-154"], quote.id)] if await payable(ctx, quote) else []
    rows.append(button("owed", ctx.texts["VE-139"]))
    await ctx.close_focus()
    await ctx.reply(
        "VE-073",
        record=quote.number,
        buttons=tuple(rows),
        customer=await customer_name(ctx, quote),
        total=drafts.money(quote.currency, paid + still),
        paid=drafts.money(quote.currency, paid),
        owed=drafts.money(quote.currency, still),
    )
