"""Adding a product from the chat: its name, category, units and factor (R-C12, R-C14).

The focus draft holds the answers so far; nothing but a new alias is written before the last one.
"""

from __future__ import annotations

from typing import Any, Final

from invoicebot.channels.base import InboundMessage
from invoicebot.modules.catalog import adding, ids, parties, products, texts_es
from invoicebot.modules.catalog.handler import CatalogContext, focus_state, screen, step
from invoicebot.modules.catalog.rights import require
from invoicebot.modules.catalog.view import back, button, clip, show

_SCREEN: Final = "newproduct"
_SOURCE: Final = "typed"
_NAME_MIN: Final = 2
_NAME_MAX: Final = 80
_UNIT_MAX: Final = 20
_FACTOR_MAX: Final = 10_000
#: With "Más" a page of categories leaves one of the list's 10 rows free.
_CATEGORY_ROWS: Final = 8


@screen(_SCREEN)
async def _new_product(ctx: CatalogContext, _msg: InboundMessage, _arg: str) -> None:
    await _ask_name(ctx, {})


@screen("create")
async def _create_searched(ctx: CatalogContext, _msg: InboundMessage, _arg: str) -> None:
    """Start from "No tengo …": the searched text is offered as the name (CA-013)."""
    draft = None if ctx.focus is None else ctx.focus.state.get("draft")
    text = draft.get("text") if isinstance(draft, dict) else None
    usable = isinstance(text, str) and _NAME_MIN <= len(text) <= _NAME_MAX
    await _ask_name(ctx, {"searched": text} if usable else {})


async def _ask_name(ctx: CatalogContext, draft: dict[str, Any]) -> None:
    await ctx.set_focus("prod_name", focus_state(_SCREEN, draft=draft))
    searched = draft.get("searched")
    rows = [button(ids.button_id("prodsearched"), searched)] if searched else []
    await show(ctx, "CA-161", rows)


@screen("prodsearched")
async def _take_searched(ctx: CatalogContext, msg: InboundMessage, _arg: str) -> None:
    draft = _draft(ctx, "searched")
    if draft is None:
        await ctx.open("products", msg)
        return
    await _match_name(ctx, msg, draft["searched"])


@step("prod_name")
async def _typed_name(ctx: CatalogContext, msg: InboundMessage, text: str) -> None:
    name = " ".join(text.split())
    if not _NAME_MIN <= len(name) <= _NAME_MAX:
        await _ask_name(ctx, _draft(ctx) or {})
        return
    await _match_name(ctx, msg, name)


async def _match_name(ctx: CatalogContext, msg: InboundMessage, name: str) -> None:
    """Look for the product before asking anything about it (R-C14)."""
    require(ctx.areas, "add_product")
    _, found = await adding.find(
        ctx.conn, adding.NamedAs(name, _SOURCE), _matching(ctx), actor=ctx.person, now=ctx.now
    )
    if found.product_id is None:
        await _ask_category(ctx, {"name": name}, page=0)
    else:
        await _already_there(ctx, msg, found.product_id)


async def _already_there(ctx: CatalogContext, msg: InboundMessage, product_id: int) -> None:
    await show(ctx, "CA-162", name=clip(await _name_of(ctx, product_id)))
    await ctx.set_focus("products", focus_state("products"))
    await ctx.open("product", msg, str(product_id))


async def _ask_category(ctx: CatalogContext, draft: dict[str, Any], *, page: int) -> None:
    available = await parties.categories(ctx.conn)
    if not available:
        await ctx.set_focus(ids.HOME, focus_state(ids.HOME))
        await show(ctx, "CA-115", [back(ids.HOME_BUTTON)])
        return
    if page * _CATEGORY_ROWS >= len(available):
        page = 0
    await ctx.set_focus("prod_category", focus_state(_SCREEN, page=page, draft=draft))
    shown = available[page * _CATEGORY_ROWS : (page + 1) * _CATEGORY_ROWS]
    rows = [button(ids.button_id("prodcat", record=category.id), category.name) for category in shown]
    if len(available) > _CATEGORY_ROWS:
        # "Más" goes round, back to the first page after the last.
        rows.append(button(ids.button_id("prodcat", "page", page + 1), texts_es.MORE))
    await show(ctx, "CA-163", rows)


@screen("prodcat")
async def _category_press(ctx: CatalogContext, msg: InboundMessage, arg: str) -> None:
    draft = _draft(ctx, "name")
    if draft is None or ctx.focus is None:
        await ctx.open("products", msg)
        return
    action, _, number = arg.rpartition("_")
    if action == "page" and number.isdecimal():
        await _ask_category(ctx, draft, page=int(number))
        return
    chosen = await _category(ctx, int(number) if number.isdecimal() else None)
    if chosen is None:
        await _ask_category(ctx, draft, page=ctx.focus.state["page"])
        return
    await _ask_purchase_unit(ctx, {**draft, "category_id": chosen.id})


@step("prod_category")
async def _typed_on_categories(ctx: CatalogContext, msg: InboundMessage, _text: str) -> None:
    await _category_press(ctx, msg, "")


async def _ask_purchase_unit(ctx: CatalogContext, draft: dict[str, Any]) -> None:
    await ctx.set_focus("prod_buy", focus_state(_SCREEN, draft=draft))
    rows = [button(ids.button_id("prodbuy", unit.lower()), unit) for unit in texts_es.PURCHASE_UNITS]
    await show(ctx, "CA-164", rows)


@screen("prodbuy")
async def _purchase_press(ctx: CatalogContext, msg: InboundMessage, arg: str) -> None:
    draft = _draft(ctx, "category_id")
    if draft is None:
        await ctx.open("products", msg)
        return
    if arg not in texts_es.HOW_MANY:
        await _ask_purchase_unit(ctx, draft)
        return
    await _ask_export_unit(ctx, {**draft, "purchase_unit": arg})


@step("prod_buy")
async def _typed_on_purchase(ctx: CatalogContext, msg: InboundMessage, _text: str) -> None:
    await _purchase_press(ctx, msg, "")


async def _ask_export_unit(ctx: CatalogContext, draft: dict[str, Any]) -> None:
    await ctx.set_focus("prod_export", focus_state(_SCREEN, draft=draft))
    rows = [
        button(ids.button_id("prodexport", "same"), texts_es.SAME_UNIT),
        button(ids.button_id("prodexport", "master"), texts_es.MASTER_CARTON),
        button(ids.button_id("prodexport", "other"), texts_es.OTHER),
    ]
    await show(ctx, "CA-165", rows)


@screen("prodexport")
async def _export_press(ctx: CatalogContext, msg: InboundMessage, arg: str) -> None:
    draft = _draft(ctx, "purchase_unit")
    if draft is None:
        await ctx.open("products", msg)
    elif arg == "same":
        await _take_export_unit(ctx, msg, draft, draft["purchase_unit"])
    elif arg == "master":
        await _take_export_unit(ctx, msg, draft, texts_es.MASTER_CARTON.lower())
    elif arg == "other":
        await ctx.set_focus("prod_export_typed", focus_state(_SCREEN, draft=draft))
        await show(ctx, "CA-166")
    else:
        await _ask_export_unit(ctx, draft)


@step("prod_export")
async def _typed_on_export(ctx: CatalogContext, msg: InboundMessage, _text: str) -> None:
    await _export_press(ctx, msg, "")


@step("prod_export_typed")
async def _typed_export_unit(ctx: CatalogContext, msg: InboundMessage, text: str) -> None:
    draft = _draft(ctx, "purchase_unit")
    if draft is None:
        await ctx.open("products", msg)
        return
    unit = " ".join(text.split()).lower()
    if not 1 <= len(unit) <= _UNIT_MAX:
        await show(ctx, "CA-166")
        return
    await _take_export_unit(ctx, msg, draft, unit)


async def _take_export_unit(
    ctx: CatalogContext, msg: InboundMessage, draft: dict[str, Any], unit: str
) -> None:
    """Ask how many fit in the export unit, unless it is the unit the product is bought in."""
    draft = {**draft, "export_unit": unit}
    if unit == draft["purchase_unit"]:
        await _save(ctx, msg, draft, factor=1)
        return
    await _ask_factor(ctx, draft)


async def _ask_factor(ctx: CatalogContext, draft: dict[str, Any]) -> None:
    await ctx.set_focus("prod_factor", focus_state(_SCREEN, draft=draft))
    how_many = texts_es.HOW_MANY[draft["purchase_unit"]]
    await show(ctx, "CA-167", how_many=how_many, export_unit=draft["export_unit"])


@step("prod_factor")
async def _typed_factor(ctx: CatalogContext, msg: InboundMessage, text: str) -> None:
    draft = _draft(ctx, "export_unit")
    if draft is None:
        await ctx.open("products", msg)
        return
    # The length is checked first: int() refuses a very long run of digits.
    short = len(text) <= len(str(_FACTOR_MAX)) and text.isascii() and text.isdecimal()
    if not short or not 1 <= int(text) <= _FACTOR_MAX:
        await show(ctx, "CA-168")
        return
    await _save(ctx, msg, draft, factor=int(text))


async def _save(ctx: CatalogContext, msg: InboundMessage, draft: dict[str, Any], *, factor: int) -> None:
    """Add the product and say how it is bought and exported, and any doubt it raised (R-C15)."""
    require(ctx.areas, "add_product")
    category = await _category(ctx, draft["category_id"])
    if category is None:
        # Hidden since it was chosen.
        await _ask_category(ctx, {"name": draft["name"]}, page=0)
        return
    request = adding.ProductRequest(
        name=draft["name"],
        category_id=category.id,
        purchase_unit=draft["purchase_unit"],
        export_unit=draft["export_unit"],
        factor=factor,
        source=_SOURCE,
        party_id=None,
    )
    product, found = await adding.create(ctx.conn, request, _matching(ctx), actor=ctx.person, now=ctx.now)
    if found.product_id is not None:
        # Added from another chat while this one was answering.
        await _already_there(ctx, msg, product.id)
        return
    export_unit = draft["export_unit"]
    if factor > 1:
        export_unit = texts_es.PACKED_UNIT.format(unit=export_unit, factor=factor)
    await ctx.set_focus("products", focus_state("products"))
    # The way back goes on the last message.
    home = [back(ids.HOME_BUTTON)]
    await show(
        ctx,
        "CA-014",
        [] if found.doubts else home,
        record=product.name,
        category=category.name,
        purchase_unit=draft["purchase_unit"],
        export_unit=export_unit,
    )
    if found.doubts:
        other = clip(await _name_of(ctx, found.doubts[0].product_id))
        await show(ctx, "CA-169", home, record=product.name, other=other)


async def _category(ctx: CatalogContext, category_id: int | None) -> parties.Category | None:
    """Return the category if it can still be chosen."""
    available = await parties.categories(ctx.conn)
    return next((category for category in available if category.id == category_id), None)


async def _name_of(ctx: CatalogContext, product_id: int) -> str:
    product = await products.get_product(ctx.conn, product_id)
    if product is None:
        raise RuntimeError(f"matched product {product_id} is gone")
    return product.name


def _matching(ctx: CatalogContext) -> adding.Matching:
    return adding.Matching(ctx.catalog.settings, ctx.catalog.dictionary)


def _draft(ctx: CatalogContext, key: str | None = None) -> dict[str, Any] | None:
    """Return the new product's draft if the focus still holds one, with ``key`` when given."""
    if ctx.focus is None or ctx.focus.state.get("screen") != _SCREEN:
        return None
    draft = ctx.focus.state.get("draft")
    if not isinstance(draft, dict) or (key is not None and key not in draft):
        return None
    return draft
