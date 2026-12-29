"""Marking a tax payment from the book's soles outflows (R-TX5)."""

from __future__ import annotations

import re
from datetime import date

from invoicebot.channels.base import Button, InboundMessage
from invoicebot.kernel import shown
from invoicebot.kernel.registry import ModuleContext
from invoicebot.modules.expenses import api as expenses_api
from invoicebot.modules.tax import records, texts_es
from invoicebot.modules.tax.screens import (
    Seams,
    allowed_month,
    amount_text,
    button,
    month_key,
    screen,
    show_month,
)

#: Moves offered at a time: with "Más" or "No está" and "Volver" they fill the list's 10 rows.
_PAGE = 8
_PAY_ARG = re.compile(r"([0-9]{6})(?:_([0-9]{1,4}))?")
_ROW_ARG = re.compile(r"([0-9]{6})_([0-9]{1,18})")
#: Sheet text is untrusted: a row's concept and account are shown plain and cut (R-I5).
_CONCEPT_MAX = 80
_ACCOUNT_MAX = 40


async def _offered(ctx: ModuleContext, year: int, month: int) -> list[expenses_api.BookMove]:
    """The month's soles outflows from its first day on that no payment or credit has marked yet."""
    linked = await records.linked_rows(ctx.conn)
    moves = await expenses_api.book_moves(ctx.conn, out=True, since=date(year, month, 1))
    return [move for move in moves if move.id not in linked]


def _row_line(ctx: ModuleContext, n: int, move: expenses_api.BookMove) -> str:
    return ctx.texts[texts_es.ROW_LINE].format(
        n=n,
        date=f"{move.day:%d/%m}",
        account=shown.line(move.account, _ACCOUNT_MAX),
        amount=amount_text(move.amount),
        concept=shown.line(move.concept, _CONCEPT_MAX),
    )


def _page_buttons(
    ctx: ModuleContext,
    key: str,
    page: list[expenses_api.BookMove],
    offset: int,
    total: int,
) -> tuple[Button, ...]:
    """The numbered rows, then "Más" of another page or "No está" on the last, and "Volver"."""
    buttons = [button("payrow", str(n), f"{key}_{move.id}") for n, move in enumerate(page, start=1)]
    if offset + _PAGE < total:
        buttons.append(button("pay", ctx.texts[texts_es.MORE], f"{key}_{offset + _PAGE}"))
    else:
        buttons.append(button("month", ctx.texts[texts_es.NOT_THERE], key))
    buttons.append(button("back", ctx.texts[texts_es.BACK], key))
    return tuple(buttons)


@screen("pay")
async def _pay(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """The moves that may be the month's payment, eight to a page (R-TX5)."""
    await ctx.close_focus()
    found = _PAY_ARG.fullmatch(arg)
    if found is None:
        await ctx.reply("IM-030")
        return
    month = allowed_month(ctx, seams, found[1])
    if month is None:
        await ctx.reply("IM-030")
        return
    key = month_key(*month)
    moves = await _offered(ctx, *month)
    if not moves:
        await ctx.reply("IM-025", buttons=(button("month", ctx.texts[texts_es.BACK], key),))
        return
    offset = int(found[2]) if found[2] else 0
    if offset >= len(moves):
        offset = 0
    page = moves[offset : offset + _PAGE]
    lines = "\n".join(_row_line(ctx, n, move) for n, move in enumerate(page, start=1))
    buttons = _page_buttons(ctx, key, page, offset, len(moves))
    await ctx.reply("IM-011", lines=lines, buttons=buttons)


@screen("payrow")
async def _payrow(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """Mark one offered row as a payment of the month, then show its card (R-TX5)."""
    await ctx.close_focus()
    found = _ROW_ARG.fullmatch(arg)
    if found is None:
        await ctx.reply("IM-030")
        return
    month = allowed_month(ctx, seams, found[1])
    if month is None:
        await ctx.reply("IM-030")
        return
    row_id = int(found[2])
    if row_id in await records.linked_rows(ctx.conn):
        await ctx.reply("IM-026")
        return
    if row_id not in {move.id for move in await _offered(ctx, *month)}:
        await ctx.reply("IM-030")
        return
    if not await records.link_month(ctx.conn, row_id, *month):
        await ctx.reply("IM-026")
        return
    await ctx.audit("tax_payment", month_key(*month), {"row": row_id})
    await show_month(ctx, seams, *month)
