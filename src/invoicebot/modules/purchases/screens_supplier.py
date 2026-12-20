"""Choosing whom to ask (R-Q53, R-Q54): CP-002 to CP-005.

The focus holds the lines to buy and the suppliers chosen so far; each chosen one gets its own
request.
"""

from __future__ import annotations

from collections.abc import Sequence
from decimal import Decimal
from typing import Any

from invoicebot.channels.base import InboundMessage
from invoicebot.kernel.amounts import money
from invoicebot.kernel.registry import ModuleContext
from invoicebot.kernel.screens import page_turns
from invoicebot.modules.catalog import api as catalog_api
from invoicebot.modules.purchases import ids, records, screens_place, suggest
from invoicebot.modules.purchases.screens import (
    REASK,
    ROWS,
    SCREENS,
    Seams,
    ask_at,
    back_row,
    button,
    listing,
    number_in,
    paged,
    read_lines,
    screen,
    step,
    stored,
)

CHOOSE = "supplier"
SEARCH = "supsearch"


async def start(
    ctx: ModuleContext, number: str, folder_id: str | None, wanted: Sequence[tuple[int | None, Decimal]]
) -> None:
    """Begin asking for what the sale ``number`` still needs (R-Q52)."""
    lines = await suggest.to_buy(ctx.conn, ctx.areas, number, wanted)
    if not lines:
        await ctx.reply("CP-099", record=number)
        return
    state = {"number": number, "folder_id": folder_id, "lines": stored(lines)}
    await _first(ctx, state)


async def choose(ctx: ModuleContext, lines: Sequence[records.Line]) -> None:
    """Choose whom to ask for ``lines`` that come from no sale (R-Q51)."""
    await _first(ctx, {**_kept(ctx), "number": "", "folder_id": None, "lines": stored(lines)})


def _kept(ctx: ModuleContext) -> dict[str, Any]:
    """The open question's ``ask`` and ``trail`` when it is this module's (R-K46)."""
    focus = ctx.focus
    if focus is None or focus.module != ids.NAME:
        return {}
    return {key: focus.state[key] for key in ("ask", "trail") if key in focus.state}


async def _first(ctx: ModuleContext, state: dict[str, Any]) -> None:
    """CP-002 with the usual supplier, or CP-003 with the sellers; nobody chosen yet."""
    state = {**state, "chosen": [], "adding": False, "view": "first", "text": ""}
    await ask_at(ctx, CHOOSE, state)
    lines = read_lines(state["lines"])
    found = await suggest.usual(ctx.conn, ctx.areas, lines, ctx.timezone)
    if found is None:
        await _sellers_list(ctx, state, 0)
        return
    party, when = found
    offered = await suggest.sellers(ctx.conn, ctx.areas, lines)
    rows = (
        button("sup", _marked(party), party.id),
        button("supadd", ctx.texts["CP-110"], party.id),
        button("supother", ctx.texts["CP-111"]),
        back_row(ctx),
    )
    await ctx.reply(
        "CP-002",
        buttons=rows,
        record=state["number"],
        lines=await listing(ctx, suggest.sold_by(lines, offered.get(party.id))),
        supplier=party.short_name,
        month=f"{when:%m/%Y}",
    )


async def _sellers_list(ctx: ModuleContext, state: dict[str, Any], offset: int) -> None:
    """CP-003: every seller of these products, "Otro proveedor", and "Volver" on page 1 (R-K46)."""
    lines = read_lines(state["lines"])
    offered = await suggest.sellers(ctx.conn, ctx.areas, lines)
    rows = [button("sup", _marked(s.party), s.party.id) for s in offered.values()]
    fixed = [button("supother", ctx.texts["CP-111"])]
    if not offset:
        fixed.append(back_row(ctx))
    await ctx.reply(
        "CP-003",
        buttons=paged(ctx, rows, offset, fixed),
        record=state["number"],
        lines=await listing(ctx, lines),
    )


async def _others(ctx: ModuleContext, state: dict[str, Any], offset: int) -> None:
    """CP-004: the other sellers with their latest price, then "Otro proveedor" and "Volver"."""
    state = {**state, "adding": True, "view": "others"}
    await ask_at(ctx, CHOOSE, state)
    lines = read_lines(state["lines"])
    offered = await suggest.sellers(ctx.conn, ctx.areas, lines)
    chosen = state["chosen"]
    kept = suggest.sold_by(lines, offered.get(chosen[0]))
    rows = []
    for party_id, seller in offered.items():
        if party_id in chosen:
            continue
        described = await _price_of(
            ctx, party_id, [line for line in kept if line.product_id in seller.products]
        )
        rows.append(button("sup", _marked(seller.party), party_id, described))
    fixed = [button("supother", ctx.texts["CP-111"])]
    if len(chosen) > 1:
        fixed.append(button("supdone", ctx.texts["CP-149"]))
    fixed.append(button("supback", ctx.texts["CP-112"]))
    names = [await _name(ctx, party_id) for party_id in chosen]
    await ctx.reply(
        "CP-004",
        buttons=paged(ctx, rows, offset, fixed),
        record=state["number"],
        suppliers=", ".join(names),
    )


async def _search_list(ctx: ModuleContext, state: dict[str, Any], offset: int) -> None:
    """CP-005: the suppliers matching the typed text, paged within ten rows (R-K45, R-K46)."""
    await ask_at(ctx, SEARCH, state)
    fixed = [] if offset else [back_row(ctx)]
    room = ROWS - len(fixed) - (1 if offset else 0)
    hits = await catalog_api.search_suppliers(
        ctx.conn, ctx.areas, state["text"], offset=offset, limit=room + 1
    )
    if not hits:
        await ctx.reply("CP-005", record=state["number"])
        return
    more = len(hits) > room
    shown = hits[: room - 1] if more else hits
    rows = [
        button(
            "sup",
            catalog_api.marked_name(hit.title, hit.sunat_estado, hit.sunat_condicion),
            hit.id,
            hit.detail or None,
        )
        for hit in shown
    ]
    turns = page_turns(
        offset,
        more,
        button("supmore", ctx.texts["CP-163"], offset + len(rows)),
        button("supmore", ctx.texts["CP-112"], 0),
    )
    await ctx.reply("CP-005", buttons=(*rows, *turns, *fixed), record=state["number"])


def _marked(party: catalog_api.Party) -> str:
    return catalog_api.marked_name(party.short_name, party.sunat_estado, party.sunat_condicion)


@step(SEARCH)
async def _typed(ctx: ModuleContext, seams: Seams, msg: InboundMessage, text: str) -> None:
    if (state := _state(ctx)) is None or not text:
        await _home(ctx, seams, msg)
        return
    state = {**state, "view": "search", "text": text}
    await _search_list(ctx, state, 0)


async def _ask_search(ctx: ModuleContext, state: dict[str, Any]) -> None:
    """CP-005 asking for the supplier's name (R-Q53, R-K46)."""
    await ask_at(ctx, SEARCH, state)
    await ctx.reply("CP-005", buttons=(back_row(ctx),), record=state["number"])


@screen("supmore")
async def _more(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    if (state := _state(ctx)) is None or not arg.isdecimal():
        await _home(ctx, seams, msg)
        return
    pages = {"first": _sellers_list, "others": _others, "search": _search_list}
    await pages[state["view"]](ctx, state, int(arg))


@screen("supother")
async def _other(ctx: ModuleContext, seams: Seams, msg: InboundMessage, _arg: str) -> None:
    if (state := _state(ctx)) is None:
        await _home(ctx, seams, msg)
        return
    await _ask_search(ctx, state)


@screen("supadd")
async def _add(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    if (state := _state(ctx)) is None or not arg.isdecimal():
        await _home(ctx, seams, msg)
        return
    if await suggest.supplier(ctx.conn, ctx.areas, number_in(arg)) is None:
        await _first(ctx, state)
        return
    await _others(ctx, {**state, "chosen": [int(arg)]}, 0)


@screen("sup")
async def _picked(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    if (state := _state(ctx)) is None or not arg.isdecimal():
        await _home(ctx, seams, msg)
        return
    if await suggest.supplier(ctx.conn, ctx.areas, number_in(arg)) is None:
        await _first(ctx, state)
        return
    chosen = list(dict.fromkeys([*state["chosen"], int(arg)]))
    state = {**state, "chosen": chosen}
    if state["adding"]:
        await _others(ctx, state, 0)
    else:
        await _finish(ctx, state)


@screen("supdone")
async def _done(ctx: ModuleContext, seams: Seams, msg: InboundMessage, _arg: str) -> None:
    if (state := _state(ctx)) is None or not state["chosen"]:
        await _home(ctx, seams, msg)
        return
    await _finish(ctx, state)


@screen("supback")
async def _back(ctx: ModuleContext, seams: Seams, msg: InboundMessage, _arg: str) -> None:
    if (state := _state(ctx)) is None:
        await _home(ctx, seams, msg)
        return
    await _first(ctx, state)


async def _finish(ctx: ModuleContext, state: dict[str, Any]) -> None:
    """Keep the lines the first supplier sells for every chosen one (R-Q54) and ask the place."""
    lines = read_lines(state["lines"])
    offered = await suggest.sellers(ctx.conn, ctx.areas, lines)
    kept = suggest.sold_by(lines, offered.get(state["chosen"][0]))
    await screens_place.ask_place(ctx, state["number"], state["folder_id"], kept, state["chosen"])


def _state(ctx: ModuleContext) -> dict[str, Any] | None:
    """The choosing in progress; None for a press on an old message."""
    if ctx.focus is None or ctx.focus.module != ids.NAME or ctx.focus.step not in (CHOOSE, SEARCH):
        return None
    return ctx.focus.state


async def _home(ctx: ModuleContext, seams: Seams, msg: InboundMessage) -> None:
    await SCREENS["home"](ctx, seams, msg, "")


async def _name(ctx: ModuleContext, party_id: int) -> str:
    party = await catalog_api.get_supplier(ctx.conn, ctx.areas, party_id)
    return "" if party is None else party.short_name


async def _price_of(ctx: ModuleContext, party_id: int, lines: Sequence[records.Line]) -> str | None:
    """CP-513 for the first of ``lines`` this supplier has a price of."""
    for line in lines:
        for price in await catalog_api.latest_prices(ctx.conn, ctx.areas, line.product_id):
            if price.party_id == party_id:
                shown = money(price.amount, price.currency)
                return ctx.texts["CP-513"].format(price=shown, month=f"{price.priced_on:%m/%Y}")
    return None


async def _reask_choose(
    ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, state: dict[str, Any]
) -> None:
    """Ask the supplier question again for "Volver" (R-K46)."""
    if state.get("view") == "others":
        await _others(ctx, state, 0)
        return
    await _first(ctx, state)


async def _reask_search(
    ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, state: dict[str, Any]
) -> None:
    """Ask the supplier search again for "Volver" (R-K46)."""
    if state.get("view") == "search":
        await _search_list(ctx, state, 0)
        return
    await _ask_search(ctx, state)


REASK[CHOOSE] = _reask_choose
REASK[SEARCH] = _reask_search
