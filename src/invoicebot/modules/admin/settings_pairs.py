"""Admin → Ajustes, a list of pairs: "Agregar" and "Quitar", one pair at a time (R-A21, E-D209).

Each side is picked from what the owning module's search returns, never typed as an id. The list
is read again under the settings' lock before it is written.
"""

from collections.abc import Awaitable, Callable, Sequence
from typing import Any

from invoicebot.channels.base import BUTTON_DESCRIPTION_MAX, Button
from invoicebot.kernel.live_settings import PairsKind
from invoicebot.kernel.registry import ModuleContext
from invoicebot.kernel.setting_store import StoredSetting, lock_settings, stored_settings
from invoicebot.modules.admin import settings_screens as screens
from invoicebot.modules.admin import settings_step as step
from invoicebot.modules.admin import texts_es as texts

_SIDE_STEP = "set_side"
_ADD_STEP = "set_add"
_REMOVE_STEP = "set_remove"
_DROP_STEP = "set_drop"
#: The step where typed text is a search.
TEXT_STEPS = frozenset({_SIDE_STEP})

_HITS_MAX = 8
_PAGE_ROWS = 8
_QUERY_MAX_CHARS = 40


def _kind(ctx: ModuleContext, key: str) -> PairsKind | None:
    pair = screens.found(ctx, key)
    return pair[1].kind if pair is not None and isinstance(pair[1].kind, PairsKind) else None


def _side(ctx: ModuleContext, kind: PairsKind, state: dict[str, Any]) -> str:
    """The words for the side being picked, e.g. "el servicio"."""
    return ctx.texts[kind.first if state["first"] is None else kind.second]


async def _ask_side(ctx: ModuleContext, kind: PairsKind, state: dict[str, Any]) -> None:
    await ctx.set_focus(_SIDE_STEP, state)
    cancel = step.cancel(ctx, str(state["key"]))
    await ctx.reply("AD-086", buttons=(cancel,), side=_side(ctx, kind, state))


async def _add(ctx: ModuleContext, key: str) -> None:
    """Start a new pair at its first side (AD-086)."""
    if (kind := _kind(ctx, key)) is None:
        await screens.card(ctx, key)
        return
    await _ask_side(ctx, kind, {"key": key, "first": None})


async def typed(ctx: ModuleContext, text: str) -> None:
    """Search the side being picked for ``text`` and list what it finds (AD-087)."""
    focus = ctx.focus
    key = "" if focus is None else str(focus.state.get("key"))
    if focus is None or (kind := _kind(ctx, key)) is None:
        await screens.home(ctx)
        return
    words, state = text[:_QUERY_MAX_CHARS], focus.state
    hits = list(await kind.search(ctx.conn, 0 if state["first"] is None else 1, words))[:_HITS_MAX]
    state = {**state, "ids": [found for found, _ in hits]}
    await ctx.set_focus(_SIDE_STEP, state)
    if not hits:
        await ctx.reply("AD-042", buttons=(step.cancel(ctx, key),), query=words)
        return
    rows = [
        Button(
            id=step.marked(f"{screens.PREFIX}hit_{index}", state),
            title=title,
            description=title[:BUTTON_DESCRIPTION_MAX],
        )
        for index, (_, title) in enumerate(hits)
    ]
    await ctx.reply("AD-087", buttons=(*rows, step.cancel(ctx, key)), side=_side(ctx, kind, state))


async def _rows_now(ctx: ModuleContext, key: str) -> tuple[list[StoredSetting], list[list[str]]]:
    """Every stored setting, and the list of ``key`` as the database holds it now."""
    section, _setting = step.of(ctx, key)
    stored = await stored_settings(ctx.conn)
    mine = next((row.value for row in stored if row.key == key), None)
    try:
        settings = section.candidate(stored, key, mine)
    except ValueError:  # a stored list the model no longer takes is not used (E-D203)
        settings = section.candidate(stored, key, None)
    return stored, section.value(key, settings) or []  # a model's list may be None


async def _fits(ctx: ModuleContext, kind: PairsKind, key: str, pair: list[str]) -> list[list[str]] | None:
    """The list with ``pair`` added, or None when it is repeated, unknown or refused (R-A21)."""
    section, _setting = step.of(ctx, key)
    stored, rows = await _rows_now(ctx, key)
    if pair in rows or not set(pair) <= (await kind.names(ctx.conn, pair)).keys():
        return None
    try:
        section.candidate(stored, key, [*rows, pair])
    except ValueError:
        return None
    return [*rows, pair]


async def _say_refused(ctx: ModuleContext, key: str) -> None:
    _section, setting = step.of(ctx, key)
    await ctx.reply(setting.refusal or "AD-088", buttons=(step.cancel(ctx, key),))


async def _hit(ctx: ModuleContext, kind: PairsKind, state: dict[str, Any], picked: str) -> None:
    """Take one side; the second one previews the pair (AD-076)."""
    key = str(state["key"])
    if state["first"] is None:
        await _ask_side(ctx, kind, {"key": key, "first": picked})
        return
    pair = [str(state["first"]), picked]
    if await _fits(ctx, kind, key, pair) is None:
        await _say_refused(ctx, key)
        return
    _section, setting = step.of(ctx, key)
    [line] = await screens.pair_lines(ctx, kind, [pair])
    preview = {"key": key, "pair": pair}
    await ctx.set_focus(_ADD_STEP, preview)
    save = Button(id=step.marked(f"{screens.PREFIX}keep_{key}", preview), title=ctx.texts["AD-112"])
    buttons = (save, step.cancel(ctx, key))
    await ctx.reply("AD-076", buttons=buttons, setting=ctx.texts[setting.label], value=line)


async def _write(ctx: ModuleContext, key: str, rows: list[list[str]], detail: dict[str, Any]) -> None:
    """Store the whole list, or nothing when it is the original again, with one audit row."""
    section, _setting = step.of(ctx, key)
    stored = await stored_settings(ctx.conn)
    try:
        original = section.value(key, section.candidate(stored, key, None)) or []
    except ValueError:  # the host list no longer fits another stored change: keep a row
        original = None
    row = None if rows == original else StoredSetting(key, rows, ctx.person, ctx.now)
    await step.store(ctx, key, row, "setting_changed", detail)


async def _said(ctx: ModuleContext, kind: PairsKind, text_id: str, pair: list[str]) -> None:
    [line] = await screens.pair_lines(ctx, kind, [pair])
    await ctx.reply(text_id, buttons=(screens.back(ctx),), row=line)


async def _keep(ctx: ModuleContext, key: str) -> None:
    """Add the previewed pair (AD-091); an old "Guardar" only shows the card."""
    state = step.waiting(ctx, _ADD_STEP, key)
    if state is None or (kind := _kind(ctx, key)) is None:
        await screens.card(ctx, key)
        return
    await lock_settings(ctx.conn)
    if (rows := await _fits(ctx, kind, key, state["pair"])) is None:
        await _say_refused(ctx, key)
        return
    await _write(ctx, key, rows, {"added": state["pair"]})
    await _said(ctx, kind, "AD-091", state["pair"])


async def _show_rows(ctx: ModuleContext, kind: PairsKind, state: dict[str, Any]) -> None:
    """List one page of the pairs to remove (AD-089)."""
    key, pairs, page = str(state["key"]), list(state["pairs"]), int(state["page"])
    if page * _PAGE_ROWS >= len(pairs):
        page = 0
    await ctx.set_focus(_REMOVE_STEP, {**state, "page": page})
    start = page * _PAGE_ROWS
    lines = await screens.pair_lines(ctx, kind, pairs[start : start + _PAGE_ROWS])
    rows = [
        Button(
            id=step.marked(f"{screens.PREFIX}row_{start + index}", state),
            title=line,
            description=line[:BUTTON_DESCRIPTION_MAX],
        )
        for index, line in enumerate(lines)
    ]
    if len(pairs) > _PAGE_ROWS:
        rows.append(Button(id=f"{screens.PREFIX}more", title=ctx.texts[texts.MORE]))
    await ctx.reply("AD-089", buttons=(*rows, step.cancel(ctx, key)))


async def _remove(ctx: ModuleContext, key: str) -> None:
    """Ask which pair to remove."""
    kind = _kind(ctx, key)
    rows = [] if kind is None else (await _rows_now(ctx, key))[1]
    if kind is None or not rows:
        await screens.card(ctx, key)
        return
    await _show_rows(ctx, kind, {"key": key, "pairs": rows, "page": 0})


async def _picked_row(ctx: ModuleContext, kind: PairsKind, key: str, pair: list[str]) -> None:
    """Ask before removing ``pair`` (AD-090)."""
    preview = {"key": key, "pair": pair}
    await ctx.set_focus(_DROP_STEP, preview)
    yes = Button(id=step.marked(f"{screens.PREFIX}drop_{key}", preview), title=ctx.texts[texts.YES_REMOVE])
    [line] = await screens.pair_lines(ctx, kind, [pair])
    await ctx.reply("AD-090", buttons=(yes, step.cancel(ctx, key)), row=line)


async def _drop(ctx: ModuleContext, key: str) -> None:
    """Remove the confirmed pair (AD-092); one already gone only shows the card."""
    state = step.waiting(ctx, _DROP_STEP, key)
    if state is None or (kind := _kind(ctx, key)) is None:
        await screens.card(ctx, key)
        return
    await lock_settings(ctx.conn)
    section, _setting = step.of(ctx, key)
    stored, rows = await _rows_now(ctx, key)
    if state["pair"] not in rows:
        await screens.card(ctx, key)
        return
    left = [pair for pair in rows if pair != state["pair"]]
    try:
        section.candidate(stored, key, left)
    except ValueError:
        await _say_refused(ctx, key)
        return
    await _write(ctx, key, left, {"removed": state["pair"]})
    await _said(ctx, kind, "AD-092", state["pair"])


#: The buttons that name a setting.
ACTIONS: dict[str, Callable[[ModuleContext, str], Awaitable[None]]] = {
    "add": _add,
    "keep": _keep,
    "del": _remove,
    "drop": _drop,
}


def _listed(items: Sequence[Any], index: str) -> Any:
    return items[int(index)] if index.isdecimal() and int(index) < len(items) else None


async def _press_hit(ctx: ModuleContext, kind: PairsKind, state: dict[str, Any], index: str) -> bool:
    if (picked := _listed(state.get("ids", []), index)) is None:
        return False
    await _hit(ctx, kind, state, picked)
    return True


async def _press_remove(
    ctx: ModuleContext, kind: PairsKind, state: dict[str, Any], verb: str, index: str
) -> bool:
    if verb == "more":
        await _show_rows(ctx, kind, {**state, "page": state["page"] + 1})
        return True
    if verb != "row" or (pair := _listed(state["pairs"], index)) is None:
        return False
    await _picked_row(ctx, kind, str(state["key"]), pair)
    return True


async def press(ctx: ModuleContext, verb: str, index: str) -> bool:
    """Answer a button of an open list; False when no list of this kind is open for it."""
    focus = ctx.focus
    if focus is None or (kind := _kind(ctx, str(focus.state.get("key")))) is None:
        return False
    if focus.step == _SIDE_STEP and verb == "hit":
        return await _press_hit(ctx, kind, focus.state, index)
    if focus.step == _REMOVE_STEP:
        return await _press_remove(ctx, kind, focus.state, verb, index)
    return False
