"""A request with no sale (R-Q51): by product, by category or from a past request, E-D285.

Each way ends with the typed or copied lines handed to the supplier choice. The focus holds what
is known so far; the quantities are typed in the purchase unit.
"""

from __future__ import annotations

from collections.abc import Sequence
from decimal import Decimal
from typing import Any

from invoicebot.channels.base import BUTTONS_LABEL_MAX_CHARS, Button, InboundMessage
from invoicebot.kernel import typed_lines
from invoicebot.kernel.registry import ModuleContext
from invoicebot.kernel.screens import page_turns
from invoicebot.modules.catalog import api as catalog_api
from invoicebot.modules.purchases import ids, records, rights, screens_place, screens_supplier, suggest
from invoicebot.modules.purchases.screens import (
    REASK,
    ROWS,
    Seams,
    ask_at,
    back_row,
    button,
    number_in,
    paged,
    read_lines,
    screen,
    step,
    stored,
)

PRODUCT = "newproduct"
CATEGORY = "newcategory"
LINES = "newlines"
WHICH = "newwhich"
PREVIOUS = "previous"


def _kept(ctx: ModuleContext, *questions: tuple[str, object | None]) -> dict[str, Any]:
    """The open question's ``ask`` and ``trail`` when it is one of ``questions`` (R-K46)."""
    focus = ctx.focus
    if focus is None or focus.module != ids.NAME:
        return {}
    if not any(focus.step == step and focus.state.get("field") == field for step, field in questions):
        return {}
    return {key: focus.state[key] for key in ("ask", "trail") if key in focus.state}


async def _products_by_id(ctx: ModuleContext, offered: Sequence[int]) -> list[catalog_api.Product]:
    """The products still in the catalog for the ids ``offered``."""
    found: list[catalog_api.Product] = []
    for product_id in offered:
        product = await catalog_api.get_product(ctx.conn, ctx.areas, product_id)
        if product is not None:
            found.append(product)
    return found


@screen("byproduct")
async def _by_product(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, _arg: str) -> None:
    await _ask_product(ctx, {})


async def _ask_product(ctx: ModuleContext, state: dict[str, Any]) -> None:
    """CP-094, with the products it still offers when the text named more than one (R-Q51, R-K46)."""
    offered = await _products_by_id(ctx, state.get("offered", []))
    next_state = {**state, "offered": [p.id for p in offered]} if state.get("offered") else state
    await _reply_product(ctx, next_state, offered)


async def _reply_product(
    ctx: ModuleContext, state: dict[str, Any], offered: Sequence[catalog_api.Product]
) -> None:
    await ask_at(ctx, PRODUCT, state)
    await ctx.reply("CP-094", buttons=(*_products("newprod", offered), back_row(ctx)))


@step(PRODUCT)
async def _product_typed(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, text: str) -> None:
    """The product the text names, or the ones it may be; CP-094 again when there is none."""
    if not text:
        state = ctx.focus.state if ctx.focus is not None else {}
        await _ask_product(ctx, state)
        return
    [found] = await catalog_api.match_names(ctx.conn, ctx.areas, [text], seams.matching)
    if found.product is not None:
        await _ask_lines(ctx, product=found.product)
        return
    offered = {**_kept(ctx, (PRODUCT, None)), "offered": [p.id for p in found.candidates]}
    await _reply_product(ctx, offered, found.candidates)


@screen("newprod")
async def _product_picked(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    product = await _offered_product(ctx, PRODUCT, arg)
    if product is None:
        await _by_product(ctx, seams, msg, "")
        return
    await _ask_lines(ctx, product=product)


@screen("bycategory")
async def _by_category(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """CP-096: the catalog's categories; ``arg`` is where the page starts."""
    await _ask_categories(ctx, number_in(arg))


async def _ask_categories(ctx: ModuleContext, offset: int = 0) -> None:
    """CP-096 page at ``offset``; page 1 carries "Volver" (R-Q51, R-K46)."""
    categories = await catalog_api.product_categories(ctx.conn, ctx.areas)
    rows = [button("newcat", c.name[:BUTTONS_LABEL_MAX_CHARS], c.id, c.group_name) for c in categories]
    state = {**_kept(ctx, (CATEGORY, "category")), "field": "category"}
    await ask_at(ctx, CATEGORY, state)
    fixed = [] if offset else [back_row(ctx)]
    await ctx.reply("CP-096", buttons=paged(ctx, rows, offset, fixed, "bycategory"))


@screen("newcat")
async def _category_picked(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    category, _, offset = arg.partition("_")
    category_id = number_in(category)
    if not category_id:
        await _by_category(ctx, seams, msg, "")
        return
    await _ask_suppliers(ctx, category_id, number_in(offset))


async def _ask_suppliers(ctx: ModuleContext, category_id: int, offset: int = 0) -> None:
    """CP-097 page at ``offset``; with nobody to list, the lines first (R-Q51, R-K46)."""
    named = {c.id: c.name for c in await catalog_api.product_categories(ctx.conn, ctx.areas)}
    if category_id not in named:
        await _ask_categories(ctx)
        return
    sellers = await catalog_api.suppliers_in_category(ctx.conn, ctx.areas, category_id)
    if not sellers:
        # Nobody to list: the lines first, and the supplier is searched for after them.
        await _ask_lines(ctx)
        return
    rows = [
        button(
            "newsup",
            catalog_api.marked_name(s.short_name, s.sunat_estado, s.sunat_condicion)[
                :BUTTONS_LABEL_MAX_CHARS
            ],
            s.id,
        )
        for s in sellers
    ]
    state = {
        **_kept(ctx, (CATEGORY, "category"), (CATEGORY, "supplier")),
        "field": "supplier",
        "category": category_id,
        "offered": [s.id for s in sellers],
    }
    await ask_at(ctx, CATEGORY, state)
    fixed = [] if offset else [back_row(ctx)]
    buttons = paged(ctx, rows, offset, fixed, f"newcat_{category_id}")
    await ctx.reply("CP-097", buttons=buttons, category=named[category_id])


@screen("newsup")
async def _supplier_picked(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    state = _state(ctx, CATEGORY)
    party = None
    if (
        state is not None
        and state.get("field") == "supplier"
        and arg.isdecimal()
        and int(arg) in state.get("offered", [])
    ):
        party = await suggest.supplier(ctx.conn, ctx.areas, int(arg))
    if party is None:
        await _by_category(ctx, seams, msg, "")
        return
    await _ask_lines(ctx, supplier=party)


async def _ask_lines(
    ctx: ModuleContext,
    *,
    product: catalog_api.Product | None = None,
    supplier: catalog_api.Party | None = None,
) -> None:
    """CP-095, headed by the product or the supplier already picked."""
    state = {
        **_kept(ctx, (PRODUCT, None), (CATEGORY, "category"), (CATEGORY, "supplier")),
        "product": None if product is None else product.id,
        "supplier": None if supplier is None else supplier.id,
    }
    await ask_at(ctx, LINES, state)
    record = product.name if product else supplier.short_name if supplier else ""
    await ctx.reply("CP-095", buttons=(back_row(ctx),), record=record)


def _lines_state(ctx: ModuleContext, state: dict[str, Any]) -> dict[str, Any]:
    """The lines question's state, keeping the flow's ``ask`` and ``trail`` (R-K46)."""
    return {
        **_kept(ctx, (LINES, None), (WHICH, state.get("field"))),
        "product": state.get("product"),
        "supplier": state.get("supplier"),
    }


@step(LINES)
@step(WHICH)
async def _lines_typed(ctx: ModuleContext, seams: Seams, msg: InboundMessage, text: str) -> None:
    """Read and match every line; one that cannot be read or found means typing them all again."""
    state = ctx.focus.state if ctx.focus else {}
    written = [line.strip() for line in msg.text_lines or text.splitlines() if line.strip()]
    picked = state.get("product")
    lines = await _leading(ctx, picked, written)
    written = written[len(lines) :]
    typed = typed_lines.parse("\n".join(written))
    if typed.over or len(lines) + len(typed.lines) > typed_lines.LINE_ROWS:
        await ctx.reply("CP-164", buttons=(back_row(ctx),), n=typed_lines.LINE_ROWS)
        return
    if not (lines or typed.lines or typed.unread):
        await ctx.reply("CP-095", buttons=(back_row(ctx),))
        return
    matches = await catalog_api.match_names(
        ctx.conn, ctx.areas, [line.product for line in typed.lines], seams.matching
    )
    pending = []
    unknown = []
    for index, (line, found) in enumerate(zip(typed.lines, matches, strict=True)):
        if found.product is not None:
            lines.append(_line(found.product, line.quantity))
        elif found.candidates:
            offered = [p.id for p in found.candidates]
            pending.append(
                {"index": index, "text": line.product, "quantity": str(line.quantity), "offered": offered}
            )
        else:
            unknown.append(line.product)
    if typed.unread or unknown:
        await ask_at(ctx, LINES, _lines_state(ctx, state))
        for unread in typed.unread:
            await ctx.reply("CP-021", buttons=(back_row(ctx),), line=unread)
        for name in unknown:
            await ctx.reply("CP-023", buttons=(back_row(ctx),), text=name)
        return
    kept = {**_lines_state(ctx, state), "lines": stored(lines), "pending": pending}
    await _settle(ctx, kept)


async def _leading(ctx: ModuleContext, picked: int | None, written: list[str]) -> list[records.Line]:
    """A first line that is only a number is that many of the product picked by "Por producto"."""
    quantity = typed_lines.number(written[0]) if picked and written else None
    if not picked or not quantity:
        return []
    product = await catalog_api.get_product(ctx.conn, ctx.areas, picked)
    return [] if product is None else [_line(product, quantity)]


async def _settle(ctx: ModuleContext, state: dict[str, Any]) -> None:
    """Ask which product the next doubtful line is; with none left, go on to the supplier."""
    if state["pending"]:
        asked = state["pending"][0]
        found = await _products_by_id(ctx, asked["offered"])
        await ask_at(ctx, WHICH, {**state, "field": asked["index"]})
        buttons = (*_products("newwhich", found), back_row(ctx))
        await ctx.reply("CP-100", buttons=buttons, text=asked["text"])
        return
    lines = read_lines(state["lines"])
    supplier_id = state["supplier"]
    if supplier_id is not None and await suggest.supplier(ctx.conn, ctx.areas, supplier_id):
        await screens_place.ask_place(ctx, "", None, lines, [supplier_id])
    else:
        await screens_supplier.choose(ctx, lines)


@screen("newwhich")
async def _which(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    product = await _offered_product(ctx, WHICH, arg)
    if product is None or (state := _state(ctx, WHICH)) is None:
        await _by_product(ctx, seams, msg, "")
        return
    asked, *rest = state["pending"]
    line = _line(product, Decimal(asked["quantity"]))
    lines = [*state["lines"], *stored([line])]
    await _settle(ctx, {**state, "lines": lines, "pending": rest})


@screen("previous")
async def _previous(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """CP-098: the requests this person may see, newest first."""
    await _ask_previous(ctx, number_in(arg))


async def _ask_previous(ctx: ModuleContext, offset: int) -> None:
    """CP-098 page at ``offset``; page 1 carries "Volver" and later pages their own (R-K46)."""
    visible = await rights.creators(ctx.conn, ctx.person, ctx.areas, ctx.now)
    room = ROWS - 1
    found = await records.recent(ctx.conn, visible, offset=offset, limit=room + 1)
    if not found:
        await ctx.reply("CP-165")
        return
    has_more = len(found) > room
    shown = found[: room - 1] if has_more else found
    rows = []
    for request in shown:
        party = await catalog_api.get_supplier(ctx.conn, ctx.areas, request.supplier_id)
        described = None if party is None else party.short_name
        rows.append(button("newcopy", request.number, request.id, described))
    rows.extend(
        page_turns(
            offset,
            has_more,
            button(PREVIOUS, ctx.texts["CP-163"], offset + len(shown)),
            button(PREVIOUS, ctx.texts["CP-112"], 0),
        )
    )
    await ask_at(ctx, PREVIOUS, _kept(ctx, (PREVIOUS, None)))
    if not offset:
        rows.append(back_row(ctx))
    await ctx.reply("CP-098", buttons=tuple(rows))


@screen("newcopy")
async def _copy(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    """Copy what was asked, and from whom; rights are checked again for a late or forged press."""
    request = await records.get_request(ctx.conn, number_in(arg))
    visible = await rights.creators(ctx.conn, ctx.person, ctx.areas, ctx.now)
    asked = None
    if request is not None and rights.allowed(visible, request.created_by):
        asked = await records.get_version(ctx.conn, request.id, 0)
    if request is None or asked is None:
        await _previous(ctx, seams, msg, "")
        return
    lines = await records.version_lines(ctx.conn, asked.id)
    if await suggest.supplier(ctx.conn, ctx.areas, request.supplier_id):
        await screens_place.ask_place(ctx, "", None, lines, [request.supplier_id])
    else:
        await screens_supplier.choose(ctx, lines)


async def _reask_product(
    ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, state: dict[str, Any]
) -> None:
    """Ask for the product again for "Volver" (R-K46)."""
    await _ask_product(ctx, state)


async def _reask_category(
    ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, state: dict[str, Any]
) -> None:
    """Ask for the category or the suppliers of the chosen one for "Volver" (R-K46)."""
    category = state.get("category")
    if state.get("field") == "supplier" and isinstance(category, int):
        await _ask_suppliers(ctx, category)
        return
    await _ask_categories(ctx)


async def _reask_lines(
    ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, state: dict[str, Any]
) -> None:
    """Ask for the lines again for "Volver", headed by the product or supplier (R-K46)."""
    record = ""
    product_id = state.get("product")
    supplier_id = state.get("supplier")
    if isinstance(product_id, int):
        product = await catalog_api.get_product(ctx.conn, ctx.areas, product_id)
        record = "" if product is None else product.name
    elif isinstance(supplier_id, int):
        party = await suggest.supplier(ctx.conn, ctx.areas, supplier_id)
        record = "" if party is None else party.short_name
    await ask_at(ctx, LINES, state)
    await ctx.reply("CP-095", buttons=(back_row(ctx),), record=record)


async def _reask_which(ctx: ModuleContext, seams: Seams, msg: InboundMessage, state: dict[str, Any]) -> None:
    """Ask which product the doubtful line is for "Volver" (R-K46)."""
    pending = state.get("pending") or []
    if not pending:
        await _by_product(ctx, seams, msg, "")
        return
    asked = pending[0]
    found = await _products_by_id(ctx, asked["offered"])
    await ask_at(ctx, WHICH, {**state, "field": asked["index"]})
    buttons = (*_products("newwhich", found), back_row(ctx))
    await ctx.reply("CP-100", buttons=buttons, text=asked["text"])


async def _reask_previous(
    ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, _state_arg: dict[str, Any]
) -> None:
    """Ask from which past request to copy for "Volver" (R-K46)."""
    await _ask_previous(ctx, 0)


REASK[PRODUCT] = _reask_product
REASK[CATEGORY] = _reask_category
REASK[LINES] = _reask_lines
REASK[WHICH] = _reask_which
REASK[PREVIOUS] = _reask_previous


def _state(ctx: ModuleContext, name: str) -> dict[str, Any] | None:
    """The focus state at the step ``name``; None for a press on an old message."""
    if ctx.focus is None or ctx.focus.module != ids.NAME or ctx.focus.step != name:
        return None
    return ctx.focus.state


async def _offered_product(ctx: ModuleContext, name: str, arg: str) -> catalog_api.Product | None:
    """The pressed product, when it is one the step ``name`` is offering now."""
    if (state := _state(ctx, name)) is None or not arg.isdecimal():
        return None
    offered = state["pending"][0]["offered"] if name == WHICH else state.get("offered", [])
    if int(arg) not in offered:
        return None
    return await catalog_api.get_product(ctx.conn, ctx.areas, int(arg))


def _products(action: str, found: Sequence[catalog_api.Product]) -> tuple[Button, ...]:
    return tuple(button(action, p.name[:BUTTONS_LABEL_MAX_CHARS], p.id, p.name) for p in found)


def _line(product: catalog_api.Product, quantity: Decimal) -> records.Line:
    """A line as typed: the quantity is already in the purchase unit (R-Q51)."""
    return records.Line(product.id, product.id, quantity, product.purchase_unit)
