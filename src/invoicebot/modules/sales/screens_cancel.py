""" "Anular": ask first, ask about money already received, and never write to the customer (R-Q47)."""

from __future__ import annotations

from decimal import Decimal
from typing import Final

from invoicebot.channels.base import BUTTONS_LABEL_MAX_CHARS, Button, InboundMessage
from invoicebot.kernel.registry import ModuleContext
from invoicebot.kernel.screens import page_turns
from invoicebot.modules.catalog import api as catalog_api
from invoicebot.modules.purchases import api as purchases_api
from invoicebot.modules.sales import drafts, mail_records, payments, records
from invoicebot.modules.sales.audit import By
from invoicebot.modules.sales.screens import SCREENS, Seams, button, screen, step
from invoicebot.modules.sales.screens_card import customer_name, visible_quote

NOTE: Final = "cancel_note"
_NOTE_MAX: Final = 500
#: By the word a money button carries: its title and the note it keeps.
_MONEY: Final = {"back": ("VE-169", "VE-514"), "favor": ("VE-163", "VE-515")}
_OTHER: Final = "other"
#: A list shows this many purchases beside "Dejarlas"; "Más" and "Volver" take rows from it (R-Q19, R-K45).
_PURCHASE_ROWS: Final = 9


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
    if await mail_records.pending(ctx.conn, quote):
        await ctx.reply("VE-015", number=quote.number)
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
    choices = [(word, ctx.texts[title]) for word, (title, _) in _MONEY.items()]
    choices.append((_OTHER, ctx.texts["VE-170"]))
    await ctx.reply(
        "VE-082",
        record=quote.number,
        buttons=(
            *(button("cmoney", title, f"{quote.id}_{word}") for word, title in choices),
            button("open", ctx.texts["VE-139"], quote.id),
        ),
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
    await _offer_purchases(ctx, quote, 0, announce=True)


@screen("cmoney")
async def _money(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    quote_arg, _, word = arg.partition("_")
    if word == _OTHER:
        if (quote := await _cancellable(ctx, seams, msg, quote_arg)) is not None:
            await _ask_note(ctx, quote)
        return
    if word in _MONEY:
        await _keep(ctx, seams, msg, quote_arg, ctx.texts[_MONEY[word][1]])


async def _ask_note(ctx: ModuleContext, quote: records.Quote) -> None:
    await ctx.set_focus(NOTE, {"quote": quote.id})
    await ctx.reply(
        "VE-069",
        record=quote.number,
        buttons=(button("open", ctx.texts["VE-139"], quote.id),),
    )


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
    await _offer_purchases(ctx, quote, 0, announce=True)


async def _offer_purchases(
    ctx: ModuleContext, quote: records.Quote, offset: int, *, announce: bool = False
) -> None:
    """VE-085: the sale's open purchases, none cancelled by itself (R-Q47, E-D156).

    VE-097 instead for a person who may cancel none of them; ``announce``, on the cancellation
    itself, sends VE-099 before it for the others.
    """
    if not ctx.module_on("purchases"):
        return
    count, mine = await purchases_api.cancellable(ctx, quote.number)
    if not count:
        return
    if not mine:
        await ctx.reply("VE-097", record=quote.number, number=quote.number, n=count)
        return
    if announce and (others := count - len(mine)):
        await ctx.reply("VE-099", record=quote.number, number=quote.number, n=others)
    # shortcut: the offset counts rows of a list read again, so after a cancellation "Más" can skip
    # one; it takes more than eight open purchases of one sale.
    shown = mine[offset:]
    # "Volver" leaves one row fewer for the purchases while it shows; "Más" takes one more.
    room = _PURCHASE_ROWS - (1 if offset else 0)
    has_more = len(shown) > room
    if has_more:
        room -= 1
    rows = [await _purchase_row(ctx, request) for request in shown[:room]]
    turns = page_turns(
        offset,
        has_more,
        button("cbuys", ctx.texts["VE-177"], f"{quote.id}_{offset + room}"),
        button("cbuys", ctx.texts["VE-139"], f"{quote.id}_0"),
    )
    buttons = (*rows, *turns, button("open", ctx.texts["VE-172"], quote.id))
    await ctx.reply("VE-085", record=quote.number, buttons=buttons, number=quote.number, n=len(mine))


async def _purchase_row(ctx: ModuleContext, request: purchases_api.SaleRequest) -> Button:
    """ "Anular {supplier}", cut to a button; the full name below it makes the choices a list."""
    supplier = await catalog_api.get_supplier(ctx.conn, ctx.areas, request.supplier_id)
    name = "" if supplier is None else supplier.short_name
    title = ctx.texts["VE-171"].format(supplier=name)[:BUTTONS_LABEL_MAX_CHARS]
    return purchases_api.cancel_button(request.id, title, name or None)


@screen("cbuys")
async def _more_purchases(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, arg: str) -> None:
    quote_arg, _, offset = arg.partition("_")
    quote = await visible_quote(ctx, quote_arg)
    if quote is not None and quote.state == "cancelled" and offset.isdecimal():
        await _offer_purchases(ctx, quote, int(offset))
