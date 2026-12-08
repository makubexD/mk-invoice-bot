"""Changing and restoring a setting in Admin → Ajustes (R-A16 to R-A18, R-A20).

A pasted address gives only a file id, and the file is checked after the message commits
(E-D205). Nothing is stored before "Guardar"; the module's own model checks every change.
"""

import re
from collections.abc import Awaitable, Callable
from functools import partial
from typing import Any

from invoicebot.channels.base import Button, InboundMessage
from invoicebot.kernel.drive_links import folder_id, folder_url, spreadsheet_id
from invoicebot.kernel.live_settings import (
    ChoiceKind,
    FolderKind,
    NumberKind,
    PairsKind,
    PercentKind,
    SettingKind,
    SheetKind,
    TextKind,
    TimeKind,
)
from invoicebot.kernel.registry import ModuleContext, TaskContext
from invoicebot.kernel.setting_store import (
    StoredSetting,
    lock_settings,
    stored_settings,
)
from invoicebot.kernel.storage import StorageRefused, StorageUnavailable
from invoicebot.modules.admin import NAME
from invoicebot.modules.admin import settings_pairs as pairs
from invoicebot.modules.admin import settings_screens as screens
from invoicebot.modules.admin import settings_step as step
from invoicebot.modules.admin import texts_es as texts

PREFIX = screens.PREFIX
_ASK_STEP = "set_ask"
_PICK_STEP = "set_pick"
_CONFIRM_STEP = "set_confirm"
_RESTORE_STEP = "set_restore"
#: The steps where typed text is the answer, even "gastos" (R-A23).
TEXT_STEPS = frozenset({_ASK_STEP, _PICK_STEP}) | pairs.TEXT_STEPS

_PICK_PAGE_ROWS = 8
_KEEP_FILE = "-"
#: A row number or a count is far shorter.
_NUMBER_MAX_CHARS = 6

_TEXT_MAX_CHARS = 40
_PERCENT = re.compile(r"([0-9]{1,3}(?:[.,][0-9]{1,2})?) ?%?")
_TIME = re.compile(r"([01]?[0-9]|2[0-3]):([0-5][0-9])")

#: What each kind asks for, and says when the answer is not that.
_ASK: dict[type[SettingKind], str] = {
    FolderKind: "AD-067",
    SheetKind: "AD-068",
    NumberKind: "AD-069",
    PercentKind: "AD-080",
    TextKind: "AD-081",
    TimeKind: "AD-082",
    ChoiceKind: "AD-083",
}
_NOT_THAT: dict[type[SettingKind], str] = {**_ASK, FolderKind: "AD-070", SheetKind: "AD-071"}
#: What a saved and a restored value say; a time may already have passed today (E-D208).
_APPLIES: dict[type[SettingKind], tuple[str, str]] = {TimeKind: ("AD-084", "AD-085")}
_APPLIES_NOW = ("AD-077", "AD-079")
#: What :func:`_tried` returns for a refused value; None is a value a choice may hold.
_REFUSED = object()


async def _ask(ctx: ModuleContext, key: str) -> None:
    """Ask for the new value, as the setting's kind takes it (AD-067 to AD-069)."""
    _section, setting = step.of(ctx, key)
    if isinstance(setting.kind, PairsKind):  # its card has "Agregar" and "Quitar" instead
        await screens.card(ctx, key)
        return
    if isinstance(setting.kind, ChoiceKind):
        options = setting.kind.options(ctx.texts)
        values, titles = [value for value, _ in options], [title for _, title in options]
        await _show_options(ctx, {"key": key, "values": values, "titles": titles, "page": 0})
        return
    await ctx.set_focus(_ASK_STEP, {"key": key})
    await ctx.reply(_ASK[type(setting.kind)], buttons=(step.cancel(ctx, key),), max=_TEXT_MAX_CHARS)


def _kind_of[K: SettingKind](task: TaskContext, key: str, wanted: type[K]) -> K:
    """The kind of ``key``, which the message that started the check already matched."""
    section = task.settings.section(key)
    kind = None if section is None else section.items[key].kind
    if not isinstance(kind, wanted):
        raise TypeError(f"the setting {key} is not a {wanted.__name__}")
    return kind


async def _tried(ctx: ModuleContext, key: str, value: object) -> Any:  # JSON
    """The value of ``key`` with ``value`` saved (None: the original), or _REFUSED (R-A17)."""
    section, _setting = step.of(ctx, key)
    try:
        settings = section.candidate(await stored_settings(ctx.conn), key, value)
    except ValueError:
        return _REFUSED
    return section.value(key, settings)


async def _say_refused(ctx: ModuleContext, key: str, buttons: tuple[Button, ...]) -> None:
    """Say what the setting expects; nothing is saved."""
    _section, setting = step.of(ctx, key)
    text_id = setting.refusal or _NOT_THAT[type(setting.kind)]
    await ctx.reply(text_id, buttons=buttons, max=_TEXT_MAX_CHARS)


async def _confirm(ctx: ModuleContext, key: str, value: object, shown: str | None = None) -> None:
    """Preview a value the model accepts (AD-076); a refused one keeps the step."""
    if (tried := await _tried(ctx, key, value)) is _REFUSED:
        await _say_refused(ctx, key, (step.cancel(ctx, key),))
        return
    _section, setting = step.of(ctx, key)
    if shown is None:
        shown = screens.shown(ctx, setting, tried)
    state = {"key": key, "value": value}
    await ctx.set_focus(_CONFIRM_STEP, state)
    save = Button(id=step.marked(f"{PREFIX}save_{key}", state), title=ctx.texts["AD-112"])
    buttons = (save, step.cancel(ctx, key))
    await ctx.reply("AD-076", buttons=buttons, setting=ctx.texts[setting.label], value=shown)


async def _take_number(ctx: ModuleContext, key: str, text: str, msg: InboundMessage) -> None:  # noqa: ARG001  # the takers' one signature
    if len(text) > _NUMBER_MAX_CHARS or not (text.isascii() and text.isdigit()):
        await _say_refused(ctx, key, (step.cancel(ctx, key),))
        return
    await _confirm(ctx, key, int(text))


async def _take_folder(ctx: ModuleContext, key: str, text: str, msg: InboundMessage) -> None:
    if (new := folder_id(text)) is None:
        await ctx.reply("AD-070", buttons=(step.cancel(ctx, key),))
        return
    await _check_later(ctx, key, msg, partial(_check_folder, key, new))


async def _take_sheet(ctx: ModuleContext, key: str, text: str, msg: InboundMessage) -> None:
    section, _setting = step.of(ctx, key)
    new = section.value(key)["spreadsheet_id"] if text == _KEEP_FILE else spreadsheet_id(text)
    if new is None:
        await ctx.reply("AD-071", buttons=(step.cancel(ctx, key),))
        return
    await _check_later(ctx, key, msg, partial(_check_sheet, key, new))


async def _take_percent(ctx: ModuleContext, key: str, text: str, msg: InboundMessage) -> None:  # noqa: ARG001  # the takers' one signature
    if (found := _PERCENT.fullmatch(text)) is None:
        await _say_refused(ctx, key, (step.cancel(ctx, key),))
        return
    await _confirm(ctx, key, found[1].replace(",", "."))


async def _take_text(ctx: ModuleContext, key: str, text: str, msg: InboundMessage) -> None:  # noqa: ARG001  # the takers' one signature
    if not (0 < len(text) <= _TEXT_MAX_CHARS and text.isprintable()):
        await _say_refused(ctx, key, (step.cancel(ctx, key),))
        return
    await _confirm(ctx, key, text)


async def _take_time(ctx: ModuleContext, key: str, text: str, msg: InboundMessage) -> None:  # noqa: ARG001  # the takers' one signature
    if (found := _TIME.fullmatch(text)) is None:
        await _say_refused(ctx, key, (step.cancel(ctx, key),))
        return
    await _confirm(ctx, key, f"{int(found[1]):02}:{found[2]}")


_TAKE: dict[type[SettingKind], Callable[[ModuleContext, str, str, InboundMessage], Awaitable[None]]] = {
    FolderKind: _take_folder,
    SheetKind: _take_sheet,
    NumberKind: _take_number,
    PercentKind: _take_percent,
    TextKind: _take_text,
    TimeKind: _take_time,
}


type _Answer = Callable[[ModuleContext], Awaitable[None]]
#: Looks at a file, with no transaction open, and returns how to answer.
type _Check = Callable[[TaskContext], Awaitable[_Answer]]


async def _check_later(ctx: ModuleContext, key: str, msg: InboundMessage, check: _Check) -> None:
    """Run ``check`` after the commit, and answer only if the person still waits for this message."""
    await ctx.set_focus(_ASK_STEP, {"key": key, "check": msg.external_id})

    async def job(task: TaskContext) -> None:
        answer = await check(task)
        async with task.transaction() as conn:
            later = await task.message_context(conn, msg)
            state = step.waiting(later, _ASK_STEP, key)
            if state is None or state.get("check") != msg.external_id or screens.found(later, key) is None:
                return
            if NAME not in later.areas:  # taken away while the check ran
                return
            await answer(later)

    ctx.after_commit(job)


def _cannot_open(key: str, error: StorageUnavailable) -> _Answer:
    """Say the file could not be opened (AD-072), or not checked just now (AD-073)."""
    text_id = "AD-072" if isinstance(error, StorageRefused) else "AD-073"

    async def answer(ctx: ModuleContext) -> None:
        await ctx.set_focus(_ASK_STEP, {"key": key})
        await ctx.reply(text_id, buttons=(step.cancel(ctx, key),))

    return answer


async def _check_folder(key: str, new: str, task: TaskContext) -> _Answer:
    kind = _kind_of(task, key, FolderKind)
    try:
        name = await kind.name_of(new)
    except StorageUnavailable as error:
        return _cannot_open(key, error)

    async def answer(ctx: ModuleContext) -> None:
        if name is None:
            await ctx.set_focus(_ASK_STEP, {"key": key})
            await ctx.reply("AD-070", buttons=(step.cancel(ctx, key),))
            return
        await _confirm(ctx, key, new, f"{name}\n{folder_url(new)}")

    return answer


async def _check_sheet(key: str, new: str, task: TaskContext) -> _Answer:
    kind = _kind_of(task, key, SheetKind)
    try:
        tabs = list(await kind.tabs_of(new))
    except StorageUnavailable as error:
        return _cannot_open(key, error)

    async def answer(ctx: ModuleContext) -> None:
        await _show_options(ctx, {"key": key, "id": new, "titles": tabs, "page": 0})

    return answer


async def _show_options(ctx: ModuleContext, state: dict[str, Any]) -> None:
    """List one page of a choice's options or a file's tabs; typing one's name picks it too."""
    key, titles, page = str(state["key"]), list(state["titles"]), int(state["page"])
    if page * _PICK_PAGE_ROWS >= len(titles):
        page = 0
    await ctx.set_focus(_PICK_STEP, {**state, "page": page})
    start = page * _PICK_PAGE_ROWS
    rows = [
        Button(id=step.marked(f"{PREFIX}pick_{index}", state), title=titles[index])
        for index in range(start, min(start + _PICK_PAGE_ROWS, len(titles)))
    ]
    if len(titles) > _PICK_PAGE_ROWS:
        rows.append(Button(id=f"{PREFIX}more", title=ctx.texts[texts.MORE]))
    text_id = "AD-083" if "values" in state else "AD-074"
    await ctx.reply(text_id, buttons=(*rows, step.cancel(ctx, key)))


async def _take_option(ctx: ModuleContext, state: dict[str, Any], index: int) -> None:
    """Preview the option or the tab at ``index``."""
    key = str(state["key"])
    if "values" in state:
        await _confirm(ctx, key, state["values"][index])
        return
    await _confirm(ctx, key, {"spreadsheet_id": state["id"], "tab": state["titles"][index]})


async def _take_title(ctx: ModuleContext, state: dict[str, Any], name: str) -> None:
    """Take a typed option or tab name, ignoring case."""
    titles = [str(title).casefold() for title in state["titles"]]
    if name.casefold() in titles:
        await _take_option(ctx, state, titles.index(name.casefold()))
        return
    text_id = "AD-083" if "values" in state else "AD-075"
    await ctx.reply(text_id, buttons=(step.cancel(ctx, str(state["key"])),), tab=name[:40])


async def typed(ctx: ModuleContext, text: str, msg: InboundMessage) -> None:
    """Take typed text as the value or the tab the open step asked for."""
    focus = ctx.focus
    key = "" if focus is None else str(focus.state.get("key"))
    if focus is None or (pair := screens.found(ctx, key)) is None:
        await screens.home(ctx)
        return
    if focus.step in pairs.TEXT_STEPS:
        await pairs.typed(ctx, text.strip())
        return
    if focus.step == _PICK_STEP:
        await _take_title(ctx, focus.state, text.strip())
        return
    await _TAKE[type(pair[1].kind)](ctx, key, text.strip(), msg)


async def _save(ctx: ModuleContext, key: str) -> None:
    """Store the previewed value (AD-077); an old "Guardar" only shows the card."""
    if (state := step.waiting(ctx, _CONFIRM_STEP, key)) is None:
        await screens.card(ctx, key)
        return
    await lock_settings(ctx.conn)
    value = state["value"]
    if (after := await _tried(ctx, key, value)) is _REFUSED:
        await _say_refused(ctx, key, (step.cancel(ctx, key),))
        return
    section, setting = step.of(ctx, key)
    original = await _tried(ctx, key, None)
    row = None if after == original else StoredSetting(key, value, ctx.person, ctx.now)
    await step.store(ctx, key, row, "setting_changed", {"before": section.value(key), "after": after})
    saved = _APPLIES.get(type(setting.kind), _APPLIES_NOW)[0]
    await ctx.reply(saved, buttons=(screens.back(ctx),), setting=ctx.texts[setting.label])


async def _ask_restore(ctx: ModuleContext, key: str) -> None:
    """Ask before going back to the original (AD-078)."""
    section, setting = step.of(ctx, key)
    if section.change(key) is None:
        await screens.card(ctx, key)
        return
    await ctx.set_focus(_RESTORE_STEP, {"key": key})
    buttons = (Button(id=f"{PREFIX}yes_{key}", title=ctx.texts["AD-114"]), step.cancel(ctx, key))
    await ctx.reply("AD-078", buttons=buttons, setting=ctx.texts[setting.label])


async def _restore(ctx: ModuleContext, key: str) -> None:
    """Remove the stored value (AD-079), unless the original now clashes with another setting."""
    if step.waiting(ctx, _RESTORE_STEP, key) is None:
        await screens.card(ctx, key)
        return
    await lock_settings(ctx.conn)
    if (after := await _tried(ctx, key, None)) is _REFUSED:
        await _say_refused(ctx, key, (screens.back(ctx),))
        return
    section, setting = step.of(ctx, key)
    await step.store(ctx, key, None, "setting_restored", {"before": section.value(key), "after": after})
    restored = _APPLIES.get(type(setting.kind), _APPLIES_NOW)[1]
    await ctx.reply(restored, buttons=(screens.back(ctx),), setting=ctx.texts[setting.label])


_ACTIONS: dict[str, Callable[[ModuleContext, str], Awaitable[None]]] = {
    "cancel": screens.card,
    "edit": _ask,
    "save": _save,
    "orig": _ask_restore,
    "yes": _restore,
    **pairs.ACTIONS,
}


#: The buttons that act on the one preview or list they were sent with.
_MARKED = frozenset({"save", "keep", "drop", "pick", "hit", "row"})


async def _show_current(ctx: ModuleContext, subject: str) -> None:
    """Show the card of the button's setting, else of the open one, else the groups."""
    opened = "" if ctx.focus is None else str(ctx.focus.state.get("key"))
    for key in (subject, opened):
        if screens.found(ctx, key) is not None:
            await screens.card(ctx, key)
            return
    await screens.home(ctx)


async def press(ctx: ModuleContext, button: str) -> None:
    """Answer any Ajustes button; one of an older preview or list only shows the card."""
    button, _, mark = button.partition(step.MARK)
    verb, _, subject = button.removeprefix(PREFIX).partition("_")
    if verb in _MARKED and not step.is_open(ctx, mark):
        await _show_current(ctx, subject)
        return
    if (action := _ACTIONS.get(verb)) is not None and screens.found(ctx, subject) is not None:
        await action(ctx, subject)
        return
    if await pairs.press(ctx, verb, subject):
        return
    focus = ctx.focus
    if focus is not None and focus.step == _PICK_STEP and screens.found(ctx, str(focus.state["key"])):
        state = focus.state
        if verb == "more":
            await _show_options(ctx, {**state, "page": state["page"] + 1})
            return
        if verb == "pick" and subject.isdecimal() and int(subject) < len(state["titles"]):
            await _take_option(ctx, state, int(subject))
            return
    await screens.show(ctx, button)
