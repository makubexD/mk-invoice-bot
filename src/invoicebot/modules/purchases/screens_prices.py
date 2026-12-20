"""Typing a supplier's prices by hand: IGV, a price a line, the validity (R-Q58), E-D288.

The focus holds the request and what was answered so far, so leaving halfway saves nothing.
"""

from __future__ import annotations

from dataclasses import replace as with_values
from datetime import date
from decimal import Decimal
from typing import Any

from invoicebot.channels.base import BUTTONS_LABEL_MAX_CHARS, Button, InboundMessage
from invoicebot.kernel import typed_lines
from invoicebot.kernel.amounts import money
from invoicebot.kernel.igv import igv_pct
from invoicebot.kernel.registry import ModuleContext, TaskContext
from invoicebot.modules.catalog import api as catalog_api
from invoicebot.modules.purchases import mail_records, quote_files, records, versions
from invoicebot.modules.purchases.order import after_prices
from invoicebot.modules.purchases.screens import (
    PRICEABLE_STATES,
    REASK,
    SCREENS,
    Seams,
    ask_at,
    back_row,
    button,
    next_day,
    number_in,
    product_name,
    screen,
    state_at,
    step,
    supplier_name,
    today,
    visible_request,
)

_IGV = "price_igv"
_LINE = "price_line"
_OTHER = "price_other"
#: What marks a line as priced for a different product (E-D148).
_OTHER_WORD = "otro"
_VALID = "price_valid"
_DATE = "price_date"


@screen("price")
async def _start(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    """CP-015, every time; a request that takes no prices shows its card."""
    arg, _, held = arg.partition("_")  # a reply's button also names its file (E-D379)
    request = await visible_request(ctx, arg)
    if request is None or request.state not in PRICEABLE_STATES:
        await SCREENS["card"](ctx, seams, msg, arg)
        return
    await ask_at(ctx, _IGV, {"request": request.id, "file": await _pdf(ctx, request.id, held)})
    await _ask_igv(ctx, request)


async def _pdf(ctx: ModuleContext, request_id: int, held: str) -> list[Any] | None:
    """``[mail, place, name]`` of the PDF a reply's button named; None for prices by hand."""
    event, _, place = held.partition("_")
    if not place.isdecimal():
        return None
    found = await mail_records.reply_file(ctx.conn, request_id, number_in(event), number_in(place))
    if found is None or not found[1].lower().endswith(".pdf"):
        return None
    return [found[0], number_in(place), found[1]]


@screen("igv")
async def _igv_chosen(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    request_id, _, included = arg.partition("_")
    state = state_at(ctx, _IGV)
    if state is None or str(state["request"]) != request_id:
        await SCREENS["card"](ctx, seams, msg, request_id)
        return
    if (request := await _open(ctx, seams, msg, state)) is None:
        return
    state = {**state, "igv": included == "1", "prices": [], "others": {}, "field": 0}
    await ask_at(ctx, _LINE, state)
    await _ask_price(ctx, request, await _asked(ctx, request), state)


@step(_IGV)
async def _typed_at_igv(ctx: ModuleContext, seams: Seams, msg: InboundMessage, _text: str) -> None:
    if (state := state_at(ctx, _IGV)) is not None:
        await _reask_igv(ctx, seams, msg, state)


@step(_LINE)
async def _priced(ctx: ModuleContext, seams: Seams, msg: InboundMessage, text: str) -> None:
    """CP-016's answer; what is not a price above zero is asked again."""
    state = state_at(ctx, _LINE)
    if state is None or (request := await _open(ctx, seams, msg, state)) is None:
        return
    lines = await _asked(ctx, request)
    index = state["field"]
    if text.casefold() == _OTHER_WORD:
        await ask_at(ctx, _OTHER, state)
        await _ask_other(ctx, request, lines[index])
        return
    price = typed_lines.number(text)
    prices = [*state["prices"], str(price)]
    if not price or not versions.fits(_offer(lines, {**state, "prices": prices}), igv_pct(ctx.settings)):
        await _ask_price(ctx, request, lines, state)
        return
    state = {**state, "prices": prices}
    if len(prices) < len(lines):
        next_state = {**state, "field": index + 1}
        await ask_at(ctx, _LINE, next_state)
        await _ask_price(ctx, request, lines, next_state)
        return
    await ask_at(ctx, _VALID, {**state, "field": None})
    await _ask_validity(ctx, request)


@step(_OTHER)
async def _other_named(ctx: ModuleContext, seams: Seams, msg: InboundMessage, text: str) -> None:
    """The product offered instead: the one the text names, or a choice among those it may be."""
    state = state_at(ctx, _OTHER)
    if state is None or (request := await _open(ctx, seams, msg, state)) is None:
        return
    lines = await _asked(ctx, request)
    [found] = await catalog_api.match_names(ctx.conn, ctx.areas, [text], seams.matching)
    if found.product is not None:
        await _offered_instead(ctx, request, lines, state, found.product.id)
        return
    await ask_at(ctx, _OTHER, {**state, "offered": [product.id for product in found.candidates]})
    buttons = tuple(
        button("other", product.name[:BUTTONS_LABEL_MAX_CHARS], product.id, product.name)
        for product in found.candidates
    )
    await _ask_other(ctx, request, lines[state["field"]], buttons)


@screen("other")
async def _other_picked(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    state = state_at(ctx, _OTHER)
    if state is None or not arg.isdecimal() or int(arg) not in state.get("offered", []):
        await SCREENS["home"](ctx, seams, msg, "")
        return
    if (request := await _open(ctx, seams, msg, state)) is not None:
        await _offered_instead(ctx, request, await _asked(ctx, request), state, int(arg))


async def _offered_instead(
    ctx: ModuleContext,
    request: records.Request,
    lines: list[records.Line],
    state: dict[str, Any],
    product_id: int,
) -> None:
    """Ask the price of what is offered; naming the asked product takes the REEMPLAZO back."""
    index = state["field"]
    others = {key: value for key, value in state["others"].items() if key != str(index)}
    if product_id != lines[index].asked_product_id:
        others[str(index)] = product_id
    state = {**state, "others": others}
    await ask_at(ctx, _LINE, state)
    await _ask_price(ctx, request, lines, state)


@step(_VALID)
async def _typed_at_validity(ctx: ModuleContext, seams: Seams, msg: InboundMessage, _text: str) -> None:
    if (state := state_at(ctx, _VALID)) is not None:
        await _reask_valid(ctx, seams, msg, state)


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
    await ask_at(ctx, _DATE, state)
    await ctx.reply("CP-025", buttons=(back_row(ctx),), record=await _record(ctx, request))


@step(_DATE)
async def _dated(ctx: ModuleContext, seams: Seams, msg: InboundMessage, text: str) -> None:
    if (state := state_at(ctx, _DATE)) is None:
        return
    if (day := next_day(text, today(ctx))) is not None:
        await _save(ctx, seams, msg, state, day)
        return
    if (request := await _open(ctx, seams, msg, state)) is not None:
        record = await _record(ctx, request)
        await ctx.reply(
            "CP-008", buttons=(back_row(ctx),), record=record, text=text[:BUTTONS_LABEL_MAX_CHARS]
        )


async def _save(
    ctx: ModuleContext,
    seams: Seams,
    msg: InboundMessage,
    state: dict[str, Any],
    valid_until: date | None,
) -> None:
    """One version and its prices in the message's transaction, then CP-017, CP-018 or CP-026.

    Prices read from a PDF take its name as their reference; it is saved after the commit.
    """
    if (request := await _open(ctx, seams, msg, state, lock=True)) is None:
        return
    offer = with_values(_offer(await _asked(ctx, request), state), valid_until=valid_until)
    version, saved = await versions.save_offer(ctx, request, offer)
    await ctx.close_focus()
    record = await _record(ctx, request)
    if offer.source is None:
        who = (await records.people_names(ctx.conn)).get(ctx.person, "")
        await ctx.reply("CP-017" if saved == 1 else "CP-018", record=record, n=saved, who=who)
    else:
        await _answer_pdf(ctx, seams, request, version, record)
    await after_prices(ctx, request)


async def _answer_pdf(
    ctx: ModuleContext, seams: Seams, request: records.Request, version: records.Version, record: str
) -> None:
    """CP-026, and the PDF saved once the version is committed."""
    await ctx.reply(
        "CP-026",
        record=record,
        reference=version.shown_reference(ctx.texts["CP-523"]),
        net=money(version.total_net or Decimal(0), request.currency),
        gross=money(version.total_gross or Decimal(0), request.currency),
    )

    async def keep(task: TaskContext) -> None:
        await quote_files.save(task, seams, version.id)

    ctx.after_commit(keep)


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
    if request is not None and request.state in PRICEABLE_STATES:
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
    """The asked lines with the prices and REEMPLAZO answered so far."""
    others = state["others"]
    swapped = [
        with_values(line, product_id=others[str(index)], replacement="pending")
        if str(index) in others
        else line
        for index, line in enumerate(lines)
    ]
    # strict=False: the lines not asked yet have no price.
    priced = [
        with_values(line, price=Decimal(price)) for line, price in zip(swapped, state["prices"], strict=False)
    ]
    offer = records.Offer((*priced, *swapped[len(priced) :]), includes_igv=state["igv"])
    if (file := state.get("file")) is None:
        return offer
    message_id, place, name = file
    return with_values(
        offer,
        reference=_reference_of(name),
        source=(message_id, place),
    )


def _reference_of(name: str) -> str:
    """The reference a supplier's PDF name gives: one line, no ".pdf", as the supplier wrote it."""
    stem = name[: -len(".pdf")] if name.lower().endswith(".pdf") else name
    return " ".join(stem.split())[: records.REFERENCE_CHARS] or name


async def _ask_igv(ctx: ModuleContext, request: records.Request) -> None:
    buttons = (
        button("igv", ctx.texts["CP-118"], f"{request.id}_0"),
        button("igv", ctx.texts["CP-119"], f"{request.id}_1"),
        back_row(ctx),
    )
    await ctx.reply("CP-015", buttons=buttons, record=await _record(ctx, request))


async def _ask_price(
    ctx: ModuleContext, request: records.Request, lines: list[records.Line], state: dict[str, Any]
) -> None:
    """CP-016 for the next line, naming the product offered for it."""
    index = state["field"]
    product_id = state["others"].get(str(index), lines[index].product_id)
    await ctx.reply(
        "CP-016",
        buttons=(back_row(ctx),),
        record=await _record(ctx, request),
        product=await product_name(ctx, product_id),
        currency=request.currency,
    )


async def _ask_other(
    ctx: ModuleContext,
    request: records.Request,
    line: records.Line,
    buttons: tuple[Button, ...] = (),
) -> None:
    product = await product_name(ctx, line.asked_product_id)
    await ctx.reply(
        "CP-022",
        buttons=(*buttons, back_row(ctx)),
        record=await _record(ctx, request),
        product=product,
    )


async def _ask_validity(ctx: ModuleContext, request: records.Request) -> None:
    buttons = (
        button("novalid", ctx.texts["CP-123"], request.id),
        button("validdate", ctx.texts["CP-124"], request.id),
        back_row(ctx),
    )
    await ctx.reply("CP-024", buttons=buttons, record=await _record(ctx, request))


async def _record(ctx: ModuleContext, request: records.Request) -> str:
    return f"{request.number} · {await supplier_name(ctx, request.supplier_id)}"


async def _reask_igv(ctx: ModuleContext, seams: Seams, msg: InboundMessage, state: dict[str, Any]) -> None:
    """Ask whether prices include IGV again for "Volver" (R-K46)."""
    if (request := await _open(ctx, seams, msg, state)) is None:
        return
    await ask_at(ctx, _IGV, state)
    await _ask_igv(ctx, request)


async def _reask_line(ctx: ModuleContext, seams: Seams, msg: InboundMessage, state: dict[str, Any]) -> None:
    """Ask for the line's price again for "Volver" (R-K46)."""
    if (request := await _open(ctx, seams, msg, state)) is None:
        return
    lines = await _asked(ctx, request)
    await ask_at(ctx, _LINE, state)
    await _ask_price(ctx, request, lines, state)


async def _reask_other(ctx: ModuleContext, seams: Seams, msg: InboundMessage, state: dict[str, Any]) -> None:
    """Ask for the product offered instead again for "Volver" (R-K46)."""
    if (request := await _open(ctx, seams, msg, state)) is None:
        return
    lines = await _asked(ctx, request)
    await ask_at(ctx, _OTHER, state)
    buttons = []
    for product_id in state.get("offered", []):
        product = await catalog_api.get_product(ctx.conn, ctx.areas, product_id)
        if product is not None:
            title = product.name[:BUTTONS_LABEL_MAX_CHARS]
            buttons.append(button("other", title, product.id, product.name))
    await _ask_other(ctx, request, lines[state["field"]], tuple(buttons))


async def _reask_valid(ctx: ModuleContext, seams: Seams, msg: InboundMessage, state: dict[str, Any]) -> None:
    """Ask about the quotation's validity again for "Volver" (R-K46)."""
    if (request := await _open(ctx, seams, msg, state)) is None:
        return
    await ask_at(ctx, _VALID, state)
    await _ask_validity(ctx, request)


async def _reask_date(ctx: ModuleContext, seams: Seams, msg: InboundMessage, state: dict[str, Any]) -> None:
    """Ask for the validity date again for "Volver" (R-K46)."""
    if (request := await _open(ctx, seams, msg, state)) is None:
        return
    await ask_at(ctx, _DATE, state)
    await ctx.reply("CP-025", buttons=(back_row(ctx),), record=await _record(ctx, request))


REASK[_IGV] = _reask_igv
REASK[_LINE] = _reask_line
REASK[_OTHER] = _reask_other
REASK[_VALID] = _reask_valid
REASK[_DATE] = _reask_date
