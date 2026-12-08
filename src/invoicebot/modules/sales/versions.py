""" "Nueva versión" and "Copiar para otro" (R-Q36)."""

from __future__ import annotations

from invoicebot.channels.base import InboundMessage
from invoicebot.kernel.registry import ModuleContext, TaskContext
from invoicebot.modules.catalog import api as catalog_api
from invoicebot.modules.sales import (
    drafts,
    records,
    screens_card,
    screens_lines,
    screens_new,
    screens_send,
)
from invoicebot.modules.sales.audit import By
from invoicebot.modules.sales.screens import Seams, screen


@screen("newver")
async def _new_version(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    """A new draft version. A second press finds the draft and makes nothing (R-Q36, R-E20)."""
    if (seen := await screens_card.visible_quote(ctx, arg)) is None:
        return
    quote = await records.get_quote(ctx.conn, seen.id, lock=True)
    if quote is None or quote.state not in records.REOPENS:
        return
    if await drafts.refused_closed(ctx, quote) or await records.editable(ctx.conn, quote.id):
        return
    before = await records.current_version(ctx.conn, quote)
    await records.new_version(ctx.conn, By(ctx.person, ctx.now), quote)
    await ctx.close_focus()
    lapsed = quote.state == "lapsed"

    async def ask(after: ModuleContext, written: records.Quote) -> None:
        buttons = screens_send.edit_choices(after, seams, written)
        if lapsed:
            days = before.validity_days
            await after.reply("VE-050", buttons=buttons, prev=before.version, days=days)
        else:
            await after.reply("VE-049", buttons=buttons, prev=before.version)

    drafts.write_then(ctx, seams, msg, quote, ask)


@screen("copy")
async def _copy(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, arg: str) -> None:
    if (quote := await screens_card.visible_quote(ctx, arg)) is not None:
        await screens_new.ask_customer(ctx, quote.id)


@screen("paste")
async def _paste(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    """ "Es este" while copying: the same checks, then the new quotation with the old content."""
    wanted = None if ctx.focus is None else ctx.focus.state.get("from")
    if not await screens_new.confirmed(ctx, seams, msg, arg):
        return
    if (source := await screens_card.visible_quote(ctx, str(wanted))) is None:
        await ctx.close_focus()  # nothing to copy any more, so no step is left waiting
        return

    async def create(task: TaskContext) -> None:
        quote = await screens_new.new_quote(task, seams, msg, int(arg), source)
        if quote is None:
            return
        async with task.transaction() as conn:
            await _copied(await task.message_context(conn, msg), seams, source, quote)

    ctx.after_commit(create)


async def _copied(ctx: ModuleContext, seams: Seams, source: records.Quote, quote: records.Quote) -> None:
    """VE-094, then the terms when every line is priced, else what is still missing."""
    customer = await catalog_api.get_customer(ctx.conn, ctx.areas, quote.customer_id)
    name = "" if customer is None else customer.short_name
    await ctx.reply("VE-094", number=quote.number, customer=name, source=source.number)
    kept = await drafts.lines_of(ctx, quote)
    if kept and all(line.product_id and line.price is not None for line in kept):
        await screens_send.ask_terms(ctx, quote)
        return
    await ctx.set_focus(screens_new.LINES, {"quote": quote.id})
    await screens_lines.ask_next(ctx, seams, quote)
