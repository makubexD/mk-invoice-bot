"""Pricing a draft: the suggestion from cost, margin and rate, or typed prices (R-Q26, R-Q27).

Cost, margin and rate are internal: only whoever may change the draft reaches these screens
(R-Q49), and none of them goes into the proforma file.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal
from zoneinfo import ZoneInfo

from invoicebot.channels.base import Button, InboundMessage
from invoicebot.kernel import typed_lines
from invoicebot.kernel.igv import igv_pct
from invoicebot.kernel.registry import ModuleContext, TaskContext
from invoicebot.kernel.screens import today
from invoicebot.modules.catalog import api as catalog_api
from invoicebot.modules.purchases import api as purchases_api
from invoicebot.modules.sales import drafts, pricing, records, screens_send
from invoicebot.modules.sales.audit import By
from invoicebot.modules.sales.screens import SCREENS, Seams, button, screen, step
from invoicebot.sunat.port import SunatPortError

logger = logging.getLogger(__name__)

#: The focus steps: margin and rate, all the prices, and the price of one line.
ADJUST, RATE, PRICES, ONE = "price_adjust", "price_rate", "price_all", "price_one"
_TYPED_PRICE = re.compile(r"(.*\S)\s+a\s+([0-9][0-9.,]*)", re.IGNORECASE)
_MARGIN_MAX = Decimal(1000)
_RATE_MAX = Decimal(1000)
_SOLES = "PEN"


def _reprice_button(ctx: ModuleContext, quote_id: int) -> Button:
    """ "Volver" to the price summary (R-K46)."""
    return button("reprice", ctx.texts["VE-139"], quote_id)


def _resume_button(ctx: ModuleContext, quote_id: int) -> Button:
    """ "Volver" to the lines and their open question (R-K46)."""
    return button("resume", ctx.texts["VE-139"], quote_id)


@dataclass(frozen=True)
class _Terms:
    """The margin to suggest with, and the rate when the person typed one."""

    margin_pct: Decimal
    rate: Decimal | None = None


@screen("price")
async def _price(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    """ "Poner precios ya": suggest with the usual margin."""
    if (quote := await drafts.draft_or_card(ctx, seams, msg, arg, for_edit=True)) is not None:
        _suggest_after_commit(ctx, seams, msg, quote, _Terms(seams.settings.current.margin_pct))


@screen("reprice")
async def _reprice(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    """Back to the price summary with the margin and rate it had; without costs, to the lines (R-K46)."""
    if (quote := await drafts.draft_or_card(ctx, seams, msg, arg, for_edit=True)) is None:
        return
    await ctx.close_focus()
    version = await records.current_version(ctx.conn, quote)
    kept = await records.version_lines(ctx.conn, version.id)
    if all(line.cost_pen is None for line in kept):
        await SCREENS["resume"](ctx, seams, msg, arg)
        return
    margin = seams.settings.current.margin_pct if version.margin_pct is None else version.margin_pct
    # Recomputed from current costs: costs, rate and audit row may be rewritten; nothing saved is undone.
    _suggest_after_commit(ctx, seams, msg, quote, _Terms(margin, version.rate))


@screen("adjust")
async def _adjust(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    if (quote := await drafts.draft_or_card(ctx, seams, msg, arg, for_edit=True)) is None:
        return
    await ctx.set_focus(ADJUST, {"quote": quote.id})
    await ctx.reply(
        "VE-022" if quote.currency == _SOLES else "VE-021",
        buttons=(_reprice_button(ctx, quote.id),),
    )


@step(ADJUST)
async def _adjusted(ctx: ModuleContext, seams: Seams, msg: InboundMessage, text: str) -> None:
    quote = await drafts.focused(ctx, seams, msg, for_edit=True)
    if quote is None:
        return
    typed = [typed_lines.number(part.rstrip("%")) for part in text.split()]
    margin = typed[0] if typed else None
    rate = typed[1] if len(typed) == 2 else None
    bad_rate = len(typed) == 2 and not (rate and rate < _RATE_MAX)
    if margin is None or margin > _MARGIN_MAX or len(typed) > 2 or bad_rate:
        await ctx.reply(
            "VE-022" if quote.currency == _SOLES else "VE-021",
            buttons=(_reprice_button(ctx, quote.id),),
        )
        return
    _suggest_after_commit(ctx, seams, msg, quote, _Terms(margin, rate))


@step(RATE)
async def _rated(ctx: ModuleContext, seams: Seams, msg: InboundMessage, text: str) -> None:
    """VE-020 asked for the T.C.: one typed number is the rate, the margin stays as it was (R-Q27)."""
    quote = await drafts.focused(ctx, seams, msg, for_edit=True)
    if quote is None:
        return
    rate = typed_lines.number(text.strip())
    if rate is None or not 0 < rate < _RATE_MAX:
        await ctx.reply("VE-020", buttons=(_resume_button(ctx, quote.id),))
        return
    state = ctx.focus.state if ctx.focus else {}
    margin = Decimal(str(state.get("margin", seams.settings.current.margin_pct)))
    _suggest_after_commit(ctx, seams, msg, quote, _Terms(margin, rate))


@screen("suggested")
async def _use_suggested(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    """ "Usar sugerido": from the margin and rate the suggestion was shown with."""
    if (quote := await drafts.draft_or_card(ctx, seams, msg, arg, for_edit=True)) is None:
        return
    version = await records.current_version(ctx.conn, quote)
    margin, rate = version.margin_pct, version.rate
    if margin is None or (quote.currency != _SOLES and rate is None):
        _suggest_after_commit(ctx, seams, msg, quote, _Terms(seams.settings.current.margin_pct))
        return
    priced = [
        line if line.cost_pen is None else replace(line, price=pricing.suggested(line.cost_pen, margin, rate))
        for line in await records.version_lines(ctx.conn, version.id)
    ]
    await _save(ctx, seams, msg, quote, priced)


@screen("one")
async def _type_one(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    """ "Escribir precio" of the line ``<quote>_<token>`` names (R-Q29)."""
    quote_id, _, token = arg.partition("_")
    if (quote := await drafts.draft_or_card(ctx, seams, msg, quote_id, for_edit=True)) is None:
        return
    for line in await drafts.lines_of(ctx, quote):
        if str(drafts.token(line)) == token:
            await _ask_price(ctx, quote, line)
            return


async def _ask_price(ctx: ModuleContext, quote: records.Quote, line: records.Line) -> None:
    """VE-540 with the last sale price as a hint when there is one, else VE-028 (R-Q27)."""
    await ctx.set_focus(ONE, {"quote": quote.id, "line": line.text})
    last = await _last_price(ctx, quote, line)
    if last is None:
        await ctx.reply(
            "VE-028",
            product=line.text,
            currency=quote.currency,
            buttons=(_reprice_button(ctx, quote.id),),
        )
        return
    hint = button("hint", ctx.texts["VE-541"], f"{quote.id}_{drafts.token(line)}")
    await ctx.reply(
        "VE-540",
        product=line.text,
        currency=quote.currency,
        last=drafts.money(quote.currency, last),
        buttons=(hint, _reprice_button(ctx, quote.id)),
    )


async def _last_price(ctx: ModuleContext, quote: records.Quote, line: records.Line) -> Decimal | None:
    """The line's last sale price in this currency; none for a line without a product (R-Q27)."""
    if line.product_id is None:
        return None
    return await records.last_sale_price(
        ctx.conn, line.product_id, quote.currency, quote.customer_id, quote.id
    )


@screen("hint")
async def _use_hint(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    """ "Usar último" of the line ``<quote>_<token>``: re-read its hint now and save it (R-Q27)."""
    quote_id, _, token = arg.partition("_")
    if (quote := await drafts.draft_or_card(ctx, seams, msg, quote_id, for_edit=True)) is None:
        return
    kept = await drafts.lines_of(ctx, quote)
    line = next((one for one in kept if str(drafts.token(one)) == token), None)
    if line is None:
        return
    focus = ctx.focus
    if focus is None or focus.step != ONE or focus.state.get("line") != line.text:
        await _ask_price(ctx, quote, line)
        return
    last = await _last_price(ctx, quote, line)
    if last is None:
        await _ask_price(ctx, quote, line)
        return
    priced = [replace(one, price=last) if drafts.token(one) == drafts.token(line) else one for one in kept]
    await _save(ctx, seams, msg, quote, priced)


@screen("typed")
async def _type_all(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    if (quote := await drafts.draft_or_card(ctx, seams, msg, arg, for_edit=True)) is None:
        return
    await ctx.set_focus(PRICES, {"quote": quote.id})
    await ctx.reply("VE-023", buttons=(_reprice_button(ctx, quote.id),))


@step(PRICES)
async def _typed_all(ctx: ModuleContext, seams: Seams, msg: InboundMessage, text: str) -> None:
    """Take "<producto> a <precio>" lines; what matches no line is asked again."""
    if (quote := await drafts.focused(ctx, seams, msg, for_edit=True)) is None:
        return
    kept = await drafts.lines_of(ctx, quote)
    understood = True
    for written in msg.text_lines or (text,):
        found = _TYPED_PRICE.fullmatch(written)
        price = typed_lines.number(found.group(2)) if found else None
        named = _named(kept, found.group(1)) if found else None
        if not price or named is None:
            understood = False
            continue
        kept = [replace(line, price=price) if line.text == named else line for line in kept]
    if not understood and all(line.price is not None for line in kept):
        await ctx.reply("VE-023", buttons=(_reprice_button(ctx, quote.id),))
        return
    await _save(ctx, seams, msg, quote, kept)


@step(ONE)
async def _typed_one(ctx: ModuleContext, seams: Seams, msg: InboundMessage, text: str) -> None:
    if (quote := await drafts.focused(ctx, seams, msg, for_edit=True)) is None or ctx.focus is None:
        return
    kept = await drafts.lines_of(ctx, quote)
    name = str(ctx.focus.state.get("line"))
    price = typed_lines.number(text)
    if not price:
        focused = next((line for line in kept if line.text == name), None)
        if focused is not None:
            await _ask_price(ctx, quote, focused)
            return
        await ctx.reply(
            "VE-028",
            product=name,
            currency=quote.currency,
            buttons=(_reprice_button(ctx, quote.id),),
        )
        return
    priced = [replace(line, price=price) if line.text == name else line for line in kept]
    await _save(ctx, seams, msg, quote, priced)


def _named(kept: Sequence[records.Line], typed: str) -> str | None:
    """The one product of the lines whose name holds every typed word, or is exactly it."""
    wanted = typed.casefold().split()
    names = {line.text for line in kept}
    exact = [name for name in names if name.casefold() == typed.casefold()]
    held = exact or [name for name in names if all(word in name.casefold() for word in wanted)]
    return held[0] if len(held) == 1 else None


async def _save(
    ctx: ModuleContext,
    seams: Seams,
    msg: InboundMessage,
    quote: records.Quote,
    priced: Sequence[records.Line],
) -> None:
    """Keep the prices, write the file, then ask the next missing price or show the result."""
    # A tiny exchange rate gives a price no column holds, under a total that fits.
    too_dear = any(line.price is not None and line.price > records.PRICE_MAX for line in priced)
    if too_dear or records.total_of(priced) > records.TOTAL_MAX:
        await ctx.reply("VE-023", buttons=(_reprice_button(ctx, quote.id),))
        return
    await records.replace_lines(ctx.conn, By(ctx.person, ctx.now), quote, priced)
    drafts.write_then(ctx, seams, msg, quote, _priced)


async def _priced(ctx: ModuleContext, quote: records.Quote) -> None:
    """The next line without a price (VE-028), else the sale against its cost (VE-024 to VE-026)."""
    version = await records.current_version(ctx.conn, quote)
    kept = await records.version_lines(ctx.conn, version.id)
    missing = next((line for line in kept if line.price is None), None)
    if missing is not None:
        await _ask_price(ctx, quote, missing)
        return
    await _compared(ctx, quote, version, kept)
    await screens_send.ask_terms(ctx, quote)


async def _compared(
    ctx: ModuleContext, quote: records.Quote, version: records.Version, kept: Sequence[records.Line]
) -> None:
    total = drafts.money(quote.currency, version.total)
    result = pricing.summary(kept, version.rate)
    comparable = quote.currency == _SOLES or version.rate is not None
    if result.cost_pen is None or result.margin_pct is None or not comparable:
        await ctx.reply("VE-026", total=total)
        return
    values = {
        "total": total,
        "cost": drafts.money(_SOLES, result.cost_pen),
        "margin": drafts.number(result.margin_pct),
    }
    if quote.currency == _SOLES:
        await ctx.reply("VE-025", buttons=(), **values)
    else:
        await ctx.reply("VE-024", buttons=(), rate=drafts.number(version.rate or Decimal(0)), **values)


def _suggest_after_commit(
    ctx: ModuleContext, seams: Seams, msg: InboundMessage, quote: records.Quote, terms: _Terms
) -> None:
    async def suggest(task: TaskContext) -> None:
        await _suggest(task, seams, msg, quote, terms)

    ctx.after_commit(suggest)


async def _ordered(
    ctx: ModuleContext, number: str, found: dict[int, catalog_api.CostPrices], igv: Decimal
) -> dict[int, catalog_api.CostPrices]:
    """A product the sale has ordered takes that price in place of the catalog's (R-Q26)."""
    zone = ZoneInfo(ctx.timezone)
    costs = await purchases_api.costs(ctx.conn, number, igv)
    for product_id in list(found):
        # A purchase made before a merge holds the line's product; one made after, the kept one.
        product = await catalog_api.get_product(ctx.conn, ctx.areas, product_id)
        kept = product.id if product is not None else product_id
        if (cost := costs.get(product_id) or costs.get(kept)) is None:
            continue
        supplier = await catalog_api.cost_supplier(ctx.conn, ctx.areas, cost.supplier_id)
        day = cost.confirmed_at.astimezone(zone).date()
        price = catalog_api.CostPrice(supplier, cost.price, cost.currency, day, False)
        found[product_id] = catalog_api.CostPrices(found[product_id].factor, (price,))
    return found


async def _suggest(
    task: TaskContext, seams: Seams, msg: InboundMessage, quote: records.Quote, terms: _Terms
) -> None:
    """Read the costs, ask SUNAT outside any transaction, keep what it gave and show it."""
    async with task.transaction() as conn:
        ctx = await task.message_context(conn, msg)
        products = {line.product_id for line in await drafts.lines_of(ctx, quote) if line.product_id}
        found = {one: await catalog_api.cost_prices(conn, ctx.areas, one) for one in products}
        igv = igv_pct(ctx.settings)
        asked_on = today(ctx)
        if ctx.module_on("purchases"):
            found = await _ordered(ctx, quote.number, found, igv)
    days = {price.priced_on for one in found.values() for price in one.prices if price.currency == "USD"}
    usd_rates = {day: rate for day in days if (rate := await _rate(seams, day)) is not None}
    rate = terms.rate
    if quote.currency == _SOLES:
        rate = None
    elif rate is None and quote.currency == "USD":
        # a day already asked for is not asked again, whether it gave a rate or not
        rate = usd_rates.get(asked_on) if asked_on in days else await _rate(seams, asked_on)
    costs = {one: pricing.line_cost(prices, igv, usd_rates) for one, prices in found.items()}
    async with task.transaction() as conn:
        ctx = await task.message_context(conn, msg)
        if (current := await drafts.draft(ctx, quote.id, for_edit=True)) is None:
            return
        kept = []
        for line in await drafts.lines_of(ctx, current):
            cost = costs.get(line.product_id) if line.product_id else None
            kept.append(replace(line, cost_pen=None if cost is None else cost.cost_pen))
        by = By(ctx.person, ctx.now)
        await records.replace_lines(
            conn, by, current, kept, (await records.current_version(conn, current)).total
        )
        await records.set_pricing(conn, by, current, terms.margin_pct, rate)
        suppliers = sorted({cost.supplier for cost in costs.values() if cost is not None})
        await _show(ctx, current, kept, _Terms(terms.margin_pct, rate), suppliers)


async def _rate(seams: Seams, day: date) -> Decimal | None:
    try:
        return await seams.sunat.exchange_rate(day)
    except SunatPortError as err:
        # A day the file does not list is expected (R-Q15, E-D725); the adapter logs a real failure itself.
        logger.debug("no exchange rate", extra={"error_type": type(err).__name__})
        return None


async def _show(
    ctx: ModuleContext,
    quote: records.Quote,
    kept: Sequence[records.Line],
    terms: _Terms,
    suppliers: Sequence[str],
) -> None:
    """VE-018 or VE-019; VE-020 without a rate; with no cost at all the prices are typed."""
    cost = pricing.summary(kept, terms.rate).cost_pen
    if cost is None:
        await _priced(ctx, quote)
        return
    typed = button("typed", ctx.texts["VE-125"], quote.id)
    soles = quote.currency == _SOLES
    if not soles and terms.rate is None:
        await ctx.set_focus(RATE, {"quote": quote.id, "margin": str(terms.margin_pct)})
        await ctx.reply(
            "VE-020",
            buttons=(
                button("adjust", ctx.texts["VE-127"], quote.id),
                typed,
                _resume_button(ctx, quote.id),
            ),
        )
        return
    buttons: tuple[Button, ...] = (
        button("suggested", ctx.texts["VE-123"], quote.id),
        button("adjust", ctx.texts["VE-126" if soles else "VE-124"], quote.id),
        typed,
        _resume_button(ctx, quote.id),
    )
    prices = drafts.cut(
        "\n".join(
            f"{line.text}: "
            + (
                "—"
                if line.cost_pen is None
                else drafts.money(
                    quote.currency, pricing.suggested(line.cost_pen, terms.margin_pct, terms.rate)
                )
            )
            for line in kept
        )
    )
    values = {
        "cost": drafts.money(_SOLES, cost),
        "margin": drafts.number(terms.margin_pct),
        "prices": prices,
    }
    if terms.rate is None:
        customer = await catalog_api.get_customer(ctx.conn, ctx.areas, quote.customer_id)
        name = "" if customer is None else customer.short_name
        await ctx.reply("VE-019", buttons=buttons, customer=name, **values)
        return
    await ctx.reply(
        "VE-018",
        buttons=buttons,
        suppliers=", ".join(suppliers),
        rate=drafts.number(terms.rate),
        **values,
    )
