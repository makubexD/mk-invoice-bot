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
from invoicebot.modules.catalog import api as catalog_api
from invoicebot.modules.purchases import ids, records, rights, screens_place, screens_supplier, suggest
from invoicebot.modules.purchases.screens import (
    ROWS,
    Seams,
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


@screen("byproduct")
async def _by_product(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, _arg: str) -> None:
    await ctx.set_focus(PRODUCT, {})
    await ctx.reply("CP-094")


@step(PRODUCT)
async def _product_typed(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, text: str) -> None:
    """The product the text names, or the ones it may be; CP-094 again when there is none."""
    if not text:
        await ctx.reply("CP-094")
        return
    [found] = await catalog_api.match_names(ctx.conn, ctx.areas, [text], seams.matching)
    if found.product is not None:
        await _ask_lines(ctx, product=found.product)
        return
    await ctx.set_focus(PRODUCT, {"offered": [p.id for p in found.candidates]})
    await ctx.reply("CP-094", buttons=_products("newprod", found.candidates))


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
    categories = await catalog_api.product_categories(ctx.conn, ctx.areas)
    rows = [button("newcat", c.name[:BUTTONS_LABEL_MAX_CHARS], c.id, c.group_name) for c in categories]
    await ctx.set_focus(CATEGORY, {})
    offset = number_in(arg)
    await ctx.reply("CP-096", buttons=paged(ctx, rows, offset, [], "bycategory"))


@screen("newcat")
async def _category_picked(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    category, _, offset = arg.partition("_")
    named = {str(c.id): c.name for c in await catalog_api.product_categories(ctx.conn, ctx.areas)}
    if category not in named:
        await _by_category(ctx, seams, msg, "")
        return
    sellers = await catalog_api.suppliers_in_category(ctx.conn, ctx.areas, int(category))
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
    await ctx.set_focus(CATEGORY, {"offered": [s.id for s in sellers]})
    start = number_in(offset)
    buttons = paged(ctx, rows, start, [], f"newcat_{category}")
    await ctx.reply("CP-097", buttons=buttons, category=named[category])


@screen("newsup")
async def _supplier_picked(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    state = _state(ctx, CATEGORY)
    party = None
    if state is not None and arg.isdecimal() and int(arg) in state.get("offered", []):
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
        "product": None if product is None else product.id,
        "supplier": None if supplier is None else supplier.id,
    }
    await ctx.set_focus(LINES, state)
    record = product.name if product else supplier.short_name if supplier else ""
    await ctx.reply("CP-095", record=record)


@step(LINES)
@step(WHICH)
async def _lines_typed(ctx: ModuleContext, seams: Seams, msg: InboundMessage, text: str) -> None:
    """Read and match every line; one that cannot be read or found means typing them all again."""
    state = ctx.focus.state if ctx.focus else {}
    written = [line.strip() for line in msg.text_lines or text.splitlines() if line.strip()]
    if _state(ctx, WHICH) is not None and len(written) == 1 and typed_lines.number(written[0]):
        await _settle(ctx, state)
        return
    picked = state.get("product")
    lines = await _leading(ctx, picked, written)
    written = written[len(lines) :]
    typed = typed_lines.parse("\n".join(written))
    if typed.over or len(lines) + len(typed.lines) > typed_lines.LINE_ROWS:
        await ctx.reply("CP-164", n=typed_lines.LINE_ROWS)
        return
    if not (lines or typed.lines or typed.unread):
        await ctx.reply("CP-095")
        return
    matches = await catalog_api.match_names(
        ctx.conn, ctx.areas, [line.product for line in typed.lines], seams.matching
    )
    pending = []
    unknown = []
    for line, found in zip(typed.lines, matches, strict=True):
        if found.product is not None:
            lines.append(_line(found.product, line.quantity))
        elif found.candidates:
            offered = [p.id for p in found.candidates]
            pending.append({"text": line.product, "quantity": str(line.quantity), "offered": offered})
        else:
            unknown.append(line.product)
    for unread in typed.unread:
        await ctx.reply("CP-021", line=unread)
    for name in unknown:
        await ctx.reply("CP-023", text=name)
    if typed.unread or unknown:
        await ctx.set_focus(LINES, {"product": picked, "supplier": state.get("supplier")})
        return
    kept = {
        "product": picked,
        "supplier": state.get("supplier"),
        "lines": stored(lines),
        "pending": pending,
    }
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
        found = [await catalog_api.get_product(ctx.conn, ctx.areas, i) for i in asked["offered"]]
        await ctx.set_focus(WHICH, state)
        buttons = _products("newwhich", [p for p in found if p is not None], f"{len(state['pending'])}_")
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
    count, _, product_id = arg.partition("_")
    state = _state(ctx, WHICH)
    if state is not None and count != str(len(state["pending"])):
        await _settle(ctx, state)
        return
    product = await _offered_product(ctx, WHICH, product_id)
    if product is None or state is None:
        await _by_product(ctx, seams, msg, "")
        return
    asked, *rest = state["pending"]
    line = _line(product, Decimal(asked["quantity"]))
    lines = [*state["lines"], *stored([line])]
    await _settle(ctx, {**state, "lines": lines, "pending": rest})


@screen("previous")
async def _previous(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """CP-098: the requests this person may see, newest first."""
    offset = number_in(arg)
    visible = await rights.creators(ctx.conn, ctx.person, ctx.areas, ctx.now)
    found = await records.recent(ctx.conn, visible, offset=offset, limit=ROWS + 1)
    if not found:
        await ctx.reply("CP-165")
        return
    shown = found if len(found) <= ROWS else found[: ROWS - 1]
    rows = []
    for request in shown:
        party = await catalog_api.get_supplier(ctx.conn, ctx.areas, request.supplier_id)
        described = None if party is None else party.short_name
        rows.append(button("newcopy", request.number, request.id, described))
    if len(shown) < len(found):
        rows.append(button(PREVIOUS, ctx.texts["CP-163"], offset + len(shown)))
    await ctx.set_focus(PREVIOUS, {})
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


def _products(action: str, found: Sequence[catalog_api.Product], prefix: str = "") -> tuple[Button, ...]:
    return tuple(button(action, p.name[:BUTTONS_LABEL_MAX_CHARS], f"{prefix}{p.id}", p.name) for p in found)


def _line(product: catalog_api.Product, quantity: Decimal) -> records.Line:
    """A line as typed: the quantity is already in the purchase unit (R-Q51)."""
    return records.Line(product.id, product.id, quantity, product.purchase_unit)
