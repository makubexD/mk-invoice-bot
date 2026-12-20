"""The category screens: the list by group, adding, renaming, moving, hiding and showing again (R-C11)."""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from typing import Any, Final

from psycopg.errors import UniqueViolation

from invoicebot.channels.base import Button, InboundMessage
from invoicebot.modules.catalog import ids, parties, texts_es
from invoicebot.modules.catalog.back import REASK, ask_at, back_row
from invoicebot.modules.catalog.choices import choice_id, choice_of, stamped
from invoicebot.modules.catalog.format import row_title
from invoicebot.modules.catalog.handler import CatalogContext, focus_state, screen, step
from invoicebot.modules.catalog.rights import require
from invoicebot.modules.catalog.view import back, button, clip, show

_SCREEN: Final = "categories"
#: With "Más" and "Volver" a page of categories fills the list's 10 rows.
_CATEGORY_ROWS: Final = 8
#: WhatsApp's and Telegram's list cap; with "Volver" a page of groups fills it with at most 9.
_GROUP_ROWS: Final = 10
_NAME_MAX_CHARS: Final = 80
#: A block of the list; with the heading it stays under the 1024 characters a text with buttons takes.
_LIST_MAX_CHARS: Final = 900
#: What can be done to a chosen category.
_ACTIONS: Final = ("rename", "move", "hide")
#: The step while "¿Oculto …?" is on screen; only then does "Ocultar" hide.
_CONFIRM: Final = "cat_confirm"


@screen(_SCREEN, "categories")
async def _categories(ctx: CatalogContext, _msg: InboundMessage, _arg: str) -> None:
    await _show_categories(ctx)


@screen("category", "categories")
async def _category_hit(ctx: CatalogContext, msg: InboundMessage, _arg: str) -> None:
    """Open the categories screen from a search hit."""
    await _categories(ctx, msg, "")


async def _show_categories(ctx: CatalogContext) -> None:
    """Show every group with its categories, and what can be done with them."""
    rows = [
        button(ids.button_id("catnew"), ctx.texts[texts_es.NEW_CATEGORY]),
        button(ids.button_id("catact", "rename"), ctx.texts[texts_es.RENAME_CATEGORY]),
        button(ids.button_id("catact", "move"), ctx.texts[texts_es.MOVE_CATEGORY]),
        button(ids.button_id("catact", "hide"), ctx.texts[texts_es.HIDE_CATEGORY]),
        button(ids.button_id("cathidden"), ctx.texts[texts_es.HIDDEN_CATEGORIES]),
        back(ctx, ids.HOME_BUTTON),
    ]
    await ctx.set_focus(_SCREEN, focus_state(_SCREEN))
    *first, last = await _group_lines(ctx)
    for block in first:
        await _show(ctx, "CA-190", lines=block)
    await _show(ctx, "CA-190", rows, lines=last)


async def _group_lines(ctx: CatalogContext) -> list[str]:
    """Return the groups' lines in blocks of whole lines: the catalog's with product counts, then expenses."""
    counts = await parties.product_counts(ctx.conn)
    pieces: list[str] = []
    for purpose in ("catalog", "expenses"):
        categories = await parties.categories(ctx.conn, purpose=purpose)
        for group in await parties.groups(ctx.conn, purpose):
            of_group = [category for category in categories if category.group_id == group.id]
            if purpose == "catalog":
                names = [
                    texts_es.FORMATS["category_count"].format(
                        name=category.name, count=counts.get(category.id, 0)
                    )
                    for category in of_group
                ]
                title = group.name
            else:
                names = [category.name for category in of_group]
                title = ctx.texts[texts_es.PIECES["expenses_group"]].format(group=group.name)
            pieces.extend(_group_pieces(title, names))
    return _blocks(pieces) or [""]


def _group_pieces(title: str, names: list[str]) -> list[str]:
    """Return a group's line, or, when it is too long, its lines each starting with the title.

    A line is only broken between two names.
    """
    line = f"{title}: {', '.join(names) or texts_es.FORMATS['empty']}"
    if len(line) <= _LIST_MAX_CHARS:
        return [line]
    pieces: list[str] = []
    current: list[str] = []
    for name in names:
        if current and len(f"{title}: {', '.join([*current, name])}") > _LIST_MAX_CHARS:
            pieces.append(f"{title}: {', '.join(current)}")
            current = []
        current.append(name)
    return [*pieces, f"{title}: {', '.join(current)}"]


def _blocks(pieces: list[str]) -> list[str]:
    """Join whole ``pieces`` into blocks of at most ``_LIST_MAX_CHARS`` characters."""
    blocks: list[str] = []
    for piece in pieces:
        if blocks and len(blocks[-1]) + 1 + len(piece) <= _LIST_MAX_CHARS:
            blocks[-1] += "\n" + piece
        else:
            blocks.append(piece)
    return blocks


# --- A new category ----------------------------------------------------------------------


@screen("catnew", "categories")
async def _new_category(ctx: CatalogContext, _msg: InboundMessage, _arg: str) -> None:
    await _ask_group(ctx, {"action": "new"})


async def _ask_group(ctx: CatalogContext, draft: dict[str, Any]) -> None:
    """Ask the group of a new category, or where a chosen one moves to."""
    focus_step = "cat_group" if draft["action"] == "new" else "cat_move"
    draft = stamped(draft)
    target = ["categories", ""] if focus_step == "cat_group" else ["catact", "move"]
    state = {**focus_state(_SCREEN, draft=draft), "field": focus_step, "target": target}
    await ask_at(ctx, focus_step, state)
    groups = await parties.groups(ctx.conn, "catalog")
    # The action and the token are in the id, so an old list can't act for the one on screen.
    rows = [
        button(choice_id("catgroup", f"{draft['action']}{group.id}", draft), group.name)
        for group in groups[: _GROUP_ROWS - 1]
    ]
    rows.append(back_row(ctx))
    await _show(ctx, "CA-191", rows, record=draft.get("picked"))


@screen("catgroup", "categories")
async def _group_press(ctx: CatalogContext, _msg: InboundMessage, arg: str) -> None:
    draft = _draft(ctx, "cat_group", "cat_move")
    if draft is None:
        await _show_categories(ctx)
        return
    choice = choice_of(arg, draft) or ""
    number = choice.removeprefix(draft["action"])
    available = await parties.groups(ctx.conn, "catalog")
    chosen = next((group for group in available if str(group.id) == number), None)
    if chosen is None or not choice.startswith(draft["action"]):
        await _ask_group(ctx, draft)
        return
    if draft["action"] == "new":
        await _ask_name(ctx, "cat_name", "CA-131", {**draft, "group_id": chosen.id})
        return
    await _move(ctx, draft, chosen)


@step("cat_group", "categories")
@step("cat_move", "categories")
async def _typed_on_groups(ctx: CatalogContext, _msg: InboundMessage, _text: str) -> None:
    draft = _draft(ctx, "cat_group", "cat_move")
    if draft is not None:
        await _ask_group(ctx, draft)


async def _ask_name(ctx: CatalogContext, focus_step: str, text_id: str, draft: dict[str, Any]) -> None:
    target = ["categories", ""] if focus_step == "cat_name" else ["catact", "rename"]
    state = {**focus_state(_SCREEN, draft=draft), "field": focus_step, "target": target}
    await ask_at(ctx, focus_step, state)
    await _show(ctx, text_id, [back_row(ctx)], record=draft.get("picked"))


@step("cat_name", "categories")
async def _typed_new_name(ctx: CatalogContext, _msg: InboundMessage, text: str) -> None:
    draft = _draft(ctx, "cat_name")
    if draft is None:
        await _show_categories(ctx)
        return
    text = " ".join(text.split())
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
    hidden = await parties.hidden_categories(ctx.conn)
    wanted = (parties.category_key(name), group)
    taken_by_hidden = any((parties.category_key(c.name), c.group_name) == wanted for c in hidden)
    note = f" {ctx.texts[texts_es.PIECES['name_hidden']]}" if taken_by_hidden else ""
    rows = [back(ctx, ids.button_id(_SCREEN))]
    await _show(ctx, "CA-193", rows, name=clip(name), group=clip(group), note=note)


# --- Renaming, moving and hiding ---------------------------------------------------------


@screen("catact", "categories")
async def _action_press(ctx: CatalogContext, _msg: InboundMessage, arg: str) -> None:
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
    draft = stamped(draft)
    await ctx.set_focus("cat_pick", focus_state(_SCREEN, page=page, draft=draft))
    shown = available[page * _CATEGORY_ROWS : (page + 1) * _CATEGORY_ROWS]
    # The token refuses an earlier picker's row; the action says which list a row is of.
    repeated = Counter(parties.category_key(category.name) for category in available)
    rows = [
        _pick_row(
            choice_id("catpick", f"{draft['action']}{category.id}", draft),
            category,
            repeated[parties.category_key(category.name)] > 1,
        )
        for category in shown
    ]
    if len(available) > _CATEGORY_ROWS:
        # "Más" goes round, back to the first page after the last.
        rows.append(button(choice_id("catpick", f"page{page + 1}", draft), ctx.texts[texts_es.MORE]))
    rows.append(back(ctx, ids.button_id(_SCREEN)))
    await _show(ctx, "CA-194", rows)


def _pick_row(button_id: str, category: parties.Category, twin: bool) -> Button:
    """Return a picker row, naming the group when another category has the same name."""
    if not twin:
        return button(button_id, category.name)
    title = texts_es.FORMATS["detail_separator"].join((category.name, category.group_name))
    # The description keeps the group in sight when a long name cuts the title.
    return button(button_id, title).model_copy(update={"description": row_title(category.group_name)})


@screen("catpick", "categories")
async def _category_press(ctx: CatalogContext, _msg: InboundMessage, arg: str) -> None:
    draft = _draft(ctx, "cat_pick")
    if draft is None or ctx.focus is None:
        await _show_categories(ctx)
        return
    choice = choice_of(arg, draft) or ""
    page = choice.removeprefix("page")
    if page != choice and page.isdecimal():
        await _ask_which(ctx, draft, page=int(page))
        return
    number = choice.removeprefix(draft["action"])
    chosen = next((category for category in await _all_categories(ctx) if str(category.id) == number), None)
    if chosen is None or not choice.startswith(draft["action"]):
        await _ask_which(ctx, draft, page=ctx.focus.state["page"])
        return
    picked = texts_es.FORMATS["category_in_group"].format(
        name=clip(chosen.name), group=clip(chosen.group_name)
    )
    draft = {**draft, "category_id": chosen.id, "name": chosen.name, "picked": picked}
    if draft["action"] == "rename":
        await _ask_name(ctx, "cat_rename", "CA-171", draft)
    elif draft["action"] == "move":
        await _ask_group(ctx, draft)
    else:
        await _ask_to_hide(ctx, chosen)


@step("cat_pick", "categories")
async def _typed_on_pick(ctx: CatalogContext, _msg: InboundMessage, _text: str) -> None:
    draft = _draft(ctx, "cat_pick")
    if draft is not None and ctx.focus is not None:
        await _ask_which(ctx, draft, page=ctx.focus.state["page"])


@step("cat_rename", "categories")
async def _typed_rename(ctx: CatalogContext, _msg: InboundMessage, text: str) -> None:
    draft = _draft(ctx, "cat_rename")
    category = None
    if draft is not None:
        wanted = draft["category_id"]
        category = next((c for c in await _all_categories(ctx) if c.id == wanted), None)
    if draft is None or category is None:
        await _show_categories(ctx)
        return
    text = " ".join(text.split())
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


async def _reask_group(ctx: CatalogContext, msg: InboundMessage, state: dict[str, Any]) -> None:
    """Ask the group of a new category again for "Volver" (R-K46)."""
    require(ctx.areas, "categories")
    draft = state.get("draft")
    if state.get("screen") != _SCREEN or not isinstance(draft, Mapping) or draft.get("action") != "new":
        await ctx.open(_SCREEN, msg)
        return
    await _ask_group(ctx, dict(draft))


async def _reask_move(ctx: CatalogContext, msg: InboundMessage, state: dict[str, Any]) -> None:
    """Ask where a category moves again for "Volver" (R-K46)."""
    require(ctx.areas, "categories")
    draft = state.get("draft")
    if (
        state.get("screen") != _SCREEN
        or not isinstance(draft, Mapping)
        or draft.get("action") != "move"
        or "category_id" not in draft
    ):
        await ctx.open(_SCREEN, msg)
        return
    wanted = draft["category_id"]
    if not any(category.id == wanted for category in await _all_categories(ctx)):
        await ctx.open(_SCREEN, msg)
        return
    await _ask_group(ctx, dict(draft))


async def _reask_new_name(ctx: CatalogContext, msg: InboundMessage, state: dict[str, Any]) -> None:
    """Ask for a new category's name again for "Volver" (R-K46)."""
    require(ctx.areas, "categories")
    draft = state.get("draft")
    if (
        state.get("screen") != _SCREEN
        or not isinstance(draft, Mapping)
        or draft.get("action") != "new"
        or "group_id" not in draft
    ):
        await ctx.open(_SCREEN, msg)
        return
    wanted = draft["group_id"]
    if not any(group.id == wanted for group in await parties.groups(ctx.conn)):
        await ctx.open(_SCREEN, msg)
        return
    await _ask_name(ctx, "cat_name", "CA-131", dict(draft))


async def _reask_rename(ctx: CatalogContext, msg: InboundMessage, state: dict[str, Any]) -> None:
    """Ask for a category's new name again for "Volver" (R-K46)."""
    require(ctx.areas, "categories")
    draft = state.get("draft")
    if (
        state.get("screen") != _SCREEN
        or not isinstance(draft, Mapping)
        or draft.get("action") != "rename"
        or "category_id" not in draft
    ):
        await ctx.open(_SCREEN, msg)
        return
    wanted = draft["category_id"]
    if not any(category.id == wanted for category in await _all_categories(ctx)):
        await ctx.open(_SCREEN, msg)
        return
    await _ask_name(ctx, "cat_rename", "CA-171", dict(draft))


REASK["cat_group"] = _reask_group
REASK["cat_move"] = _reask_move
REASK["cat_name"] = _reask_new_name
REASK["cat_rename"] = _reask_rename


# --- Hiding and showing again ------------------------------------------------------------


async def _ask_to_hide(ctx: CatalogContext, category: parties.Category) -> None:
    """Ask before hiding, saying what uses the category and that its name stays taken."""
    await ctx.set_focus(_CONFIRM, focus_state(_SCREEN, draft={"category_id": category.id}))
    rows = [
        button(ids.button_id("catyes", record=category.id), ctx.texts[texts_es.HIDE]),
        button(ids.button_id(_SCREEN), ctx.texts[texts_es.CANCEL]),
    ]
    counts = await parties.product_counts(ctx.conn)
    await _show(
        ctx,
        "CA-220",
        rows,
        name=clip(category.name),
        group=clip(category.group_name),
        products=counts.get(category.id, 0),
        suppliers=await parties.category_suppliers(ctx.conn, category.id),
    )


async def _visible_category(ctx: CatalogContext, number: str) -> parties.Category | None:
    return next((c for c in await _all_categories(ctx) if str(c.id) == number), None)


@screen("catyes", "categories")
async def _hide(ctx: CatalogContext, _msg: InboundMessage, arg: str) -> None:
    category = await _visible_category(ctx, arg)
    if category is None:
        await _show_categories(ctx)
        return
    draft = _draft(ctx, _CONFIRM)
    if draft is None or draft["category_id"] != category.id:
        # An old "Ocultar" asks again.
        await _ask_to_hide(ctx, category)
        return
    await parties.hide_category(ctx.conn, category.id, True, actor=ctx.person, now=ctx.now)
    await _show(ctx, "CA-221", name=clip(category.name))
    await _show_categories(ctx)


@step(_CONFIRM, "categories")
async def _typed_on_confirm(ctx: CatalogContext, _msg: InboundMessage, _text: str) -> None:
    draft = _draft(ctx, _CONFIRM)
    if draft is None:
        return
    category = await _visible_category(ctx, str(draft["category_id"]))
    if category is None:
        await _show_categories(ctx)
        return
    await _ask_to_hide(ctx, category)


@screen("cathidden", "categories")
async def _hidden(ctx: CatalogContext, _msg: InboundMessage, arg: str) -> None:
    """Show one page of the hidden categories; pressing one shows it again."""
    hidden = await parties.hidden_categories(ctx.conn)
    # No step takes text here, so typing opens the home.
    await ctx.set_focus("cathidden", focus_state(_SCREEN))
    if not hidden:
        await _show(ctx, "CA-223", [back(ctx, ids.button_id(_SCREEN))])
        return
    page = int(arg) if arg.isdecimal() else 0
    if page * _CATEGORY_ROWS >= len(hidden):
        page = 0
    shown = hidden[page * _CATEGORY_ROWS : (page + 1) * _CATEGORY_ROWS]
    names = [texts_es.FORMATS["category_in_group"].format(name=c.name, group=c.group_name) for c in shown]
    rows = [button(ids.button_id("catshow", record=c.id), name) for c, name in zip(shown, names, strict=True)]
    if len(hidden) > _CATEGORY_ROWS:
        rows.append(button(ids.button_id("cathidden", record=page + 1), ctx.texts[texts_es.MORE]))
    rows.append(back(ctx, ids.button_id(_SCREEN)))
    # A row cuts a long name, so the message writes each one out.
    lines = "\n".join(clip(name) for name in names)
    await _show(ctx, "CA-222", rows, count=len(hidden), lines=lines)


@screen("catshow", "categories")
async def _show_again(ctx: CatalogContext, _msg: InboundMessage, arg: str) -> None:
    hidden = await parties.hidden_categories(ctx.conn)
    category = next((c for c in hidden if str(c.id) == arg), None)
    if category is not None:
        await parties.hide_category(ctx.conn, category.id, False, actor=ctx.person, now=ctx.now)
        await _show(ctx, "CA-224", name=clip(category.name), group=clip(category.group_name))
    await _show_categories(ctx)


# --- Helpers -----------------------------------------------------------------------------


async def _show(
    ctx: CatalogContext,
    text_id: str,
    rows: Sequence[Button] = (),
    *,
    record: str | None = None,
    **values: object,
) -> None:
    """Show a text under ``Catálogo · Categorías``, or under the picked category (R-C11)."""
    await show(ctx, text_id, rows, record=record or ctx.texts[texts_es.CATEGORIES], **values)


async def _all_categories(ctx: CatalogContext) -> list[parties.Category]:
    """Return the categories the catalog manages: the visible ones of its own groups (R-C11)."""
    return await parties.categories(ctx.conn)


def _draft(ctx: CatalogContext, *steps: str) -> dict[str, Any] | None:
    """Return the draft if the person is still on one of ``steps``."""
    if ctx.focus is None or ctx.focus.step not in steps:
        return None
    draft: dict[str, Any] = ctx.focus.state["draft"]
    return draft
