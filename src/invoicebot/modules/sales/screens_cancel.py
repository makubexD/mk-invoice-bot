""" "Anular": ask first, ask about money already received, and never write to the customer (R-Q47)."""

from __future__ import annotations

from decimal import Decimal
from typing import Final

from invoicebot.channels.base import InboundMessage
from invoicebot.kernel.registry import ModuleContext
from invoicebot.modules.sales import drafts, payments, records
from invoicebot.modules.sales.audit import By
from invoicebot.modules.sales.screens import SCREENS, Seams, button, screen, step
from invoicebot.modules.sales.screens_card import customer_name, visible_quote

NOTE: Final = "cancel_note"
_NOTE_MAX: Final = 500
#: What a money button keeps as the note, by the word it carries.
_MONEY: Final = {"back": "VE-169", "favor": "VE-163"}
_OTHER: Final = "other"


async def _cancellable(
    ctx: ModuleContext, seams: Seams, msg: InboundMessage, quote_arg: str, *, lock: bool = False
) -> records.Quote | None:
    """The quotation, while it can be cancelled; a cancelled one shows its card."""
    quote = await visible_quote(ctx, quote_arg)
    if quote is not None and lock:
        quote = await records.get_quote(ctx.conn, quote.id, lock=True)
    if quote is None or quote.state == "cancelled":
        await ctx.close_focus()
        await SCREENS["open"](ctx, seams, msg, quote_arg)
        return None
    return quote


async def _paid(ctx: ModuleContext, quote: records.Quote) -> Decimal:
    """All the customer paid on it, what is kept in favour included."""
    return await payments.received(ctx.conn, quote.id) + await records.favor(ctx.conn, quote.id)


@screen("cancel")
async def _ask(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    """VE-080 for a draft, VE-081 for a sent one, VE-082 when money was received."""
    if (quote := await _cancellable(ctx, seams, msg, arg)) is None:
        return
    await ctx.close_focus()
    if paid := await _paid(ctx, quote):
        await _ask_money(ctx, quote, paid)
        return
    draft = quote.state == "draft"
    await ctx.reply(
        "VE-080" if draft else "VE-081",
        record=quote.number,
        buttons=(
            button("cdo", ctx.texts["VE-155" if draft else "VE-168"], quote.id),
            button("open", ctx.texts["VE-139"], quote.id),
        ),
        number=quote.number,
        customer=await customer_name(ctx, quote),
    )


async def _ask_money(ctx: ModuleContext, quote: records.Quote, paid: Decimal) -> None:
    choices = [(word, ctx.texts[text_id]) for word, text_id in _MONEY.items()]
    choices.append((_OTHER, ctx.texts["VE-170"]))
    await ctx.reply(
        "VE-082",
        record=quote.number,
        buttons=tuple(button("cmoney", title, f"{quote.id}_{word}") for word, title in choices),
        customer=await customer_name(ctx, quote),
        paid=drafts.money(quote.currency, paid),
    )


@screen("cdo")
async def _cancel(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    """The confirmation of VE-080 or VE-081; money that arrived meanwhile is asked about."""
    if (quote := await _cancellable(ctx, seams, msg, arg, lock=True)) is None:
        return
    await ctx.close_focus()
    if paid := await _paid(ctx, quote):
        await _ask_money(ctx, quote, paid)
        return
    await records.cancel(ctx.conn, By(ctx.person, ctx.now), quote, None)
    await ctx.reply("VE-084", record=quote.number)


@screen("cmoney")
async def _money(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    quote_arg, _, word = arg.partition("_")
    if word == _OTHER:
        if (quote := await _cancellable(ctx, seams, msg, quote_arg)) is not None:
            await _ask_note(ctx, quote)
        return
    if word in _MONEY:
        await _keep(ctx, seams, msg, quote_arg, ctx.texts[_MONEY[word]])


async def _ask_note(ctx: ModuleContext, quote: records.Quote) -> None:
    await ctx.set_focus(NOTE, {"quote": quote.id})
    await ctx.reply("VE-069", record=quote.number)


@step(NOTE)
async def _typed_note(ctx: ModuleContext, seams: Seams, msg: InboundMessage, text: str) -> None:
    if ctx.focus is None or "quote" not in ctx.focus.state:
        await SCREENS["home"](ctx, seams, msg, "")
        return
    quote_arg = str(ctx.focus.state["quote"])
    if note := text.strip()[:_NOTE_MAX]:
        await _keep(ctx, seams, msg, quote_arg, note)
    elif (quote := await _cancellable(ctx, seams, msg, quote_arg)) is not None:
        await _ask_note(ctx, quote)


async def _keep(ctx: ModuleContext, seams: Seams, msg: InboundMessage, quote_arg: str, note: str) -> None:
    """Cancel with the note about the money; the book gets no row."""
    if (quote := await _cancellable(ctx, seams, msg, quote_arg, lock=True)) is None:
        return
    paid = await _paid(ctx, quote)
    await records.cancel(ctx.conn, By(ctx.person, ctx.now), quote, note)
    await ctx.close_focus()
    await ctx.reply("VE-083", record=quote.number, paid=drafts.money(quote.currency, paid), note=note)
