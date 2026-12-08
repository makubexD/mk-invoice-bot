"""``/resultados``: one container's result, and the rate it may need (RS-001 to RS-012)."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from decimal import Decimal
from typing import Any

from invoicebot.channels.base import Button, InboundMessage
from invoicebot.kernel import typed_lines
from invoicebot.kernel.amounts import money, plain
from invoicebot.kernel.registry import ModuleContext
from invoicebot.modules.results import amounts, gather, ids, rates, texts_es
from invoicebot.modules.sales import api as sales_api

type Screen = Callable[[ModuleContext, InboundMessage, str], Awaitable[None]]

RATE_STEP = "rate"
#: A typed rate is soles for one unit, above zero and under this.
_RATE_LIMIT = Decimal(100)
_CENTS = Decimal("0.01")

#: Button screens by the word after ``res_``.
SCREENS: dict[str, Screen] = {}
#: What takes a typed answer, by the focus step that asked for it.
STEPS: dict[str, Screen] = {}


def button(name: str, title: str, arg: object) -> Button:
    """A ``res_`` button; ``arg`` reaches the screen as text."""
    return Button(id=f"{ids.PREFIX}{name}_{arg}", title=title)


async def home(ctx: ModuleContext) -> None:
    """The newest container's result."""
    sold = await sales_api.figures.sold(ctx.conn)
    if not sold:
        await ctx.close_focus()
        await ctx.reply("RS-011", record=ctx.texts[texts_es.TITLE])
        return
    await show(ctx, sold[0])


async def show(ctx: ModuleContext, sold: sales_api.figures.Sold) -> None:
    """The result of one container, or what is needed to have one."""
    [container] = await gather.containers(ctx.conn, [sold])
    outcome = amounts.container_result(container)
    record = f"{ctx.texts[texts_es.TITLE]} · {sold.number}"
    others = button("list", ctx.texts["RS-107"], 0)
    month = button("month", ctx.texts["RS-108"], 0)
    if isinstance(outcome, amounts.RateNeeded):
        await ctx.set_focus(RATE_STEP, {"quote": sold.quote_id})
        await ctx.reply("RS-003", record=record, buttons=(others, month), currency=outcome.currency)
        return
    await ctx.close_focus()
    buttons = (button("costs", ctx.texts["RS-102"], sold.quote_id), others, month)
    if isinstance(outcome, amounts.Unconvertible):
        await ctx.reply("RS-008", record=record, buttons=buttons, currency=outcome.currency)
        return
    record = f"{record} · {sold.customer}"
    if outcome.missing:
        record = f"{record} · {ctx.texts[texts_es.PROVISIONAL]}"
    await ctx.reply("RS-001", record=record, buttons=buttons, **_card(ctx, container, outcome))


def _rate_shown(rate: Decimal) -> str:
    return f"{rate:.2f}" if rate == rate.quantize(_CENTS) else plain(rate)


def _card(ctx: ModuleContext, container: amounts.Container, found: amounts.Result) -> dict[str, Any]:
    """The values of RS-001."""
    sold, texts = container.sold, ctx.texts
    detail = [texts[texts_es.PROFORMA]] if amounts.Missing.EXPORT_INVOICE in found.missing else []
    if sold.currency != amounts.SOLES:
        detail.append(money(found.sale, sold.currency))
    if found.rate is not None:
        detail.append(texts[texts_es.RATE].format(rate=_rate_shown(found.rate)))
    written_off = ""
    if found.written_off:
        line = texts[texts_es.WRITTEN_OFF].format(
            amount=money(found.written_off, sold.currency),
            soles=money(found.written_off_soles, amounts.SOLES),
        )
        written_off = f"\n{line}"
    order = amounts.Missing.SUPPLIER_INVOICE in found.missing
    notes = _notes(ctx, container, found)
    return {
        "detail": "".join(f" {part}" for part in detail),
        "sale": money(found.sale_soles, amounts.SOLES),
        "written_off": written_off,
        "order": f" {texts[texts_es.ORDER]}" if order else "",
        "goods": money(found.goods_soles, amounts.SOLES),
        "n": len(container.gastos),
        "gastos": money(found.gastos_soles, amounts.SOLES),
        "result": money(found.result, amounts.SOLES),
        "margin": "" if found.margin is None else f" · {found.margin:.1f} %",
        "notes": "\n\n" + "\n".join(notes) if notes else "",
    }


def _notes(ctx: ModuleContext, container: amounts.Container, found: amounts.Result) -> list[str]:
    """The lines under the result: collected, IGV, gastos without invoice and what is missing."""
    sold, texts = container.sold, ctx.texts
    lines = []
    if sold.received and not sold.closed and found.collected is not None:
        lines.append(
            texts[texts_es.COLLECTED].format(
                received=money(sold.received, sold.currency),
                sale=money(found.sale, sold.currency),
                percent=found.collected,
            )
        )
    if found.igv_soles:
        lines.append(texts[texts_es.IGV].format(amount=money(found.igv_soles, amounts.SOLES)))
    if without := sum(gasto.invoice_missing for gasto in container.gastos):
        lines.append(texts[texts_es.NO_INVOICE].format(n=without))
    if found.missing:
        names = ", ".join(texts[texts_es.MISSING[what]] for what in found.missing)
        lines.append(texts[texts_es.LACKS].format(missing=names))
    return lines


async def _typed_rate(ctx: ModuleContext, _msg: InboundMessage, text: str) -> None:
    quote_id = ctx.focus.state["quote"] if ctx.focus else None
    found = await sales_api.figures.sold(ctx.conn, [quote_id]) if quote_id else []
    if not found:
        await home(ctx)
        return
    [sold] = found
    [container] = await gather.containers(ctx.conn, [sold])
    outcome = amounts.container_result(container)
    if isinstance(outcome, amounts.RateNeeded):
        rate = typed_lines.number(text)
        if rate is None or not 0 < rate < _RATE_LIMIT:
            await ctx.reply("RS-012", currency=outcome.currency)
            return
        if await rates.keep(ctx.conn, sold.quote_id, rate, actor=ctx.person):
            await ctx.audit("rate_kept", sold.number, {"rate": str(rate)})
    await show(ctx, sold)


STEPS[RATE_STEP] = _typed_rate
