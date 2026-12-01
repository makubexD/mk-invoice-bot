"""A product's "Otros nombres": the products merged into it, and separating one again (R-C16)."""

from __future__ import annotations

from typing import Final

from invoicebot.channels.base import InboundMessage
from invoicebot.modules.catalog import ids, products, texts_es
from invoicebot.modules.catalog.format import numbered
from invoicebot.modules.catalog.handler import CatalogContext, focus_state, screen, step
from invoicebot.modules.catalog.normalize import normalize
from invoicebot.modules.catalog.view import back, button, clip, show

#: With "Más" and "Volver" a page fills the list's 10 rows (R-C22).
_PAGE_ROWS: Final = 8
#: The step while "¿Separo …?" is on screen; only then does "Separar" separate.
_CONFIRM: Final = "prod_separate"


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
    """Show a page of what was merged into a product: ``<product>``, or ``p<page>_<product>``."""
    first, _, number = arg.rpartition("_")
    product = await _unmerged(ctx, int(number) if number.isdecimal() else None)
    if product is None:
        await ctx.open("product", msg, number)
        return
    # Typing here goes back to the card.
    await ctx.set_focus("prod_card", focus_state("product", record=product.id))
    to_card = back(ids.button_id("product", record=product.id))
    members = await products.merged_members(ctx.conn, product.id)
    if not members:
        await show(ctx, "CA-230", [to_card], record=product.name)
        return
    page = int(first[1:]) if first[1:].isdecimal() else 0
    if page * _PAGE_ROWS >= len(members):
        page = 0
    shown = members[page * _PAGE_ROWS : (page + 1) * _PAGE_ROWS]
    rows = [button(ids.button_id("prodpart", record=member.id), member.name) for member in shown]
    if len(members) > _PAGE_ROWS:
        # "Más" goes round, back to the first page after the last.
        rows.append(button(ids.button_id("prodnames", f"p{page + 1}", product.id), texts_es.MORE))
    rows.append(to_card)
    # A row cuts a long name, so the message writes each one out.
    lines = numbered([texts_es.PIECES["merged_product"].format(name=clip(m.name)) for m in shown])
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
        button(ids.button_id("prodsep", record=member.id), texts_es.SEPARATE),
        button(ids.button_id("product", record=kept.id), texts_es.CANCEL),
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
    await products.unmerge_product(ctx.conn, member.id, name_key, actor=ctx.person, now=ctx.now)
    await show(ctx, "CA-233", record=kept.name, member=clip(member.name))
    await ctx.open("product", msg, str(kept.id))


@step(_CONFIRM, "merge")
async def _typed_on_confirm(ctx: CatalogContext, msg: InboundMessage, _text: str) -> None:
    if ctx.focus is not None:
        await _ask_to_separate(ctx, msg, str(ctx.focus.state["draft"]["member"]))
