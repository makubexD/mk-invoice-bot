"""The product screens: adding one, and its card, name, units, category and merge (R-C12 to R-C16).

A new product's answers wait in the focus draft; nothing but a new alias is written before the
last one. Editing a saved product's category or units asks the same questions, with its
``product_id`` and name in the draft. A card keeps the product's id in the focus ``record``.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Final

from invoicebot.channels.base import InboundMessage
from invoicebot.kernel.screens import page_turns
from invoicebot.modules.catalog import adding, ids, parties, prices, products, texts_es
from invoicebot.modules.catalog import search as catalog_search
from invoicebot.modules.catalog.back import REASK, ask_at, back_row
from invoicebot.modules.catalog.choices import choice_id, choice_of, stamped
from invoicebot.modules.catalog.format import money, month, numbered
from invoicebot.modules.catalog.handler import CatalogContext, focus_state, screen, step
from invoicebot.modules.catalog.normalize import normalize
from invoicebot.modules.catalog.rights import require
from invoicebot.modules.catalog.screens_history import history_row
from invoicebot.modules.catalog.view import (
    back,
    button,
    card_rows,
    clip,
    hide_row,
    page_number,
    pressable,
    show,
)

_SCREEN: Final = "newproduct"
_SOURCE: Final = "typed"
_UNIT_MAX: Final = 20
_FACTOR_MAX: Final = 10_000
#: With "Más" and "Volver" a page of categories fills the list's 10 rows.
_CATEGORY_ROWS: Final = 8
#: With "Más" and "Volver" a page of products to merge with fills the list's 10 rows.
_MERGE_ROWS: Final = 8
_SEARCH_MIN: Final = 2
_PRODUCT_HITS: Final[tuple[catalog_search.HitKind, ...]] = ("product",)
# With these the longest card stays under the 1024 characters a text with buttons takes.
_CARD_ALIASES: Final = 5
_CARD_PRICES: Final = 6
_CARD_NAME_MAX: Final = 60
#: The card's rows and the screen each opens; "Volver" is added after them.
_CARD_ROWS: Final = (
    ("prices", texts_es.PRODUCT_PRICES),
    ("prodrename", texts_es.PRODUCT_RENAME),
    ("produnits", texts_es.PRODUCT_UNITS),
    ("prodcategory", texts_es.PRODUCT_CATEGORY),
    ("prodmerge", texts_es.PRODUCT_MERGE),
    ("prodnames", texts_es.PRODUCT_NAMES),
)


@screen(_SCREEN, "add_product")
async def _new_product(ctx: CatalogContext, _msg: InboundMessage, _arg: str) -> None:
    await _ask_name(ctx, {})


@screen("create", "add_product")
async def _create_searched(ctx: CatalogContext, _msg: InboundMessage, _arg: str) -> None:
    """Start from "No tengo …": the searched text is offered as the name (CA-013)."""
    draft = None if ctx.focus is None else ctx.focus.state.get("draft")
    text = draft.get("text") if isinstance(draft, dict) else None
    usable = isinstance(text, str) and adding.NAME_MIN <= len(text) <= adding.NAME_MAX
    await _ask_name(ctx, {"searched": text} if usable else {})


def _question_state(draft: Mapping[str, Any], focus_step: str, *, page: int = 0) -> dict[str, Any]:
    """Return the state of one product question, with its "Volver" target (R-K46)."""
    target = ["product", draft["product_id"]] if "product_id" in draft else ["products", ""]
    return {
        **focus_state(_SCREEN, page=page, draft=dict(draft)),
        "field": focus_step,
        "target": target,
    }


async def _ask_name(ctx: CatalogContext, draft: dict[str, Any]) -> None:
    draft = stamped(draft)
    await ask_at(ctx, "prod_name", _question_state(draft, "prod_name"))
    focus = ctx.focus
    asked: Mapping[str, Any] = focus.state["draft"] if focus is not None else draft
    searched = asked.get("searched")
    rows = [button(choice_id("prodsearched", None, asked), searched)] if searched else []
    rows.append(back_row(ctx))
    await show(ctx, "CA-161", rows)


@screen("prodsearched", "add_product")
async def _take_searched(ctx: CatalogContext, msg: InboundMessage, arg: str) -> None:
    draft = _draft_at(ctx, "prod_name")
    if draft is None:
        await ctx.open("products", msg)
    elif choice_of(arg, draft) != "" or "searched" not in draft:
        await _ask_name(ctx, draft)
    else:
        await _match_name(ctx, msg, draft["searched"])


@step("prod_name", "add_product")
async def _typed_name(ctx: CatalogContext, msg: InboundMessage, text: str) -> None:
    name = " ".join(text.split())
    if not adding.NAME_MIN <= len(name) <= adding.NAME_MAX:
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
        await show(ctx, "CA-115", [back(ctx, ids.HOME_BUTTON)])
        return
    if page * _CATEGORY_ROWS >= len(available):
        page = 0
    await ask_at(ctx, "prod_category", _question_state(draft, "prod_category", page=page))
    focus = ctx.focus
    asked: Mapping[str, Any] = focus.state["draft"] if focus is not None else draft
    shown = available[page * _CATEGORY_ROWS : (page + 1) * _CATEGORY_ROWS]
    rows = [button(choice_id("prodcat", f"pick{category.id}", asked), category.name) for category in shown]
    turns = page_turns(
        page,
        len(available) > (page + 1) * _CATEGORY_ROWS,
        button(choice_id("prodcat", f"page{page + 1}", asked), ctx.texts[texts_es.MORE]),
        button(choice_id("prodcat", "page0", asked), ctx.texts[texts_es.BACK]),
    )
    rows = [*rows, *turns]
    if page == 0:
        rows.append(back_row(ctx))
    await show(ctx, "CA-163", rows, record=_heading(draft))


@screen("prodcat", "add_product")
async def _category_press(ctx: CatalogContext, msg: InboundMessage, arg: str) -> None:
    draft = _draft_at(ctx, "prod_category", "name")
    if draft is None or ctx.focus is None:
        await ctx.open("products", msg)
        return
    choice = choice_of(arg, draft) or ""
    if choice.startswith("page"):
        await _ask_category(ctx, draft, page=page_number(choice.removeprefix("page")))
        return
    number = choice.removeprefix("pick")
    chosen = await _category(ctx, int(number) if choice.startswith("pick") and number.isdecimal() else None)
    if chosen is None:
        await _ask_category(ctx, draft, page=ctx.focus.state["page"])
        return
    if "product_id" in draft:
        await _update(ctx, msg, draft["product_id"], {"category_id": chosen.id})
        return
    await _ask_purchase_unit(ctx, {**draft, "category_id": chosen.id})


@step("prod_category", "add_product")
async def _typed_on_categories(ctx: CatalogContext, msg: InboundMessage, _text: str) -> None:
    await _category_press(ctx, msg, "")


async def _ask_purchase_unit(ctx: CatalogContext, draft: dict[str, Any]) -> None:
    await ask_at(ctx, "prod_buy", _question_state(draft, "prod_buy"))
    focus = ctx.focus
    asked: Mapping[str, Any] = focus.state["draft"] if focus is not None else draft
    rows = [button(choice_id("prodbuy", unit.lower(), asked), unit) for unit in texts_es.PURCHASE_UNITS]
    rows.append(back_row(ctx))
    await show(ctx, "CA-164", rows, record=_heading(draft))


@screen("prodbuy", "add_product")
async def _purchase_press(ctx: CatalogContext, msg: InboundMessage, arg: str) -> None:
    draft = _draft_at(ctx, "prod_buy", "category_id")
    if draft is None:
        await ctx.open("products", msg)
        return
    choice = choice_of(arg, draft)
    if choice is None or choice not in texts_es.HOW_MANY:
        await _ask_purchase_unit(ctx, draft)
        return
    await _ask_export_unit(ctx, {**draft, "purchase_unit": choice})


@step("prod_buy", "add_product")
async def _typed_on_purchase(ctx: CatalogContext, msg: InboundMessage, _text: str) -> None:
    await _purchase_press(ctx, msg, "")


async def _ask_export_unit(ctx: CatalogContext, draft: dict[str, Any]) -> None:
    await ask_at(ctx, "prod_export", _question_state(draft, "prod_export"))
    focus = ctx.focus
    asked: Mapping[str, Any] = focus.state["draft"] if focus is not None else draft
    rows = [
        button(choice_id("prodexport", "same", asked), ctx.texts[texts_es.SAME_UNIT]),
        button(choice_id("prodexport", "master", asked), texts_es.MASTER_CARTON),
        button(choice_id("prodexport", "other", asked), ctx.texts[texts_es.OTHER]),
        back_row(ctx),
    ]
    await show(ctx, "CA-165", rows, record=_heading(draft))


@screen("prodexport", "add_product")
async def _export_press(ctx: CatalogContext, msg: InboundMessage, arg: str) -> None:
    draft = _draft_at(ctx, "prod_export", "purchase_unit")
    choice = None if draft is None else choice_of(arg, draft)
    if draft is None:
        await ctx.open("products", msg)
    elif choice == "same":
        await _take_export_unit(ctx, msg, draft, draft["purchase_unit"])
    elif choice == "master":
        await _take_export_unit(ctx, msg, draft, texts_es.MASTER_CARTON.lower())
    elif choice == "other":
        await _ask_typed_export_unit(ctx, draft)
    else:
        await _ask_export_unit(ctx, draft)


async def _ask_typed_export_unit(ctx: CatalogContext, draft: dict[str, Any]) -> None:
    await ask_at(ctx, "prod_export_typed", _question_state(draft, "prod_export_typed"))
    await show(ctx, "CA-166", [back_row(ctx)], record=_heading(draft))


@step("prod_export", "add_product")
async def _typed_on_export(ctx: CatalogContext, msg: InboundMessage, _text: str) -> None:
    await _export_press(ctx, msg, "")


@step("prod_export_typed", "add_product")
async def _typed_export_unit(ctx: CatalogContext, msg: InboundMessage, text: str) -> None:
    draft = _draft(ctx, "purchase_unit")
    if draft is None:
        await ctx.open("products", msg)
        return
    unit = " ".join(text.split()).lower()
    if not 1 <= len(unit) <= _UNIT_MAX:
        await _ask_typed_export_unit(ctx, draft)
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


async def _ask_factor(ctx: CatalogContext, draft: dict[str, Any], *, retry: bool = False) -> None:
    await ask_at(ctx, "prod_factor", _question_state(draft, "prod_factor"))
    if retry:
        await show(ctx, "CA-168", [back_row(ctx)], record=_heading(draft))
        return
    how_many = ctx.texts[texts_es.HOW_MANY[draft["purchase_unit"]]]
    await show(
        ctx,
        "CA-167",
        [back_row(ctx)],
        record=_heading(draft),
        how_many=how_many,
        export_unit=draft["export_unit"],
    )


@step("prod_factor", "add_product")
async def _typed_factor(ctx: CatalogContext, msg: InboundMessage, text: str) -> None:
    draft = _draft(ctx, "export_unit")
    if draft is None:
        await ctx.open("products", msg)
        return
    # The length is checked first: int() refuses a very long run of digits.
    short = len(text) <= len(str(_FACTOR_MAX)) and text.isascii() and text.isdecimal()
    if not short or not 1 <= int(text) <= _FACTOR_MAX:
        await _ask_factor(ctx, draft, retry=True)
        return
    await _save(ctx, msg, draft, factor=int(text))


async def _reask_draft(
    ctx: CatalogContext, msg: InboundMessage, state: Mapping[str, Any], *keys: str
) -> dict[str, Any] | None:
    """Re-check the right and the draft of a product question for "Volver" (R-K46)."""
    require(ctx.areas, "add_product")
    draft = state.get("draft")
    if state.get("screen") != _SCREEN or not isinstance(draft, Mapping):
        await ctx.open("products", msg)
        return None
    asked = dict(draft)
    product_id = asked.get("product_id")
    if product_id is not None:
        require(ctx.areas, "edit_product")
        if await _editable(ctx, product_id if isinstance(product_id, int) else None) is None:
            await ctx.open("products", msg)
            return None
    if any(key not in asked for key in keys):
        await ctx.open("products", msg)
        return None
    return asked


async def _reask_name(ctx: CatalogContext, msg: InboundMessage, state: dict[str, Any]) -> None:
    """Ask for the product's name again for "Volver" (R-K46)."""
    asked = await _reask_draft(ctx, msg, state)
    if asked is not None:
        await _ask_name(ctx, asked)


async def _reask_category(ctx: CatalogContext, msg: InboundMessage, state: dict[str, Any]) -> None:
    """Ask for the product's category again for "Volver" (R-K46)."""
    asked = await _reask_draft(ctx, msg, state, "name")
    if asked is None:
        return
    page = state.get("page")
    await _ask_category(ctx, asked, page=page if isinstance(page, int) else 0)


async def _reask_purchase(ctx: CatalogContext, msg: InboundMessage, state: dict[str, Any]) -> None:
    """Ask how the product is bought again for "Volver" (R-K46)."""
    asked = await _reask_draft(ctx, msg, state, "name", "category_id")
    if asked is not None:
        await _ask_purchase_unit(ctx, asked)


async def _reask_export(ctx: CatalogContext, msg: InboundMessage, state: dict[str, Any]) -> None:
    """Ask how the product is exported again for "Volver" (R-K46)."""
    asked = await _reask_draft(ctx, msg, state, "name", "category_id", "purchase_unit")
    if asked is not None:
        await _ask_export_unit(ctx, asked)


async def _reask_typed_export(ctx: CatalogContext, msg: InboundMessage, state: dict[str, Any]) -> None:
    """Ask for the export unit again for "Volver" (R-K46)."""
    asked = await _reask_draft(ctx, msg, state, "name", "category_id", "purchase_unit")
    if asked is not None:
        await _ask_typed_export_unit(ctx, asked)


async def _reask_factor(ctx: CatalogContext, msg: InboundMessage, state: dict[str, Any]) -> None:
    """Ask how many fit in the export unit again for "Volver" (R-K46)."""
    required = ("name", "category_id", "purchase_unit", "export_unit")
    asked = await _reask_draft(ctx, msg, state, *required)
    if asked is not None:
        await _ask_factor(ctx, asked)


async def _reask_products(ctx: CatalogContext, msg: InboundMessage, _state: dict[str, Any]) -> None:
    """Show the products list again for an old "Volver" after the product was saved (R-K46)."""
    await ctx.open("products", msg)


async def _reask_rename(ctx: CatalogContext, msg: InboundMessage, state: dict[str, Any]) -> None:
    """Ask for the product's new name again for "Volver" (R-K46)."""
    require(ctx.areas, "edit_product")
    if state.get("screen") != "product":
        await ctx.open("products", msg)
        return
    record = state.get("record")
    product = await _editable(ctx, record if isinstance(record, int) else None)
    if product is None:
        await ctx.open("products", msg)
        return
    await _ask_new_name(ctx, product)


async def _reask_merge_search(ctx: CatalogContext, msg: InboundMessage, state: dict[str, Any]) -> None:
    """Ask what to merge the product with again for "Volver" (R-K46)."""
    require(ctx.areas, "merge")
    if state.get("screen") != "product":
        await ctx.open("products", msg)
        return
    record = state.get("record")
    product = await _editable(ctx, record if isinstance(record, int) else None)
    if product is None:
        await ctx.open("products", msg)
        return
    draft = state.get("draft")
    text = draft.get("text") if isinstance(draft, Mapping) else None
    if isinstance(text, str) and len(text) >= _SEARCH_MIN:
        page = state.get("page")
        await _show_matches(ctx, product, text, page=page if isinstance(page, int) else 0)
        return
    await _ask_merge_search(ctx, product)


REASK["prod_name"] = _reask_name
REASK["prod_category"] = _reask_category
REASK["prod_buy"] = _reask_purchase
REASK["prod_export"] = _reask_export
REASK["prod_export_typed"] = _reask_typed_export
REASK["prod_factor"] = _reask_factor
REASK["products"] = _reask_products
REASK["prod_rename"] = _reask_rename
REASK["prod_merge_search"] = _reask_merge_search


async def _save(ctx: CatalogContext, msg: InboundMessage, draft: dict[str, Any], *, factor: int) -> None:
    """Add the product and say how it is bought and exported, and any doubt it raised (R-C15).

    For a product being edited, store its new units instead.
    """
    if "product_id" in draft:
        units = {name: draft[name] for name in ("purchase_unit", "export_unit")}
        await _update(ctx, msg, draft["product_id"], {**units, "factor": factor})
        return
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
    home = [back(ctx, ids.HOME_BUTTON)]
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


@screen("product", "view_products")
async def _product_card(ctx: CatalogContext, msg: InboundMessage, arg: str) -> None:
    product = await _standing_for(ctx, int(arg) if arg.isdecimal() else None)
    if product is None:
        await ctx.open("products", msg)
        return
    await _show_card(ctx, product)


@step("prod_card", "view_products")
async def _typed_on_card(ctx: CatalogContext, msg: InboundMessage, _text: str) -> None:
    await _product_card(ctx, msg, str(_record(ctx)))


async def _show_card(ctx: CatalogContext, product: products.Product) -> None:
    """Show what the catalog knows about a product (A5, R-C16)."""
    await ctx.set_focus("prod_card", focus_state("product", record=product.id))
    rows = card_rows(ctx, product.id, _CARD_ROWS)
    hide = hide_row(ctx, "prodhide", product.id, ctx.texts[texts_es.PRODUCT_HIDE], product.hidden_at)
    if hide is not None:
        rows.append(hide)
    history = history_row(ctx, "product", product.id)
    if history is not None:
        rows.append(history)
    empty = texts_es.FORMATS["empty"]
    await show(
        ctx,
        "CA-170",
        [*rows, back(ctx, ids.button_id("products"))],
        record=product.name,
        category=await _category_name(ctx, product.category_id),
        purchase=product.purchase_unit or empty,
        export=product.export_unit or empty,
        factor=product.factor,
        aliases=await _also_written(ctx, product),
        prices=await _price_lines(ctx, product.id),
    )


async def _category_name(ctx: CatalogContext, category_id: int) -> str:
    # A hidden category is not listed.
    category = await _category(ctx, category_id)
    return texts_es.FORMATS["empty"] if category is None else _short(category.name)


async def _also_written(ctx: CatalogContext, product: products.Product) -> str:
    """Return the line with the other texts the product is known by, or nothing."""
    known = [alias.raw for alias in await products.aliases(ctx.conn, product.id)]
    others = [raw for raw in dict.fromkeys(known) if raw != product.name]
    if not others:
        return ""
    quoted = [texts_es.FORMATS["quoted"].format(text=_short(raw)) for raw in others[:_CARD_ALIASES]]
    return ctx.texts[texts_es.PIECES["also_written"]].format(names=", ".join(quoted)) + "\n"


async def _price_lines(ctx: CatalogContext, product_id: int) -> str:
    """Return each supplier's latest price, one line each (R-C17)."""
    latest = await prices.latest_prices(ctx.conn, product_id)
    if not latest:
        return ctx.texts[texts_es.PIECES["no_prices"]]
    lines = []
    for price in latest[:_CARD_PRICES]:
        supplier = await parties.get_party(ctx.conn, price.party_id)
        if supplier is None:
            raise RuntimeError(f"price {price.id} names no party")
        lines.append(
            texts_es.FORMATS["price_line"].format(
                supplier=supplier.short_name,
                amount=money(price.amount, price.currency),
                month=month(price.priced_on),
            )
        )
    left = len(latest) - len(lines)
    if left:
        lines.append(ctx.texts[texts_es.PIECES["more_prices"]].format(count=left))
    return "\n".join(lines)


@screen("prodrename", "edit_product")
async def _rename(ctx: CatalogContext, msg: InboundMessage, arg: str) -> None:
    product = await _editable(ctx, int(arg) if arg.isdecimal() else None)
    if product is None:
        await ctx.open("product", msg, arg)
        return
    await _ask_new_name(ctx, product)


async def _ask_new_name(ctx: CatalogContext, product: products.Product) -> None:
    state = {
        **focus_state("product", record=product.id),
        "field": "prod_rename",
        "target": ["product", product.id],
    }
    await ask_at(ctx, "prod_rename", state)
    await show(ctx, "CA-171", [back_row(ctx)], record=product.name)


@step("prod_rename", "edit_product")
async def _typed_new_name(ctx: CatalogContext, msg: InboundMessage, text: str) -> None:
    product = await _editable(ctx, _record(ctx))
    if product is None:
        await ctx.open("product", msg, str(_record(ctx)))
        return
    name = " ".join(text.split())
    if not adding.NAME_MIN <= len(name) <= adding.NAME_MAX:
        await _ask_new_name(ctx, product)
        return
    key = normalize(name, ctx.catalog.dictionary)
    holder = await products.name_holder(ctx.conn, ctx.catalog.dictionary, key, besides=product.id)
    if holder is not None:
        await _refuse_clash(ctx, product, holder)
        return
    await products.rename_product(ctx.conn, product.id, name, key.key, actor=ctx.person, now=ctx.now)
    await show(ctx, "CA-172", record=name, name=name)
    await ctx.open("product", msg, str(product.id))


async def _refuse_clash(ctx: CatalogContext, product: products.Product, holder: products.Product) -> None:
    """Say another product already has that name and offer to merge into it (R-C16)."""
    state = {
        **focus_state("product", record=product.id, draft={"clash": holder.id}),
        "field": "prod_rename",
        "target": ["product", product.id],
    }
    await ask_at(ctx, "prod_rename", state)
    rows = []
    if pressable(ctx, "prodclash"):
        rows.append(button(ids.button_id("prodclash", record=holder.id), ctx.texts[texts_es.MERGE]))
    rows.append(button(ids.button_id("product", record=product.id), ctx.texts[texts_es.CANCEL]))
    await show(ctx, "CA-175", rows, record=product.name, other=holder.name)


@screen("produnits", "edit_product")
async def _edit_units(ctx: CatalogContext, msg: InboundMessage, arg: str) -> None:
    product = await _editable(ctx, int(arg) if arg.isdecimal() else None)
    if product is None:
        await ctx.open("product", msg, arg)
        return
    await _ask_purchase_unit(ctx, _edit_draft(product))


@screen("prodcategory", "edit_product")
async def _edit_category(ctx: CatalogContext, msg: InboundMessage, arg: str) -> None:
    product = await _editable(ctx, int(arg) if arg.isdecimal() else None)
    if product is None:
        await ctx.open("product", msg, arg)
        return
    await _ask_category(ctx, _edit_draft(product), page=0)


def _edit_draft(product: products.Product) -> dict[str, Any]:
    """Return a draft for editing the product's units or category, with a fresh flow token (R-K46)."""
    return stamped({"product_id": product.id, "name": product.name, "category_id": product.category_id})


async def _update(ctx: CatalogContext, msg: InboundMessage, product_id: int, fields: dict[str, Any]) -> None:
    product = await _editable(ctx, product_id)
    if product is not None:
        require(ctx.areas, "edit_product")
        await products.update_product(ctx.conn, product.id, fields, actor=ctx.person, now=ctx.now)
        await show(ctx, "CA-121", record=product.name)
    await ctx.open("product", msg, str(product_id))


@screen("prodmerge", "merge")
async def _merge(ctx: CatalogContext, msg: InboundMessage, arg: str) -> None:
    product = await _editable(ctx, int(arg) if arg.isdecimal() else None)
    if product is None:
        await ctx.open("product", msg, arg)
        return
    await _ask_merge_search(ctx, product)


async def _ask_merge_search(ctx: CatalogContext, product: products.Product) -> None:
    state = {
        **focus_state("product", record=product.id),
        "field": "prod_merge_search",
        "target": ["product", product.id],
    }
    await ask_at(ctx, "prod_merge_search", state)
    await show(ctx, "CA-173", [back_row(ctx)], record=product.name)


@step("prod_merge_search", "merge")
async def _typed_merge_search(ctx: CatalogContext, msg: InboundMessage, text: str) -> None:
    product = await _editable(ctx, _record(ctx))
    if product is None:
        await ctx.open("product", msg, str(_record(ctx)))
        return
    if len(text) < _SEARCH_MIN:
        await _ask_merge_search(ctx, product)
        return
    await _show_matches(ctx, product, text, page=0)


@screen("prodfound", "merge")
async def _more_matches(ctx: CatalogContext, msg: InboundMessage, arg: str) -> None:
    product = await _editable(ctx, _record(ctx))
    text = _searched_for(ctx)
    number = arg.rpartition("_")[2]
    if product is None or text is None:
        await ctx.open("products", msg)
        return
    await _show_matches(ctx, product, text, page=page_number(number))


async def _show_matches(ctx: CatalogContext, product: products.Product, text: str, *, page: int) -> None:
    """List a page of the other products that match ``text``."""
    start = page * _MERGE_ROWS
    # One more than the pages up to this one, and room for the card's product, which is left out.
    hits = await catalog_search.search(
        ctx.conn, text, kinds=_PRODUCT_HITS, offset=0, limit=start + _MERGE_ROWS + 2
    )
    others = [hit for hit in hits if hit.id != product.id][start:]
    state = {
        **focus_state("product", page=page, record=product.id, draft={"text": text}),
        "field": "prod_merge_search",
        "target": ["product", product.id],
    }
    await ask_at(ctx, "prod_merge_search", state)
    to_card = back(ctx, ids.button_id("product", record=product.id))
    if not others:
        await show(ctx, "CA-103", [to_card], record=product.name)
        return
    shown = others[:_MERGE_ROWS]
    rows = [button(ids.button_id("prodother", record=hit.id), hit.title) for hit in shown]
    if len(others) > _MERGE_ROWS:
        rows.append(button(ids.button_id("prodfound", "page", page + 1), ctx.texts[texts_es.MORE]))
    lines = numbered([_short(hit.title) for hit in shown])
    await show(ctx, "CA-174", [*rows, to_card], record=product.name, lines=lines)


@screen("prodother", "merge")
async def _picked_other(ctx: CatalogContext, msg: InboundMessage, arg: str) -> None:
    kept = await _editable(ctx, _record(ctx))
    other = await _editable(ctx, int(arg) if arg.isdecimal() else None)
    if kept is None or other is None or kept.id == other.id or _searched_for(ctx) is None:
        await ctx.open("products", msg)
        return
    await _ask_to_merge(ctx, kept, other)


@screen("prodclash", "merge")
async def _clash_merge(ctx: CatalogContext, msg: InboundMessage, arg: str) -> None:
    product = await _editable(ctx, _record(ctx))
    holder = await _editable(ctx, int(arg) if arg.isdecimal() else None)
    # An old "Unir" button merges nothing once the rename question is over or offers another holder.
    if (
        ctx.focus is None
        or ctx.focus.step != "prod_rename"
        or product is None
        or holder is None
        or product.id == holder.id
        or arg != str(_clashing(ctx))
    ):
        await ctx.open("products", msg)
        return
    # A hidden holder would hide the merged product, so the card's product is kept.
    kept, other = (product, holder) if holder.hidden_at is not None else (holder, product)
    await _ask_to_merge(ctx, kept, other)


async def _ask_to_merge(ctx: CatalogContext, kept: products.Product, other: products.Product) -> None:
    state = focus_state("product", record=kept.id, draft={"other": other.id})
    await ctx.set_focus("prod_merge_confirm", state)
    rows = [
        button(ids.button_id("produnite", record=other.id), ctx.texts[texts_es.MERGE]),
        button(ids.button_id("product", record=kept.id), ctx.texts[texts_es.CANCEL]),
    ]
    count = await prices.count_prices(ctx.conn, other.id)
    await show(ctx, "CA-015", rows, record=kept.name, kept=kept.name, prices=count)


@step("prod_merge_confirm", "merge")
async def _typed_on_confirm(ctx: CatalogContext, msg: InboundMessage, _text: str) -> None:
    kept = await _editable(ctx, _record(ctx))
    other = await _editable(ctx, _confirming(ctx))
    if kept is None or other is None:
        await ctx.open("products", msg)
        return
    await _ask_to_merge(ctx, kept, other)


@screen("produnite", "merge")
async def _unite(ctx: CatalogContext, msg: InboundMessage, arg: str) -> None:
    kept = await _editable(ctx, _record(ctx))
    other_id = _confirming(ctx)
    other = await _editable(ctx, other_id)
    # An old "Unir" button merges nothing: only the pair on screen does.
    if kept is None or other is None or arg != str(other_id):
        await ctx.open("products", msg)
        return
    await products.merge_products(ctx.conn, kept.id, other.id, actor=ctx.person, now=ctx.now)
    await show(ctx, "CA-021", record=kept.name, kept=kept.name)
    await ctx.open("product", msg, str(kept.id))


async def _standing_for(ctx: CatalogContext, product_id: int | None) -> products.Product | None:
    """Return the product ``product_id`` stands for now, following its merges."""
    return None if product_id is None else await products.live_product(ctx.conn, product_id)


async def _editable(ctx: CatalogContext, product_id: int | None) -> products.Product | None:
    """Return the product if it can still be changed: it exists and was not merged away."""
    product = None if product_id is None else await products.get_product(ctx.conn, product_id)
    return None if product is None or product.merged_into is not None else product


def _record(ctx: CatalogContext) -> int | None:
    """Return the id of the product the person is on, if they are on one."""
    if ctx.focus is None or ctx.focus.state.get("screen") != "product":
        return None
    record = ctx.focus.state.get("record")
    return record if isinstance(record, int) else None


def _searched_for(ctx: CatalogContext) -> str | None:
    """Return what the person is searching for to merge with."""
    if ctx.focus is None or ctx.focus.step != "prod_merge_search":
        return None
    text: str | None = ctx.focus.state["draft"].get("text")
    return text


def _clashing(ctx: CatalogContext) -> int | None:
    """Return the product the refusal offered to merge with."""
    if ctx.focus is None or ctx.focus.step != "prod_rename":
        return None
    clash: int | None = ctx.focus.state["draft"].get("clash")
    return clash


def _confirming(ctx: CatalogContext) -> int | None:
    """Return the product the person is being asked to merge in."""
    if ctx.focus is None or ctx.focus.step != "prod_merge_confirm":
        return None
    other: int | None = ctx.focus.state["draft"].get("other")
    return other


def _heading(draft: dict[str, Any]) -> str | None:
    """Return the edited product's name to head a question with; a new one has none yet."""
    return draft["name"] if "product_id" in draft else None


def _short(text: str) -> str:
    """Return ``text`` cut to what a card or a list line shows of a name."""
    return text if len(text) <= _CARD_NAME_MAX else text[: _CARD_NAME_MAX - 1] + "…"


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


def _draft_at(ctx: CatalogContext, focus_step: str, key: str | None = None) -> dict[str, Any] | None:
    """Return the draft only at ``focus_step``: an old button from another question changes nothing."""
    if ctx.focus is None or ctx.focus.step != focus_step:
        return None
    return _draft(ctx, key)


def _draft(ctx: CatalogContext, key: str | None = None) -> dict[str, Any] | None:
    """Return the new product's draft if the focus still holds one, with ``key`` when given."""
    if ctx.focus is None or ctx.focus.state.get("screen") != _SCREEN:
        return None
    draft = ctx.focus.state.get("draft")
    if not isinstance(draft, dict) or (key is not None and key not in draft):
        return None
    return draft
