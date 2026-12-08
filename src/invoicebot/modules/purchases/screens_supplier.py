"""Choosing whom to ask (R-Q53, R-Q54): CP-002 to CP-005.

The focus holds the lines to buy and the suppliers chosen so far; each chosen one gets its own
request.
"""

from __future__ import annotations

from collections.abc import Sequence
from decimal import Decimal
from typing import Any

from invoicebot.channels.base import Button, InboundMessage
from invoicebot.kernel.amounts import money, plain
from invoicebot.kernel.registry import ModuleContext
from invoicebot.modules.catalog import api as catalog_api
from invoicebot.modules.purchases import ids, records, suggest
from invoicebot.modules.purchases.screens import SCREENS, Seams, button, screen, step

CHOOSE = "supplier"
SEARCH = "supsearch"
PLACE = "place"
#: No list is longer, its fixed rows included (R-Q19).
_ROWS = 10
#: A text lists this many lines, then " y {n} más", with names cut (§5).
_LINES_SHOWN = 9
_NAME_CHARS = 20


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
    await _first(ctx, {"number": "", "folder_id": None, "lines": stored(lines)})


async def _first(ctx: ModuleContext, state: dict[str, Any]) -> None:
    """CP-002 with the usual supplier, or CP-003 with the sellers; nobody chosen yet."""
    state = {**state, "chosen": [], "adding": False, "view": "first", "text": ""}
    await ctx.set_focus(CHOOSE, state)
    lines = read_lines(state["lines"])
    found = await suggest.usual(ctx.conn, ctx.areas, lines, ctx.timezone)
    if found is None:
        await _sellers_list(ctx, state, 0)
        return
    party, when = found
    offered = await suggest.sellers(ctx.conn, ctx.areas, lines)
    rows = (
        button("sup", party.short_name, party.id),
        button("supadd", ctx.texts["CP-110"], party.id),
        button("supother", ctx.texts["CP-111"]),
    )
    await ctx.reply(
        "CP-002",
        buttons=rows,
        record=state["number"],
        lines=await _listing(ctx, suggest.sold_by(lines, offered.get(party.id))),
        supplier=party.short_name,
        month=f"{when:%m/%Y}",
    )


async def _sellers_list(ctx: ModuleContext, state: dict[str, Any], offset: int) -> None:
    """CP-003: every seller of these products, and "Otro proveedor"."""
    lines = read_lines(state["lines"])
    offered = await suggest.sellers(ctx.conn, ctx.areas, lines)
    rows = [button("sup", s.party.short_name, s.party.id) for s in offered.values()]
    await ctx.reply(
        "CP-003",
        buttons=paged(ctx, rows, offset, [button("supother", ctx.texts["CP-111"])]),
        record=state["number"],
        lines=await _listing(ctx, lines),
    )


async def _others(ctx: ModuleContext, state: dict[str, Any], offset: int) -> None:
    """CP-004: the other sellers with their latest price, then "Otro proveedor" and "Volver"."""
    state = {**state, "adding": True, "view": "others"}
    await ctx.set_focus(CHOOSE, state)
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
        rows.append(button("sup", seller.party.short_name, party_id, described))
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
    """The suppliers matching the typed text; CP-005 again when none does."""
    text = state["text"]
    hits = await catalog_api.search_suppliers(ctx.conn, ctx.areas, text, offset=offset, limit=_ROWS)
    if not hits:
        await ctx.reply("CP-005", record=state["number"])
        return
    more = len(hits) == _ROWS
    rows = [button("sup", hit.title, hit.id, hit.detail or None) for hit in hits[: _ROWS - more]]
    if more:
        rows.append(button("supmore", ctx.texts["CP-163"], offset + _ROWS - 1))
    await ctx.reply("CP-005", buttons=tuple(rows), record=state["number"])


@step(SEARCH)
async def _typed(ctx: ModuleContext, seams: Seams, msg: InboundMessage, text: str) -> None:
    if (state := _state(ctx)) is None or not text:
        await _home(ctx, seams, msg)
        return
    state = {**state, "view": "search", "text": text}
    await ctx.set_focus(SEARCH, state)
    await _search_list(ctx, state, 0)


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
    await ctx.set_focus(SEARCH, state)
    await ctx.reply("CP-005", record=state["number"])


@screen("supadd")
async def _add(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    if (state := _state(ctx)) is None or not arg.isdecimal():
        await _home(ctx, seams, msg)
        return
    if await suggest.supplier(ctx.conn, ctx.areas, int(arg)) is None:
        await _first(ctx, state)
        return
    await _others(ctx, {**state, "chosen": [int(arg)]}, 0)


@screen("sup")
async def _picked(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    if (state := _state(ctx)) is None or not arg.isdecimal():
        await _home(ctx, seams, msg)
        return
    if await suggest.supplier(ctx.conn, ctx.areas, int(arg)) is None:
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
    await ask_place(ctx, state["number"], state["folder_id"], kept, state["chosen"])


async def ask_place(
    ctx: ModuleContext,
    number: str,
    folder_id: str | None,
    lines: Sequence[records.Line],
    suppliers: list[int],
) -> None:
    """CP-006 for these lines and suppliers; ``number`` is empty with no sale."""
    kept = {"number": number, "folder_id": folder_id, "lines": stored(lines), "suppliers": suppliers}
    await ctx.set_focus(PLACE, kept)
    name = await _name(ctx, suppliers[0])
    record = f"{number} · {name}" if number else name
    await ctx.reply("CP-006", record=record, supplier=name)


def _state(ctx: ModuleContext) -> dict[str, Any] | None:
    """The choosing in progress; None for a press on an old message."""
    if ctx.focus is None or ctx.focus.module != ids.NAME or ctx.focus.step not in (CHOOSE, SEARCH):
        return None
    return ctx.focus.state


async def _home(ctx: ModuleContext, seams: Seams, msg: InboundMessage) -> None:
    await SCREENS["home"](ctx, seams, msg, "")


def stored(lines: Sequence[records.Line]) -> list[dict[str, Any]]:
    """Lines as the focus state keeps them."""
    return [
        {"product_id": line.product_id, "quantity": str(line.quantity), "unit": line.unit} for line in lines
    ]


def read_lines(rows: Sequence[dict[str, Any]]) -> list[records.Line]:
    """The lines :func:`stored` kept."""
    return [
        records.Line(row["product_id"], row["product_id"], Decimal(row["quantity"]), row["unit"])
        for row in rows
    ]


def paged(
    ctx: ModuleContext, rows: list[Button], offset: int, fixed: list[Button], more: str = "supmore"
) -> tuple[Button, ...]:
    """A page of ``rows`` under the fixed ones, counted first (R-Q19); ``more`` opens the next."""
    room = _ROWS - len(fixed)
    shown = rows[offset:]
    if len(shown) > room:
        room -= 1
        shown = [*shown[:room], button(more, ctx.texts["CP-163"], offset + room)]
    return (*shown, *fixed)


async def _name(ctx: ModuleContext, party_id: int) -> str:
    party = await catalog_api.get_supplier(ctx.conn, ctx.areas, party_id)
    return "" if party is None else party.short_name


async def _listing(ctx: ModuleContext, lines: Sequence[records.Line]) -> str:
    """The ``{lines}`` of §5: a quantity and a product name each."""
    shown = []
    for line in lines[:_LINES_SHOWN]:
        product = await catalog_api.get_product(ctx.conn, ctx.areas, line.product_id)
        name = "" if product is None else product.name[:_NAME_CHARS]
        shown.append(f"{plain(line.quantity)} × {name}")
    text = "\n".join(shown)
    rest = len(lines) - len(shown)
    return f"{text} y {rest} más" if rest else text


async def _price_of(ctx: ModuleContext, party_id: int, lines: Sequence[records.Line]) -> str | None:
    """CP-513 for the first of ``lines`` this supplier has a price of."""
    for line in lines:
        for price in await catalog_api.latest_prices(ctx.conn, ctx.areas, line.product_id):
            if price.party_id == party_id:
                shown = money(price.amount, price.currency)
                return ctx.texts["CP-513"].format(price=shown, month=f"{price.priced_on:%m/%Y}")
    return None
