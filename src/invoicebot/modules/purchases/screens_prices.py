"""Typing a supplier's prices by hand: IGV, a price a line, the validity (R-Q58), E-D288.

The focus holds the request and what was answered so far, so leaving halfway saves nothing.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import date
from decimal import Decimal
from typing import Any

from invoicebot.channels.base import BUTTONS_LABEL_MAX_CHARS, InboundMessage
from invoicebot.kernel import typed_lines
from invoicebot.kernel.igv import igv_pct
from invoicebot.kernel.registry import ModuleContext
from invoicebot.modules.catalog import api as catalog_api
from invoicebot.modules.purchases import records, versions
from invoicebot.modules.purchases.screens import (
    SCREENS,
    Seams,
    button,
    next_day,
    screen,
    state_at,
    step,
    supplier_name,
    today,
    visible_request,
)

_IGV = "price_igv"
_LINE = "price_line"
_VALID = "price_valid"
_DATE = "price_date"
#: The states that take prices; without mail a request only reaches "Borrador".
OPEN_STATES = ("draft", "sent")


@screen("price")
async def _start(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    """CP-015, every time; a request that takes no prices shows its card."""
    request = await visible_request(ctx, arg)
    if request is None or request.state not in OPEN_STATES:
        await SCREENS["card"](ctx, seams, msg, arg)
        return
    await ctx.set_focus(_IGV, {"request": request.id})
    await _ask_igv(ctx, request)


@screen("igv")
async def _igv_chosen(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    request_id, _, included = arg.partition("_")
    state = state_at(ctx, _IGV)
    if state is None or str(state["request"]) != request_id:
        await SCREENS["card"](ctx, seams, msg, request_id)
        return
    if (request := await _open(ctx, seams, msg, state)) is None:
        return
    state = {**state, "igv": included == "1", "prices": []}
    await ctx.set_focus(_LINE, state)
    await _ask_price(ctx, request, await _asked(ctx, request), 0)


@step(_IGV)
async def _typed_at_igv(ctx: ModuleContext, seams: Seams, msg: InboundMessage, _text: str) -> None:
    if (state := state_at(ctx, _IGV)) and (request := await _open(ctx, seams, msg, state)):
        await _ask_igv(ctx, request)


@step(_LINE)
async def _priced(ctx: ModuleContext, seams: Seams, msg: InboundMessage, text: str) -> None:
    """CP-016's answer; what is not a price above zero is asked again."""
    state = state_at(ctx, _LINE)
    if state is None or (request := await _open(ctx, seams, msg, state)) is None:
        return
    lines = await _asked(ctx, request)
    index = len(state["prices"])
    price = typed_lines.number(text)
    prices = [*state["prices"], str(price)]
    if not price or not versions.fits(_offer(lines, {**state, "prices": prices}), igv_pct(ctx.settings)):
        await _ask_price(ctx, request, lines, index)
        return
    state = {**state, "prices": prices}
    if len(prices) < len(lines):
        await ctx.set_focus(_LINE, state)
        await _ask_price(ctx, request, lines, len(prices))
        return
    await ctx.set_focus(_VALID, state)
    await _ask_validity(ctx, request)


@step(_VALID)
async def _typed_at_validity(ctx: ModuleContext, seams: Seams, msg: InboundMessage, _text: str) -> None:
    if (state := state_at(ctx, _VALID)) and (request := await _open(ctx, seams, msg, state)):
        await _ask_validity(ctx, request)


@screen("novalid")
async def _no_validity(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    state = state_at(ctx, _VALID)
    if state is None or str(state["request"]) != arg:
        await SCREENS["card"](ctx, seams, msg, arg)
        return
    await _save(ctx, seams, msg, state, None)


@screen("validdate")
async def _validity_date(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    state = state_at(ctx, _VALID)
    if state is None or str(state["request"]) != arg:
        await SCREENS["card"](ctx, seams, msg, arg)
        return
    if (request := await _open(ctx, seams, msg, state)) is None:
        return
    await ctx.set_focus(_DATE, state)
    await ctx.reply("CP-025", record=await _record(ctx, request))


@step(_DATE)
async def _dated(ctx: ModuleContext, seams: Seams, msg: InboundMessage, text: str) -> None:
    if (state := state_at(ctx, _DATE)) is None:
        return
    if (day := next_day(text, today(ctx))) is not None:
        await _save(ctx, seams, msg, state, day)
        return
    if (request := await _open(ctx, seams, msg, state)) is not None:
        record = await _record(ctx, request)
        await ctx.reply("CP-008", record=record, text=text[:BUTTONS_LABEL_MAX_CHARS])


async def _save(
    ctx: ModuleContext,
    seams: Seams,
    msg: InboundMessage,
    state: dict[str, Any],
    valid_until: date | None,
) -> None:
    """One version and its prices in the message's transaction, then CP-017 or CP-018."""
    if (request := await _open(ctx, seams, msg, state, lock=True)) is None:
        return
    offer = replace(_offer(await _asked(ctx, request), state), valid_until=valid_until)
    saved = await versions.save_offer(ctx, request, offer)
    await ctx.close_focus()
    who = (await records.people_names(ctx.conn)).get(ctx.person, "")
    record = await _record(ctx, request)
    await ctx.reply("CP-017" if saved == 1 else "CP-018", record=record, n=saved, who=who)


async def _open(
    ctx: ModuleContext,
    seams: Seams,
    msg: InboundMessage,
    state: dict[str, Any],
    *,
    lock: bool = False,
) -> records.Request | None:
    """The request being priced; None, with its card shown, once it takes no more prices."""
    request = await visible_request(ctx, str(state["request"]), lock=lock)
    if request is not None and request.state in OPEN_STATES:
        return request
    await ctx.close_focus()
    await SCREENS["card"](ctx, seams, msg, str(state["request"]))
    return None


async def _asked(ctx: ModuleContext, request: records.Request) -> list[records.Line]:
    version = await records.get_version(ctx.conn, request.id, 0)
    if version is None:
        raise RuntimeError(f"request {request.id} has no version 0")
    return await records.version_lines(ctx.conn, version.id)


def _offer(lines: list[records.Line], state: dict[str, Any]) -> records.Offer:
    """The asked lines with the prices answered so far."""
    # strict=False: the lines not asked yet have no price.
    priced = [
        replace(line, price=Decimal(price)) for line, price in zip(lines, state["prices"], strict=False)
    ]
    return records.Offer((*priced, *lines[len(priced) :]), includes_igv=state["igv"])


async def _ask_igv(ctx: ModuleContext, request: records.Request) -> None:
    buttons = (
        button("igv", ctx.texts["CP-118"], f"{request.id}_0"),
        button("igv", ctx.texts["CP-119"], f"{request.id}_1"),
    )
    await ctx.reply("CP-015", buttons=buttons, record=await _record(ctx, request))


async def _ask_price(
    ctx: ModuleContext, request: records.Request, lines: list[records.Line], index: int
) -> None:
    product = await catalog_api.get_product(ctx.conn, ctx.areas, lines[index].product_id)
    await ctx.reply(
        "CP-016",
        record=await _record(ctx, request),
        product="" if product is None else product.name,
        currency=request.currency,
    )


async def _ask_validity(ctx: ModuleContext, request: records.Request) -> None:
    buttons = (
        button("novalid", ctx.texts["CP-123"], request.id),
        button("validdate", ctx.texts["CP-124"], request.id),
    )
    await ctx.reply("CP-024", buttons=buttons, record=await _record(ctx, request))


async def _record(ctx: ModuleContext, request: records.Request) -> str:
    return f"{request.number} · {await supplier_name(ctx, request.supplier_id)}"
