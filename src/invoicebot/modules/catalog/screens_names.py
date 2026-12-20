"""A product's "Otros nombres": the products merged into it and its other names (R-C16).

A merged product can be separated again; a name can be removed or made into its own product.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Final

from invoicebot.channels.base import InboundMessage
from invoicebot.modules.catalog import ids, products, texts_es
from invoicebot.modules.catalog.back import REASK, ask_at, back_row
from invoicebot.modules.catalog.format import numbered
from invoicebot.modules.catalog.handler import CatalogContext, focus_state, screen, step
from invoicebot.modules.catalog.normalize import normalize
from invoicebot.modules.catalog.rights import require
from invoicebot.modules.catalog.view import back, button, clip, show

#: With "Más" and "Volver" a page fills the list's 10 rows (R-C22).
_PAGE_ROWS: Final = 8
#: A line of the list is cut here, so a full page stays under the channels' 1024 characters.
_NAME_SHOWN: Final = 60
#: The step while "¿Separo …?" is on screen; only then does "Separar" separate.
_CONFIRM: Final = "prod_separate"
#: The step while a name's choices are on screen; only then do they act.
_CHOOSING: Final = "prod_alias"


async def _unmerged(ctx: CatalogContext, product_id: int | None) -> products.Product | None:
    """Return the product if it exists and was not merged away."""
    product = None if product_id is None else await products.get_product(ctx.conn, product_id)
    return None if product is None or product.merged_into is not None else product


def _on_product(ctx: CatalogContext) -> int | None:
    """Return the id of the product the person is on, if they are on one."""
    focus = ctx.focus
    if focus is None or focus.state.get("screen") != "product":
        return None
    record = focus.state.get("record")
    return record if isinstance(record, int) else None


@screen("prodnames", "merge")
async def _names(ctx: CatalogContext, msg: InboundMessage, arg: str) -> None:
    """Show a page of a product's other names: ``<product>``, or ``p<page>_<product>``."""
    first, _, number = arg.rpartition("_")
    product = await _unmerged(ctx, int(number) if number.isdecimal() else None)
    if product is None:
        await ctx.open("product", msg, number)
        return
    await _show_names(ctx, product, int(first[1:]) if first[1:].isdecimal() else 0)


def _name_key(ctx: CatalogContext, product: products.Product) -> str:
    return normalize(product.name, ctx.catalog.dictionary).key


async def _entries(ctx: CatalogContext, product: products.Product) -> list[tuple[str, str, str]]:
    """Return ``(button id, name, where it came from)``: merged products, then removable names."""
    merged = [
        (ids.button_id("prodpart", record=member.id), member.name, ctx.texts[texts_es.ALIAS_SOURCES["merge"]])
        for member in await products.merged_members(ctx.conn, product.id)
    ]
    removable = await products.removable_aliases(ctx.conn, product.id, _name_key(ctx, product))
    return merged + [
        (
            ids.button_id("prodalias", str(product.id), a.id),
            a.raw,
            ctx.texts[texts_es.ALIAS_SOURCES[a.source]],
        )
        for a in removable
    ]


async def _show_names(ctx: CatalogContext, product: products.Product, page: int = 0) -> None:
    # Typing here goes back to the card.
    await ctx.set_focus("prod_card", focus_state("product", record=product.id))
    to_card = back(ctx, ids.button_id("product", record=product.id))
    entries = await _entries(ctx, product)
    if not entries:
        await show(ctx, "CA-230", [to_card], record=product.name)
        return
    if page * _PAGE_ROWS >= len(entries):
        page = 0
    shown = entries[page * _PAGE_ROWS : (page + 1) * _PAGE_ROWS]
    rows = [button(pressed, name) for pressed, name, _ in shown]
    if len(entries) > _PAGE_ROWS:
        # "Más" goes round, back to the first page after the last.
        rows.append(button(ids.button_id("prodnames", f"p{page + 1}", product.id), ctx.texts[texts_es.MORE]))
    rows.append(to_card)
    # A row cuts a long name, so the message writes each one out.
    lines = numbered(
        [texts_es.FORMATS["other_name"].format(name=_cut(name), source=source) for _, name, source in shown]
    )
    await show(ctx, "CA-231", rows, record=product.name, lines=lines)


async def _pressed_member(
    ctx: CatalogContext, msg: InboundMessage, arg: str
) -> tuple[products.Product, products.Product] | None:
    """Return the member ``arg`` and the product it is merged into; else show a card and return None."""
    member = await products.get_product(ctx.conn, int(arg)) if arg.isdecimal() else None
    kept = None if member is None else await _unmerged(ctx, member.merged_into)
    if member is None or kept is None:
        # Separated, or merged further, since the button was sent.
        standing = _on_product(ctx)
        await ctx.open("product", msg, arg if standing is None else str(standing))
        return None
    return member, kept


@screen("prodpart", "merge")
async def _ask_to_separate(ctx: CatalogContext, msg: InboundMessage, arg: str) -> None:
    pressed = await _pressed_member(ctx, msg, arg)
    if pressed is not None:
        await _confirm(ctx, *pressed)


async def _confirm(ctx: CatalogContext, member: products.Product, kept: products.Product) -> None:
    state = focus_state("product", record=kept.id, draft={"member": member.id})
    await ctx.set_focus(_CONFIRM, state)
    rows = [
        button(ids.button_id("prodsep", record=member.id), ctx.texts[texts_es.SEPARATE]),
        button(ids.button_id("product", record=kept.id), ctx.texts[texts_es.CANCEL]),
    ]
    await show(ctx, "CA-232", rows, record=kept.name, member=clip(member.name), kept=clip(kept.name))


@screen("prodsep", "merge")
async def _separate(ctx: CatalogContext, msg: InboundMessage, arg: str) -> None:
    pressed = await _pressed_member(ctx, msg, arg)
    if pressed is None:
        return
    member, kept = pressed
    focus = ctx.focus
    if focus is None or focus.step != _CONFIRM or focus.state["draft"]["member"] != member.id:
        # An old "Separar" asks again.
        await _confirm(ctx, member, kept)
        return
    name_key = normalize(kept.name, ctx.catalog.dictionary).key
    try:
        await products.unmerge_product(ctx.conn, member.id, name_key, actor=ctx.person, now=ctx.now)
    except (LookupError, ValueError):
        # Separated, or merged further, from another chat at the same moment.
        await ctx.open("product", msg, str(kept.id))
        return
    await show(ctx, "CA-233", record=kept.name, member=clip(member.name))
    await ctx.open("product", msg, str(kept.id))


@step(_CONFIRM, "merge")
async def _typed_on_confirm(ctx: CatalogContext, msg: InboundMessage, _text: str) -> None:
    if ctx.focus is not None:
        await _ask_to_separate(ctx, msg, str(ctx.focus.state["draft"]["member"]))


def _cut(name: str) -> str:
    return name if len(name) <= _NAME_SHOWN else name[: _NAME_SHOWN - 1] + "…"


async def _pressed_name(
    ctx: CatalogContext, msg: InboundMessage, arg: str
) -> tuple[products.Product, products.Alias] | None:
    """Return the product and name of ``<product>_<alias>``; else show what is left and return None."""
    product_id, _, number = arg.partition("_")
    product = await _unmerged(ctx, int(product_id) if product_id.isdecimal() else None)
    if product is None:
        await ctx.open("product", msg, product_id)
        return None
    removable = await products.removable_aliases(ctx.conn, product.id, _name_key(ctx, product))
    alias = next((alias for alias in removable if str(alias.id) == number), None)
    if alias is None:
        # Removed since the button was sent.
        await _show_names(ctx, product)
        return None
    return product, alias


async def _offer(ctx: CatalogContext, product: products.Product, alias: products.Alias) -> None:
    """Offer what to do with a name (CA-234), with "Volver" to the names list (R-C16, R-K46)."""
    state = {
        **focus_state("product", record=product.id, draft={"alias": alias.id}),
        "field": _CHOOSING,
        "target": ["prodnames", product.id],
    }
    await ask_at(ctx, _CHOOSING, state)
    pair = str(product.id)
    rows = [
        button(ids.button_id("aliassplit", pair, alias.id), ctx.texts[texts_es.MAKE_PRODUCT]),
        button(ids.button_id("aliasdel", pair, alias.id), ctx.texts[texts_es.REMOVE]),
        button(ids.button_id("product", record=product.id), ctx.texts[texts_es.CANCEL]),
        back_row(ctx),
    ]
    source = ctx.texts[texts_es.ALIAS_SOURCES[alias.source]]
    await show(ctx, "CA-234", rows, record=product.name, name=clip(alias.raw), source=source)


async def _reask_choice(ctx: CatalogContext, msg: InboundMessage, state: dict[str, Any]) -> None:
    """Offer what to do with a name again for "Volver" (R-K46)."""
    require(ctx.areas, "merge")
    draft = state.get("draft")
    if state.get("screen") != "product" or not isinstance(draft, Mapping) or "alias" not in draft:
        await ctx.open("products", msg)
        return
    record = state.get("record")
    product = await _unmerged(ctx, record if isinstance(record, int) else None)
    if product is None:
        await ctx.open("products", msg)
        return
    removable = await products.removable_aliases(ctx.conn, product.id, _name_key(ctx, product))
    alias = next((alias for alias in removable if alias.id == draft["alias"]), None)
    if alias is None:
        await _show_names(ctx, product)
        return
    await _offer(ctx, product, alias)


REASK[_CHOOSING] = _reask_choice


@screen("prodalias", "merge")
async def _name_choices(ctx: CatalogContext, msg: InboundMessage, arg: str) -> None:
    pressed = await _pressed_name(ctx, msg, arg)
    if pressed is not None:
        await _offer(ctx, *pressed)


async def _chosen_name(
    ctx: CatalogContext, msg: InboundMessage, arg: str
) -> tuple[products.Product, products.Alias] | None:
    """Return the name only when its choices are on screen; an older button offers them again."""
    pressed = await _pressed_name(ctx, msg, arg)
    if pressed is None:
        return None
    product, alias = pressed
    focus = ctx.focus
    asked = None if focus is None or focus.step != _CHOOSING else focus.state
    if asked is None or (asked["record"], asked["draft"]["alias"]) != (product.id, alias.id):
        await _offer(ctx, product, alias)
        return None
    return pressed


@screen("aliasdel", "merge")
async def _remove_name(ctx: CatalogContext, msg: InboundMessage, arg: str) -> None:
    chosen = await _chosen_name(ctx, msg, arg)
    if chosen is None:
        return
    product, alias = chosen
    key = _name_key(ctx, product)
    try:
        await products.remove_alias(ctx.conn, product.id, alias.id, key, actor=ctx.person, now=ctx.now)
    except (LookupError, ValueError):
        # Removed, or its product merged, from another chat at the same moment.
        await ctx.open("product", msg, str(product.id))
        return
    await show(ctx, "CA-235", record=product.name, name=clip(alias.raw))
    await ctx.open("product", msg, str(product.id))


@screen("aliassplit", "merge")
async def _make_product(ctx: CatalogContext, msg: InboundMessage, arg: str) -> None:
    chosen = await _chosen_name(ctx, msg, arg)
    if chosen is None:
        return
    product, alias = chosen
    key = _name_key(ctx, product)
    try:
        added = await products.split_alias(ctx.conn, product.id, alias.id, key, actor=ctx.person, now=ctx.now)
    except (LookupError, ValueError):
        # Removed, or its product merged, from another chat at the same moment.
        await ctx.open("product", msg, str(product.id))
        return
    await show(ctx, "CA-236", record=product.name, name=clip(added.name))
    await ctx.open("product", msg, str(product.id))


@step(_CHOOSING, "merge")
async def _typed_on_choices(ctx: CatalogContext, msg: InboundMessage, _text: str) -> None:
    focus = ctx.focus
    if focus is not None:
        await _name_choices(ctx, msg, f"{focus.state['record']}_{focus.state['draft']['alias']}")
