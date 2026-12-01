"""The category screens: the list by group, adding, renaming, moving and hiding (R-C11)."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Final

from psycopg.errors import UniqueViolation

from invoicebot.channels.base import Button, InboundMessage
from invoicebot.modules.catalog import ids, parties, texts_es
from invoicebot.modules.catalog.handler import CatalogContext, focus_state, screen, step
from invoicebot.modules.catalog.rights import require
from invoicebot.modules.catalog.view import back, button, clip, show

_SCREEN: Final = "categories"
#: With "Más" and "Volver" a page of categories fills the list's 10 rows.
_CATEGORY_ROWS: Final = 8
#: WhatsApp's and Telegram's list cap; no screen adds a group, so every one fits.
_GROUP_ROWS: Final = 10
_NAME_MAX_CHARS: Final = 80
# shortcut: a longer list is cut, so the message stays under 1024 characters.
_LIST_MAX_CHARS: Final = 900
#: What can be done to a chosen category.
_ACTIONS: Final = ("rename", "move", "hide")


@screen(_SCREEN)
async def _categories(ctx: CatalogContext, _msg: InboundMessage, _arg: str) -> None:
    require(ctx.areas, "categories")
    await _show_categories(ctx)


@screen("category")
async def _category_hit(ctx: CatalogContext, msg: InboundMessage, _arg: str) -> None:
    """Open the categories screen from a search hit."""
    await _categories(ctx, msg, "")


async def _show_categories(ctx: CatalogContext) -> None:
    """Show every group with its categories, and what can be done with them."""
    rows = [
        button(ids.button_id("catnew"), texts_es.NEW_CATEGORY),
        button(ids.button_id("catact", "rename"), texts_es.RENAME_CATEGORY),
        button(ids.button_id("catact", "move"), texts_es.MOVE_CATEGORY),
        button(ids.button_id("catact", "hide"), texts_es.HIDE_CATEGORY),
        back(ids.HOME_BUTTON),
    ]
    await ctx.set_focus(_SCREEN, focus_state(_SCREEN))
    await _show(ctx, "CA-190", rows, lines=await _group_lines(ctx))


async def _group_lines(ctx: CatalogContext) -> str:
    """Return one line per group: the catalog's with their product counts, then the expenses ones."""
    counts = await parties.product_counts(ctx.conn)
    lines = []
    for purpose in ("catalog", "expenses"):
        categories = await parties.categories(ctx.conn, purpose=purpose)
        for group in await parties.groups(ctx.conn, purpose):
            of_group = [category for category in categories if category.group_id == group.id]
            if purpose == "catalog":
                names = [
                    texts_es.PIECES["category_count"].format(
                        name=category.name, count=counts.get(category.id, 0)
                    )
                    for category in of_group
                ]
                title = group.name
            else:
                names = [category.name for category in of_group]
                title = texts_es.PIECES["expenses_group"].format(group=group.name)
            listed = ", ".join(names) or texts_es.PIECES["empty"]
            lines.append(f"{title}: {listed}")
    text = "\n".join(lines)
    return text if len(text) <= _LIST_MAX_CHARS else text[: _LIST_MAX_CHARS - 1] + "…"


# --- A new category ----------------------------------------------------------------------


@screen("catnew")
async def _new_category(ctx: CatalogContext, _msg: InboundMessage, _arg: str) -> None:
    require(ctx.areas, "categories")
    await _ask_group(ctx, {"action": "new"})


async def _ask_group(ctx: CatalogContext, draft: dict[str, Any]) -> None:
    """Ask the group of a new category, or where a chosen one moves to."""
    focus_step = "cat_group" if draft["action"] == "new" else "cat_move"
    await ctx.set_focus(focus_step, focus_state(_SCREEN, draft=draft))
    groups = await parties.groups(ctx.conn, "catalog")
    # The action is in the id, so an old list can't act for the one on screen.
    rows = [
        button(ids.button_id("catgroup", draft["action"], group.id), group.name)
        for group in groups[:_GROUP_ROWS]
    ]
    await _show(ctx, "CA-191", rows)


@screen("catgroup")
async def _group_press(ctx: CatalogContext, _msg: InboundMessage, arg: str) -> None:
    require(ctx.areas, "categories")
    draft = _draft(ctx, "cat_group", "cat_move")
    if draft is None:
        await _show_categories(ctx)
        return
    action, _, number = arg.rpartition("_")
    available = await parties.groups(ctx.conn, "catalog")
    chosen = next((group for group in available if str(group.id) == number), None)
    if chosen is None or action != draft["action"]:
        await _ask_group(ctx, draft)
        return
    if draft["action"] == "new":
        await _ask_name(ctx, "cat_name", "CA-131", {**draft, "group_id": chosen.id})
        return
    await _move(ctx, draft, chosen)


@step("cat_group")
@step("cat_move")
async def _typed_on_groups(ctx: CatalogContext, _msg: InboundMessage, _text: str) -> None:
    require(ctx.areas, "categories")
    draft = _draft(ctx, "cat_group", "cat_move")
    if draft is not None:
        await _ask_group(ctx, draft)


async def _ask_name(ctx: CatalogContext, focus_step: str, text_id: str, draft: dict[str, Any]) -> None:
    await ctx.set_focus(focus_step, focus_state(_SCREEN, draft=draft))
    await _show(ctx, text_id)


@step("cat_name")
async def _typed_new_name(ctx: CatalogContext, _msg: InboundMessage, text: str) -> None:
    require(ctx.areas, "categories")
    draft = _draft(ctx, "cat_name")
    if draft is None:
        await _show_categories(ctx)
        return
    if not 1 <= len(text) <= _NAME_MAX_CHARS:
        await _ask_name(ctx, "cat_name", "CA-131", draft)
        return
    group = next((group for group in await parties.groups(ctx.conn) if group.id == draft["group_id"]), None)
    if group is None:
        await _show_categories(ctx)
        return
    try:
        # A savepoint, so a taken name leaves the message's transaction usable.
        async with ctx.conn.transaction():
            await parties.add_category(ctx.conn, group.id, text, actor=ctx.person, now=ctx.now)
    except UniqueViolation:
        await _name_taken(ctx, text, group.name)
        return
    await _show(ctx, "CA-192", name=clip(text), group=clip(group.name))
    await _show_categories(ctx)


async def _name_taken(ctx: CatalogContext, name: str, group: str) -> None:
    """Say the group already has the name; the focus stays, so another can be typed or chosen."""
    await _show(ctx, "CA-193", [back(ids.button_id(_SCREEN))], name=clip(name), group=clip(group))


# --- Renaming, moving and hiding ---------------------------------------------------------


@screen("catact")
async def _action_press(ctx: CatalogContext, _msg: InboundMessage, arg: str) -> None:
    require(ctx.areas, "categories")
    if arg not in _ACTIONS:
        await _show_categories(ctx)
        return
    await _ask_which(ctx, {"action": arg}, page=0)


async def _ask_which(ctx: CatalogContext, draft: dict[str, Any], *, page: int) -> None:
    """Ask which category the chosen action is for."""
    available = await _all_categories(ctx)
    if not available:
        await _show_categories(ctx)
        return
    if page * _CATEGORY_ROWS >= len(available):
        page = 0
    await ctx.set_focus("cat_pick", focus_state(_SCREEN, page=page, draft=draft))
    shown = available[page * _CATEGORY_ROWS : (page + 1) * _CATEGORY_ROWS]
    # As in _ask_group: without the action, an old "rename" row would hide while hiding is asked.
    rows = [
        button(ids.button_id("catpick", draft["action"], category.id), category.name) for category in shown
    ]
    if len(available) > _CATEGORY_ROWS:
        # "Más" goes round, back to the first page after the last.
        rows.append(button(ids.button_id("catpick", "page", page + 1), texts_es.MORE))
    rows.append(back(ids.button_id(_SCREEN)))
    await _show(ctx, "CA-194", rows)


@screen("catpick")
async def _category_press(ctx: CatalogContext, _msg: InboundMessage, arg: str) -> None:
    require(ctx.areas, "categories")
    draft = _draft(ctx, "cat_pick")
    if draft is None or ctx.focus is None:
        await _show_categories(ctx)
        return
    action, _, number = arg.rpartition("_")
    if action == "page" and number.isdecimal():
        await _ask_which(ctx, draft, page=int(number))
        return
    chosen = next((category for category in await _all_categories(ctx) if str(category.id) == number), None)
    if chosen is None or action != draft["action"]:
        await _ask_which(ctx, draft, page=ctx.focus.state["page"])
        return
    draft = {**draft, "category_id": chosen.id, "name": chosen.name}
    if draft["action"] == "rename":
        await _ask_name(ctx, "cat_rename", "CA-171", draft)
    elif draft["action"] == "move":
        await _ask_group(ctx, draft)
    else:
        await parties.hide_category(ctx.conn, chosen.id, True, actor=ctx.person, now=ctx.now)
        await _saved(ctx)


@step("cat_pick")
async def _typed_on_pick(ctx: CatalogContext, _msg: InboundMessage, _text: str) -> None:
    require(ctx.areas, "categories")
    draft = _draft(ctx, "cat_pick")
    if draft is not None and ctx.focus is not None:
        await _ask_which(ctx, draft, page=ctx.focus.state["page"])


@step("cat_rename")
async def _typed_rename(ctx: CatalogContext, _msg: InboundMessage, text: str) -> None:
    require(ctx.areas, "categories")
    draft = _draft(ctx, "cat_rename")
    category = None
    if draft is not None:
        wanted = draft["category_id"]
        category = next((c for c in await _all_categories(ctx) if c.id == wanted), None)
    if draft is None or category is None:
        await _show_categories(ctx)
        return
    if not 1 <= len(text) <= _NAME_MAX_CHARS:
        await _ask_name(ctx, "cat_rename", "CA-171", draft)
        return
    try:
        async with ctx.conn.transaction():
            await parties.rename_category(ctx.conn, category.id, text, actor=ctx.person, now=ctx.now)
    except UniqueViolation:
        await _name_taken(ctx, text, category.group_name)
        return
    await _saved(ctx)


async def _move(ctx: CatalogContext, draft: dict[str, Any], group: parties.Group) -> None:
    try:
        async with ctx.conn.transaction():
            await parties.move_category(
                ctx.conn, draft["category_id"], group.id, actor=ctx.person, now=ctx.now
            )
    except UniqueViolation:
        await _name_taken(ctx, draft["name"], group.name)
        return
    await _saved(ctx)


async def _saved(ctx: CatalogContext) -> None:
    await _show(ctx, "CA-121")
    await _show_categories(ctx)


# --- Helpers -----------------------------------------------------------------------------


async def _show(ctx: CatalogContext, text_id: str, rows: Sequence[Button] = (), **values: object) -> None:
    await show(ctx, text_id, rows, record=texts_es.CATEGORIES, **values)


async def _all_categories(ctx: CatalogContext) -> list[parties.Category]:
    """Return the categories the catalog manages: the visible ones of its own groups (R-C11)."""
    return await parties.categories(ctx.conn)


def _draft(ctx: CatalogContext, *steps: str) -> dict[str, Any] | None:
    """Return the draft if the person is still on one of ``steps``."""
    if ctx.focus is None or ctx.focus.step not in steps:
        return None
    draft: dict[str, Any] = ctx.focus.state["draft"]
    return draft
