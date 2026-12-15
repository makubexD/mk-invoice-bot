"""A container's costs, and putting a gasto in it or taking one off (RS-004, RS-005, R-W7, R-W8)."""

from __future__ import annotations

from collections.abc import Sequence
from decimal import Decimal

from invoicebot.channels.base import Button, InboundMessage
from invoicebot.kernel.amounts import money
from invoicebot.kernel.registry import ModuleContext
from invoicebot.kernel.store import By
from invoicebot.modules.expenses import api as expenses_api
from invoicebot.modules.purchases import api as purchases_api
from invoicebot.modules.results import amounts, gather, screens, texts_es
from invoicebot.modules.sales import api as sales_api

Gasto = expenses_api.containers.Gasto
#: Gastos offered at a time; "Más" and "Volver" take the other two rows of a list.
_PAGE = 6
#: A number in a button is an id or an offset; more digits than this overflows the database's bigint.
_DIGITS_MAX = 18


#: What the lists of RS-004 may use of the 1024 characters a message with buttons holds (R-3.2), after the
#: heading and the two titles; more lines would be cut mid-line by the channel, unseen and uncounted.
_LISTS_ROOM = 900
_GOODS_ROOM = 400


def _fitted(lines: Sequence[str], room: int) -> str:
    """The lines that fit ``room`` characters, then "… +N" for the N left out."""
    if sum(len(line) + 1 for line in lines) <= room:
        return "\n".join(lines)
    kept: list[str] = []
    used = len("… +99") + 1
    for line in lines:
        if kept and used + len(line) + 1 > room:
            break
        kept.append(line)
        used += len(line) + 1
    return "\n".join([*kept, f"… +{len(lines) - len(kept)}"])


def _rows_fitting(lines: Sequence[str], room: int) -> int:
    """How many of the first ``lines`` fit ``room`` characters, at least one: each has a button to press."""
    used = 0
    for count, line in enumerate(lines):
        used += len(line) + 1
        if count and used > room:
            return count
    return len(lines)


def _fits_id(text: str) -> bool:
    return text.isdecimal() and len(text) <= _DIGITS_MAX


async def _opened(ctx: ModuleContext, arg: str) -> tuple[sales_api.figures.Sold, int] | None:
    """The container and the number after it in ``<quote>[_<n>]``; else the home is shown."""
    first, _, second = arg.partition("_")
    found = []
    if _fits_id(first) and (_fits_id(second) or not second):
        found = await sales_api.figures.sold(ctx.conn, [int(first)])
    if not found:
        await screens.home(ctx)
        return None
    await ctx.close_focus()
    return found[0], int(second or 0)


def _record(ctx: ModuleContext, sold: sales_api.figures.Sold) -> str:
    return f"{ctx.texts[texts_es.TITLE]} · {sold.number}"


def _back(ctx: ModuleContext, sold: sales_api.figures.Sold) -> Button:
    return screens.button("costs", ctx.texts["RS-105"], sold.quote_id)


def _paid(gasto: Gasto, found: amounts.Outcome) -> str:
    """What the gasto paid, with its soles when it is foreign and the container has a rate."""
    rate = found.rate if isinstance(found, amounts.Result) else None
    shown = []
    for currency, amount in gasto.paid.items():
        text = money(amount, currency)
        if currency != amounts.SOLES and rate is not None:
            text = f"{text} = {money(amounts.in_soles(amount, currency, rate), amounts.SOLES)}"
        shown.append(text)
    return " + ".join(shown) or money(Decimal(0), amounts.SOLES)


def _line(ctx: ModuleContext, gasto: Gasto, found: amounts.Outcome) -> str:
    line = f"{gasto.number} · {gasto.payee} · {gasto.category} · {_paid(gasto, found)}"
    return f"{line} · {ctx.texts[texts_es.GASTO_NO_INVOICE]}" if gasto.invoice_missing else line


def _goods(ctx: ModuleContext, bought: purchases_api.figures.Bought) -> str:
    if bought.net is None or bought.gross is None:
        return ctx.texts[texts_es.NOT_ORDERED].format(supplier=bought.supplier)
    values = {
        "supplier": bought.supplier,
        "net": money(bought.net, bought.currency),
        "igv": money(bought.gross - bought.net, bought.currency),
    }
    if bought.invoice is None:
        return ctx.texts[texts_es.ORDERED].format(**values)
    return ctx.texts[texts_es.INVOICED].format(doc=bought.invoice, **values)


async def _costs(ctx: ModuleContext, sold: sales_api.figures.Sold) -> None:
    [container] = await gather.containers(ctx.conn, [sold])
    found = amounts.container_result(container)
    nothing = ctx.texts[texts_es.NOTHING]
    goods = _fitted([_goods(ctx, one) for one in container.goods], _GOODS_ROOM) or nothing
    lines = [_line(ctx, one, found) for one in container.gastos]
    gastos = _fitted(lines, _LISTS_ROOM - len(goods)) or nothing
    buttons = (
        screens.button("add", ctx.texts["RS-103"], sold.quote_id),
        screens.button("drop", ctx.texts["RS-104"], sold.quote_id),
        screens.button("card", ctx.texts["RS-105"], sold.quote_id),
    )
    await ctx.reply("RS-004", record=_record(ctx, sold), buttons=buttons, goods=goods, gastos=gastos)


async def _pick(
    ctx: ModuleContext,
    sold: sales_api.figures.Sold,
    offered: Sequence[Gasto],
    offset: int,
    kind: tuple[str, str, str],
) -> None:
    """One page of gastos to press; ``kind`` is the press, the page screen and the text."""
    press, page, text_id = kind
    [container] = await gather.containers(ctx.conn, [sold])
    found = amounts.container_result(container)
    numbered = [f"{n}. {_line(ctx, one, found)}" for n, one in enumerate(offered[:_PAGE], start=1)]
    shown = _rows_fitting(numbered, _LISTS_ROOM)
    buttons = [
        screens.button(press, str(n), f"{sold.quote_id}_{one.expense_id}")
        for n, one in enumerate(offered[:shown], start=1)
    ]
    if len(offered) > shown:
        buttons.append(screens.button(page, ctx.texts["RS-106"], f"{sold.quote_id}_{offset + shown}"))
    buttons.append(_back(ctx, sold))
    await ctx.reply(
        text_id, record=_record(ctx, sold), buttons=tuple(buttons), lines="\n".join(numbered[:shown])
    )


@screens.screen("costs")
async def _show_costs(ctx: ModuleContext, _seams: None, _msg: InboundMessage, arg: str) -> None:
    if opened := await _opened(ctx, arg):
        await _costs(ctx, opened[0])


@screens.screen("add")
async def _add(ctx: ModuleContext, _seams: None, _msg: InboundMessage, arg: str) -> None:
    if not (opened := await _opened(ctx, arg)):
        return
    sold, offset = opened
    goods = await purchases_api.figures.supplier_expenses(ctx.conn)
    dropped = await sales_api.figures.cancelled(ctx.conn)
    offered = await expenses_api.containers.unlinked(
        ctx.conn, offset=offset, limit=_PAGE + 1, skip=goods, dropped=dropped
    )
    if not offered and offset:  # a "Más" sent before the list shrank: show the first page
        offset = 0
        offered = await expenses_api.containers.unlinked(
            ctx.conn, offset=0, limit=_PAGE + 1, skip=goods, dropped=dropped
        )
    if not offered:
        await ctx.reply("RS-014", record=_record(ctx, sold), buttons=(_back(ctx, sold),))
        return
    await _pick(ctx, sold, offered, offset, ("link", "add", "RS-005"))


@screens.screen("drop")
async def _drop(ctx: ModuleContext, _seams: None, _msg: InboundMessage, arg: str) -> None:
    if not (opened := await _opened(ctx, arg)):
        return
    sold, offset = opened
    [container] = await gather.containers(ctx.conn, [sold])
    offered = container.gastos[offset:]
    if not offered and offset:  # a "Más" sent before the list shrank: show the first page
        offset, offered = 0, container.gastos
    if not offered:
        await ctx.reply("RS-015", record=_record(ctx, sold), buttons=(_back(ctx, sold),))
        return
    await _pick(ctx, sold, offered, offset, ("unlink", "drop", "RS-013"))


@screens.screen("link")
async def _link(ctx: ModuleContext, _seams: None, _msg: InboundMessage, arg: str) -> None:
    if not (opened := await _opened(ctx, arg)):
        return
    sold, expense_id = opened
    goods = await purchases_api.figures.supplier_expenses(ctx.conn)
    dropped = await sales_api.figures.cancelled(ctx.conn)
    done = expense_id not in goods
    if done:
        await expenses_api.containers.release(ctx.conn, expense_id, dropped, actor=ctx.person, now=ctx.now)
        done = await expenses_api.containers.link(
            ctx.conn, expense_id, sold.quote_id, sold.number, By(ctx.person, ctx.now), skip=goods
        )
    if not done:
        await ctx.reply("RS-018")
    await _costs(ctx, sold)


@screens.screen("unlink")
async def _unlink(ctx: ModuleContext, _seams: None, _msg: InboundMessage, arg: str) -> None:
    if not (opened := await _opened(ctx, arg)):
        return
    sold, expense_id = opened
    done = await expenses_api.containers.unlink(
        ctx.conn, expense_id, sold.quote_id, actor=ctx.person, now=ctx.now
    )
    if not done:
        await ctx.reply("RS-018")
    await _costs(ctx, sold)


@screens.screen("card")
async def _card(ctx: ModuleContext, _seams: None, _msg: InboundMessage, arg: str) -> None:
    if opened := await _opened(ctx, arg):
        await screens.show(ctx, opened[0])
