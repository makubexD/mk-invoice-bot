"""A month: its containers, the gastos with no container and what is still open (R-W17, R-W18)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from invoicebot.channels.base import InboundMessage
from invoicebot.kernel import embarque_lookup
from invoicebot.kernel.amounts import money
from invoicebot.kernel.registry import ModuleContext
from invoicebot.modules.bank import api as bank_api
from invoicebot.modules.expenses import api as expenses_api
from invoicebot.modules.purchases import api as purchases_api
from invoicebot.modules.results import amounts, gather, screens, texts_es
from invoicebot.modules.sales import api as sales_api

#: The oldest year a button may ask for; the system holds nothing before it.
_FIRST_YEAR = 2000
#: The year after a month's is still a date, as the next-month bound of its loads needs.
_LAST_YEAR = date.max.year - 1
#: How many numbers a list names before counting the rest.
_LISTED_MAX = 5
#: How many other-currency gasto entries the month's note names before counting the rest.
_FOREIGN_MAX = 4


@dataclass(frozen=True)
class _Read:
    """A month's sum and the containers in it that are not final."""

    month: amounts.Month
    provisional: Sequence[str]


def _asked(ctx: ModuleContext, arg: str) -> date:
    """The first day of the month in ``YYYYMM``; this month for anything else."""
    if len(arg) == 6 and arg.isdecimal():
        year, month = int(arg[:4]), int(arg[4:])
        if _FIRST_YEAR <= year <= _LAST_YEAR and 1 <= month <= 12:
            return date(year, month, 1)
    return _today(ctx).replace(day=1)


def _today(ctx: ModuleContext) -> date:
    return ctx.now.astimezone(ZoneInfo(ctx.timezone)).date()


def _key(first: date) -> str:
    return f"{first.year}{first.month:02d}"


def _record(ctx: ModuleContext, first: date) -> str:
    record = f"{ctx.texts[texts_es.TITLE]} · {bank_api.month_name(first.month)} {first.year}"
    today = _today(ctx)
    if today.replace(day=1) != first:
        return record
    return f"{record} {ctx.texts[texts_es.AS_OF].format(day=f'{today:%d/%m}')}"


async def _read(ctx: ModuleContext, first: date) -> _Read:
    loaded = await embarque_lookup.loaded_in(ctx.conn, first.year, first.month)
    sold = {one.quote_id: one for one in await sales_api.figures.sold(ctx.conn, loaded)}
    # In load order; an embarque whose quotation is no longer accepted is not a container.
    found = await gather.containers(ctx.conn, [sold[one] for one in loaded if one in sold])
    outcomes = [(one.sold.number, amounts.container_result(one)) for one in found]
    goods = await purchases_api.figures.supplier_expenses(ctx.conn)
    dropped = await sales_api.figures.cancelled(ctx.conn)
    spent = await expenses_api.containers.spent_without_container(
        ctx.conn, first.year, first.month, goods, dropped
    )
    provisional = [number for number, one in outcomes if isinstance(one, amounts.Result) and one.missing]
    return _Read(amounts.month_sum(outcomes, spent), provisional)


def _soles(amount: Decimal) -> str:
    return money(amount, amounts.SOLES)


def _per_currency(totals: Mapping[str, Decimal]) -> str:
    return " + ".join(money(totals[one], one) for one in sorted(totals)) or _soles(Decimal(0))


def _foreign_entry(one: expenses_api.containers.Spent) -> str:
    return f"{one.category} {money(one.amount, one.currency)}"


def _foreign(spent: Sequence[expenses_api.containers.Spent]) -> str:
    return ", ".join(_foreign_entry(one) for one in spent)


def _capped(ctx: ModuleContext, items: Sequence[str], limit: int) -> str:
    """The first ``limit`` items joined by ", ", then the rest counted with RS-529."""
    if len(items) <= limit:
        return ", ".join(items)
    more = ctx.texts[texts_es.MORE_NUMBERS].format(n=len(items) - limit)
    return f"{', '.join(items[:limit])} {more}"


def _listed(ctx: ModuleContext, numbers: Sequence[str]) -> str:
    """The numbers joined by ", ", then how many more were left out once there are over ``_LISTED_MAX``."""
    return _capped(ctx, numbers, _LISTED_MAX)


def _notes(ctx: ModuleContext, read: _Read) -> list[str]:
    """What the totals hold that is not final, and what they leave out."""
    texts, month = ctx.texts, read.month
    lines = []
    if read.provisional:
        lines.append(texts[texts_es.PROVISIONAL_ONES].format(numbers=_listed(ctx, read.provisional)))
    if month.left_out:
        lines.append(texts[texts_es.LEFT_OUT].format(numbers=_listed(ctx, month.left_out)))
    if month.foreign_gastos:
        entries = [_foreign_entry(one) for one in month.foreign_gastos]
        lines.append(texts[texts_es.NOT_SUBTRACTED].format(gastos=_capped(ctx, entries, _FOREIGN_MAX)))
    return lines


@screens.screen("month")
async def _month(ctx: ModuleContext, _seams: None, _msg: InboundMessage, arg: str) -> None:
    await ctx.close_focus()
    first = _asked(ctx, arg)
    read = await _read(ctx, first)
    month, notes = read.month, _notes(ctx, read)
    before = (first - timedelta(days=1)).replace(day=1)
    goods = await purchases_api.figures.supplier_expenses(ctx.conn)
    buttons = (
        screens.button("loose", ctx.texts["RS-109"], _key(first)),
        screens.button("list", ctx.texts["RS-110"], 0),
        screens.button("month", ctx.texts["RS-111"], _key(before)),
        screens.button("home", ctx.texts["RS-105"], 0),
    )
    await ctx.reply(
        "RS-020",
        record=_record(ctx, first),
        buttons=buttons,
        loaded=len(month.counted),
        numbers=f" ({_listed(ctx, month.counted)})" if month.counted else "",
        sales=_soles(month.sales),
        result=_soles(month.result),
        margin="" if month.margin is None else f" · {month.margin:.1f} %",
        gastos=_soles(month.gastos_total),
        left=_soles(month.left),
        igv=_soles(month.igv),
        notes="".join(f"\n{line}" for line in notes),
        collect=_per_currency(await sales_api.figures.to_collect(ctx.conn)),
        pay=_per_currency(await purchases_api.figures.to_pay(ctx.conn)),
        without=await expenses_api.containers.count_without_invoice(ctx.conn, goods),
    )


@screens.screen("loose")
async def _loose(ctx: ModuleContext, _seams: None, _msg: InboundMessage, arg: str) -> None:
    await ctx.close_focus()
    first = _asked(ctx, arg)
    month = (await _read(ctx, first)).month
    lines = [f"{one.category}: {_soles(one.amount)}" for one in month.gastos]
    if month.foreign_gastos:
        lines.append(ctx.texts[texts_es.NOT_SUBTRACTED].format(gastos=_foreign(month.foreign_gastos)))
    await ctx.reply(
        "RS-021",
        record=_record(ctx, first),
        buttons=(screens.button("month", ctx.texts["RS-105"], _key(first)),),
        lines="\n".join(lines) or ctx.texts[texts_es.NOTHING],
        total=_soles(month.gastos_total),
    )
