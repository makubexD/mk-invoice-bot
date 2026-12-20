"""Admin → Módulos: whether each module is on, off or "con error", why, and its switch (R-A30, R-A32).

An off card also lists what its "Datos" still lack (R-A39).

"Original" removes a stored switch, so the server file decides again (R-A36).

``admin`` is not listed, since it is on whenever the screen is. A switch is asked twice, stored
as a choice (E-D520) and applied by a restart after the commit. Every change under Módulos is the
owner's alone; another admin only looks (R-A35).
"""

from collections.abc import Mapping

from invoicebot.channels.base import Button, InboundMessage
from invoicebot.kernel.module_control import ModuleControl, cannot_start, would_stop
from invoicebot.kernel.module_setup import SWITCH
from invoicebot.kernel.registry import ModuleContext, ModuleProblem, ModuleState
from invoicebot.kernel.setting_store import (
    StoredSetting,
    delete_setting,
    lock_settings,
    save_setting,
    stored_settings,
)
from invoicebot.modules.admin import history, module_accounts, module_fields, module_original
from invoicebot.modules.admin import settings_screens as screens
from invoicebot.modules.admin import texts_es as texts
from invoicebot.modules.admin.limits import PAGE_ROWS

PREFIX = "ad_mod_"
HOME = f"{PREFIX}home"
_CARD = module_fields.CARD_PREFIX
_PAGE = f"{PREFIX}page_"
#: "Encender" or "Apagar" on a card, then its "Confirmar".
_ASK = {f"{PREFIX}on_": True, f"{PREFIX}off_": False}
_DO = {f"{PREFIX}yes_on_": True, f"{PREFIX}yes_off_": False}
#: The switch waiting for "Confirmar", so an old button changes nothing.
_CONFIRM_STEP = "mod_confirm"
#: "Original" of a stored switch, then its confirmation (R-A36).
_ORIGINAL = f"{PREFIX}orig_sw_"
_ORIGINAL_DO = f"{PREFIX}orig_yes_sw_"
_ORIGINAL_STEP = "mod_orig_switch"
#: Any ``ad_`` id the handler does not know shows the admin menu.
_TO_MENU = "ad_back"
#: The steps of "Datos" where typed text is the answer.
TEXT_STEPS = module_fields.TEXT_STEPS | module_accounts.TEXT_STEPS


def menu_button(ctx: ModuleContext) -> Button:
    """The "Módulos" row of the admin menu."""
    return Button(id=HOME, title=ctx.texts[texts.MODULES])


def _state_word(state: ModuleState) -> str:
    return {"on": texts.MODULE_ON, "off": texts.MODULE_OFF}.get(str(state), texts.MODULE_ERROR)


def _title(catalog: Mapping[str, str], module: str) -> str:
    return catalog[texts.MODULE_TITLES[module]] if module in texts.MODULE_TITLES else module


def _name(ctx: ModuleContext, module: str) -> str:
    return _title(ctx.texts, module)


def _card_button(ctx: ModuleContext, name: str, state: ModuleState) -> Button:
    return Button(
        id=f"{_CARD}{name}",
        title=_name(ctx, name),
        description=ctx.texts[_state_word(state)],
    )


def _page_of(button: str) -> int:
    number = button.removeprefix(_PAGE)
    return int(number) if number.isdecimal() else 0


async def _home(ctx: ModuleContext, states: Mapping[str, ModuleState], page: int = 0) -> None:
    await ctx.set_focus(screens.VIEW_STEP, {})
    items = tuple(states.items())
    back = screens.back(ctx, _TO_MENU)
    if len(items) <= PAGE_ROWS:
        rows = tuple(_card_button(ctx, name, state) for name, state in items)
        await ctx.reply("AD-610", buttons=(*rows, back))
        return
    per_page = PAGE_ROWS - 1
    pages = -(-len(items) // per_page)
    if page < 0 or page >= pages:
        page = 0
    start = page * per_page
    page_buttons = [_card_button(ctx, name, state) for name, state in items[start : start + per_page]]
    if page + 1 < pages:
        page_buttons.append(Button(id=f"{_PAGE}{page + 1}", title=ctx.texts[texts.MORE]))
    page_buttons.append(back)
    await ctx.reply("AD-610", buttons=tuple(page_buttons))


def why_text(catalog: Mapping[str, str], name: str, problem: ModuleProblem) -> tuple[str, dict[str, str]]:
    """The text id and values saying why ``name`` does not start, by key and module names, never a value."""
    values = {"module": _title(catalog, name)}
    if problem.kind == "needs":
        values["needed"] = ", ".join(_title(catalog, other) for other in problem.names)
        return "AD-616", values
    if problem.kind == "unknown":
        # A name erp.yaml enables that no module has: it has no card, only the alert at start.
        values["keys"] = name
        return "AD-614", values
    text_id = {"missing": "AD-613", "unknown_key": "AD-614", "invalid": "AD-615"}.get(problem.kind)
    if text_id is None:
        return "AD-617", values
    values["keys"] = ", ".join(problem.names)
    return text_id, values


async def _why(ctx: ModuleContext, name: str, problem: ModuleProblem, buttons: tuple[Button, ...]) -> None:
    """Say why ``name`` does not start."""
    text_id, values = why_text(ctx.texts, name, problem)
    await ctx.reply(text_id, buttons=buttons, **values)


async def _card(ctx: ModuleContext, name: str, state: ModuleState, control: ModuleControl | None) -> None:
    await ctx.set_focus(screens.VIEW_STEP, {})
    buttons: tuple[Button, ...] = (screens.back(ctx, HOME),)
    if control is not None and ctx.role == "owner":
        word, label = ("on", texts.SWITCH_ON) if state == "off" else ("off", texts.SWITCH_OFF)
        switch = Button(id=f"{PREFIX}{word}_{name}", title=ctx.texts[label])
        if any(row.key == f"{SWITCH}{name}" for row in await stored_settings(ctx.conn)):
            buttons = (Button(id=f"{_ORIGINAL}{name}", title=ctx.texts["AD-111"]), *buttons)
        buttons = (switch, *buttons)
    if control is not None and (data := module_fields.button(ctx, name)) is not None:
        buttons = (data, *buttons)
    lines = (
        await module_fields.readiness(ctx, name, control) if state == "off" and control is not None else None
    )
    if lines:
        await ctx.reply("AD-682", buttons=buttons, module=_name(ctx, name), lines=lines)
        return
    if isinstance(state, str):
        await ctx.reply("AD-611" if state == "on" else "AD-612", buttons=buttons, module=_name(ctx, name))
        return
    await _why(ctx, name, state, buttons)


async def _refused(
    ctx: ModuleContext, name: str, on: bool, rows: list[StoredSetting], control: ModuleControl
) -> bool:
    """Say why the module cannot be turned ``on`` or off by leaving ``rows`` stored, if it cannot.

    On is refused while the module would not start, off while a running module would stop with it.
    """
    stored = await stored_settings(ctx.conn)
    after = control.would_be_off(rows)
    back = (screens.back(ctx, f"{_CARD}{name}"),)
    if on:
        if (problem := cannot_start(name, after)) is None:
            return False
        await ctx.reply("AD-618", module=_name(ctx, name))
        await _why(ctx, name, problem, back)
        return True
    before = control.would_be_off(stored)
    states = ctx.module_states()
    stopping = would_stop(name, before, after, states)
    if not stopping:
        return False
    needed = ", ".join(_name(ctx, other) for other in stopping)
    await ctx.reply("AD-619", buttons=back, module=_name(ctx, name), needed=needed)
    return True


def _switch_row(ctx: ModuleContext, name: str, on: bool) -> StoredSetting:
    return StoredSetting(f"{SWITCH}{name}", on, ctx.person, ctx.now)


def _with_switch(ctx: ModuleContext, stored: list[StoredSetting], name: str, on: bool) -> list[StoredSetting]:
    row = _switch_row(ctx, name, on)
    return [*(kept for kept in stored if kept.key != row.key), row]


async def _ask(ctx: ModuleContext, name: str, on: bool, control: ModuleControl) -> None:
    await ctx.set_focus(screens.VIEW_STEP, {})
    rows = _with_switch(ctx, await stored_settings(ctx.conn), name, on)
    if await _refused(ctx, name, on, rows, control):
        return
    await ctx.set_focus(_CONFIRM_STEP, {"module": name, "on": on})
    word = "on" if on else "off"
    yes = Button(id=f"{PREFIX}yes_{word}_{name}", title=ctx.texts[texts.CONFIRM])
    no = Button(id=f"{_CARD}{name}", title=ctx.texts["AD-113"])
    await ctx.reply("AD-620" if on else "AD-621", buttons=(yes, no), module=_name(ctx, name))


async def _switch(ctx: ModuleContext, name: str, on: bool, control: ModuleControl) -> None:
    """Store the confirmed switch with its audit row, and restart once it is committed."""
    await lock_settings(ctx.conn)
    rows = _with_switch(ctx, await stored_settings(ctx.conn), name, on)
    if await _refused(ctx, name, on, rows, control):  # another change may have come since the question
        await ctx.set_focus(screens.VIEW_STEP, {})
        return
    row = _switch_row(ctx, name, on)
    before = await history.stored(ctx, row.key)
    await save_setting(ctx.conn, row)
    await history.record(ctx, "module_switched", row.key, {"before": before, "after": on})
    await ctx.set_focus(screens.VIEW_STEP, {})
    await ctx.reply("AD-622", module=_name(ctx, name))
    module_fields.restart_after_commit(ctx, control)


def _enabled(name: str, rows: list[StoredSetting], control: ModuleControl) -> bool:
    erp = control.in_use(rows)
    return erp is not None and name in erp.enabled


async def _without_switch(
    ctx: ModuleContext, name: str, control: ModuleControl
) -> tuple[list[StoredSetting], bool, bool]:
    """The rows without ``name``'s switch, whether it is then enabled, and whether that is a change."""
    stored = await stored_settings(ctx.conn)
    kept = [row for row in stored if row.key != f"{SWITCH}{name}"]
    after = _enabled(name, kept, control)
    return kept, after, _enabled(name, stored, control) != after


async def _ask_original(ctx: ModuleContext, name: str, control: ModuleControl) -> None:
    await ctx.set_focus(screens.VIEW_STEP, {})
    kept, on, changes = await _without_switch(ctx, name, control)
    if changes and await _refused(ctx, name, on, kept, control):
        return
    await ctx.set_focus(_ORIGINAL_STEP, {"module": name, "on": on, "changes": changes})
    yes = f"{_ORIGINAL_DO}{name}"
    no = Button(id=f"{_CARD}{name}", title=ctx.texts["AD-113"])
    if not changes:
        buttons = (Button(id=yes, title=ctx.texts["AD-114"]), no)
        await ctx.reply("AD-652", buttons=buttons, module=_name(ctx, name))
        return
    buttons = (Button(id=yes, title=ctx.texts[texts.CONFIRM]), no)
    await ctx.reply("AD-620" if on else "AD-621", buttons=buttons, module=_name(ctx, name))


async def _remove_switch(ctx: ModuleContext, name: str, control: ModuleControl) -> None:
    """Delete the confirmed switch with its audit row; restart when the module changes."""
    await lock_settings(ctx.conn)
    key = f"{SWITCH}{name}"
    found = [row.value for row in await stored_settings(ctx.conn) if row.key == key]
    if not found:  # gone since the question
        await _card(ctx, name, ctx.module_states()[name], control)
        return
    kept, on, changes = await _without_switch(ctx, name, control)
    shown = None if ctx.focus is None else ctx.focus.state
    if shown != {"module": name, "on": on, "changes": changes}:  # not what the question said
        await _ask_original(ctx, name, control)
        return
    if changes and await _refused(ctx, name, on, kept, control):
        await ctx.set_focus(screens.VIEW_STEP, {})
        return
    await delete_setting(ctx.conn, key)
    await history.record(ctx, "module_choice_removed", key, {"before": found[0]})
    await ctx.set_focus(screens.VIEW_STEP, {})
    back = (screens.back(ctx, f"{_CARD}{name}"),)
    await ctx.reply("AD-654" if changes else "AD-653", buttons=back, module=_name(ctx, name))
    if changes:
        module_fields.restart_after_commit(ctx, control)


async def _press_original(
    ctx: ModuleContext, button: str, states: Mapping[str, ModuleState], control: ModuleControl
) -> bool:
    """Answer a switch's "Original"; an old button shows the card."""
    for prefix in (_ORIGINAL_DO, _ORIGINAL):
        name = button.removeprefix(prefix)
        if not button.startswith(prefix) or name not in states:
            continue
        focus = ctx.focus
        waiting = focus is not None and focus.step == _ORIGINAL_STEP and focus.state["module"] == name
        stored = any(row.key == f"{SWITCH}{name}" for row in await stored_settings(ctx.conn))
        if stored and (waiting or prefix == _ORIGINAL):
            act = _remove_switch if prefix == _ORIGINAL_DO else _ask_original
            await act(ctx, name, control)
        else:
            await _card(ctx, name, states[name], control)
        return True
    return False


async def _press_switch(
    ctx: ModuleContext, button: str, states: Mapping[str, ModuleState], control: ModuleControl
) -> bool:
    """Answer "Encender", "Apagar" or their "Confirmar"."""
    for prefixes, act in ((_DO, _switch), (_ASK, _ask)):
        if (picked := _picked(button, prefixes)) is None or picked[0] not in states:
            continue
        # An old card can offer what the module already is: that would restart for nothing.
        current = picked[1] == (states[picked[0]] == "off")
        if current if act is _ask else _is_waiting(ctx, *picked):
            await act(ctx, *picked, control)
        else:
            await _card(ctx, picked[0], states[picked[0]], control)
        return True
    return False


def _picked(button: str, prefixes: Mapping[str, bool]) -> tuple[str, bool] | None:
    return next(((button.removeprefix(p), on) for p, on in prefixes.items() if button.startswith(p)), None)


def _is_waiting(ctx: ModuleContext, name: str, on: bool) -> bool:
    focus = ctx.focus
    return focus is not None and focus.step == _CONFIRM_STEP and focus.state == {"module": name, "on": on}


def _only_looks(button: str) -> bool:
    return button == HOME or button.startswith((_CARD, module_fields.LIST_PREFIX, _PAGE))


async def _not_owner(ctx: ModuleContext) -> None:
    await ctx.set_focus(screens.VIEW_STEP, {})
    back = (screens.back(ctx, HOME),)
    await ctx.reply("AD-156", buttons=back, setting=ctx.texts[texts.MODULES])


async def typed(ctx: ModuleContext, text: str, msg: InboundMessage, control: ModuleControl) -> None:
    """Give typed text to the question that asked for it."""
    if ctx.role != "owner":
        await _not_owner(ctx)
        return
    if ctx.focus is not None and ctx.focus.step in module_accounts.TEXT_STEPS:
        await module_accounts.typed(ctx, text, control)
        return
    await module_fields.typed(ctx, text, msg, control)


async def press(
    ctx: ModuleContext, button: str, msg: InboundMessage, control: ModuleControl | None = None
) -> None:
    """Answer a Módulos button; one that names no module shows the list.

    A switch and "Datos" need ``control``: without it the screens only show.
    """
    if ctx.role != "owner" and not _only_looks(button):
        await _not_owner(ctx)
        return
    is_data = button.startswith(module_fields.PREFIX)
    if control is not None and is_data and await module_fields.press(ctx, msg, control):
        return
    is_account = button.startswith(module_accounts.PREFIX)
    if control is not None and is_account and await module_accounts.press(ctx, msg, control):
        return
    is_original = button.startswith(module_original.PREFIX)
    if control is not None and is_original and await module_original.press(ctx, msg, control):
        return
    states = {n: s for n, s in ctx.module_states().items() if n in texts.MODULE_TITLES}
    if control is not None:
        for answer in (_press_original, _press_switch):
            if await answer(ctx, button, states, control):
                return
    name = button.removeprefix(_CARD)
    if button.startswith(_PAGE):
        await _home(ctx, states, _page_of(button))
    elif button.startswith(_CARD) and name in states:
        await _card(ctx, name, states[name], control)
    else:
        await _home(ctx, states)
