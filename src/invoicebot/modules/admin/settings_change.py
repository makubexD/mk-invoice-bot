"""Changing and restoring a setting in Admin → Ajustes (R-A16 to R-A18, R-A20).

A pasted address gives only a file id, and the file is checked after the message commits
(E-D205). Nothing is stored before "Guardar"; the module's own model checks every change.
"""

import hashlib
import re
from collections.abc import Awaitable, Callable
from functools import partial
from typing import Any

from invoicebot.channels.base import Button, InboundMessage
from invoicebot.kernel.drive_links import folder_id, folder_url, spreadsheet_id
from invoicebot.kernel.files import MediaUnavailable
from invoicebot.kernel.live_settings import (
    AccountKind,
    ActionKind,
    AnexoKind,
    ChoiceKind,
    DayKind,
    FolderKind,
    ImageKind,
    NumberKind,
    PairsKind,
    PercentKind,
    SampleRefused,
    SettingKind,
    SheetKind,
    StatusKind,
    TabRefusal,
    TextKind,
    TimeKind,
)
from invoicebot.kernel.registry import ModuleContext, TaskContext
from invoicebot.kernel.setting_store import (
    StoredSetting,
    lock_settings,
)
from invoicebot.kernel.storage import StorageRefused, StorageUnavailable
from invoicebot.modules.admin import NAME, history
from invoicebot.modules.admin import settings_pairs as pairs
from invoicebot.modules.admin import settings_picks as picks
from invoicebot.modules.admin import settings_records as records
from invoicebot.modules.admin import settings_screens as screens
from invoicebot.modules.admin import settings_step as step
from invoicebot.modules.admin import texts_es as texts
from invoicebot.modules.admin.file_checks import shown_name, unusable

PREFIX = screens.PREFIX
CARD_STEP = screens.VIEW_STEP
_ASK_STEP = "set_ask"
_PICK_STEP = "set_pick"
#: Waits for a picture: the one step of /admin a file goes to (R-E39).
IMAGE_STEP = "set_image"
_RESTORE_STEP = "set_restore"
#: The steps where typed text is the answer, even "gastos" (R-A23).
TEXT_STEPS = frozenset({_ASK_STEP, _PICK_STEP, IMAGE_STEP}) | pairs.TEXT_STEPS | records.TEXT_STEPS

_PICK_PAGE_ROWS = 8
_KEEP_FILE = "-"
#: A row number or a count is far shorter.
_NUMBER_MAX_CHARS = 6

_PERCENT = re.compile(r"([0-9]{1,3}(?:[.,][0-9]{1,2})?) ?%?")
_TIME = re.compile(r"([01]?[0-9]|2[0-3]):([0-5][0-9])")

#: What each kind asks for, and says when the answer is not that.
_ASK: dict[type[SettingKind], str] = {
    FolderKind: "AD-067",
    SheetKind: "AD-068",
    NumberKind: "AD-069",
    DayKind: "AD-097",
    PercentKind: "AD-080",
    TextKind: "AD-081",
    TimeKind: "AD-082",
    ChoiceKind: "AD-083",
    ImageKind: "AD-606",
}
_NOT_THAT: dict[type[SettingKind], str] = {
    **_ASK,
    FolderKind: "AD-070",
    SheetKind: "AD-071",
    ImageKind: "AD-607",
}


def _applies(kind: SettingKind) -> tuple[str, str]:
    """What a saved and a restored value say: this month's or today's run may already be done."""
    if isinstance(kind, DayKind) and kind.monthly:
        return "AD-601", "AD-602"  # E-D250
    if isinstance(kind, TimeKind | DayKind):
        return "AD-084", "AD-085"  # E-D208
    return "AD-077", "AD-079"


async def _ask(ctx: ModuleContext, key: str) -> None:
    """Ask for the new value, as the setting's kind takes it (AD-067 to AD-069)."""
    _section, setting = step.of(ctx, key)
    if isinstance(setting.kind, PairsKind | AccountKind | AnexoKind):  # its card has its own buttons
        await screens.card(ctx, key)
        return
    if isinstance(setting.kind, ChoiceKind):
        options = setting.kind.options(ctx.texts)
        values, titles = [value for value, _ in options], [title for _, title in options]
        await _show_options(ctx, {"key": key, "values": values, "titles": titles, "page": 0})
        return
    at = IMAGE_STEP if isinstance(setting.kind, ImageKind) else _ASK_STEP
    await ctx.set_focus(at, {"key": key})
    await ctx.reply(_ASK[type(setting.kind)], buttons=(step.cancel(ctx, key),), max=_max_chars(setting.kind))


def _max_chars(kind: SettingKind) -> int:
    """The longest text typed for a setting."""
    return (kind.max_chars if isinstance(kind, TextKind) else None) or step.TEXT_MAX_CHARS


def _kind_of[K: SettingKind](task: TaskContext, key: str, wanted: type[K]) -> K:
    """The kind of ``key``, which the message that started the check already matched."""
    section = task.settings.section(key)
    kind = None if section is None else section.items[key].kind
    if not isinstance(kind, wanted):
        raise TypeError(f"the setting {key} is not a {wanted.__name__}")
    return kind


async def _say_refused(ctx: ModuleContext, key: str, buttons: tuple[Button, ...]) -> None:
    """Say what the setting expects; nothing is saved."""
    _section, setting = step.of(ctx, key)
    await step.say_refused(ctx, key, _NOT_THAT[type(setting.kind)], buttons)


async def _owner_refused(ctx: ModuleContext, key: str, value: object) -> bool:
    """Say AD-154 and return True when only the owner may switch to ``value`` (E-D226)."""
    _section, setting = step.of(ctx, key)
    if await screens.owner_only_refused(ctx, setting):
        return True
    if setting.owner_value is None or value != setting.owner_value or ctx.role == "owner":
        return False
    await ctx.reply("AD-154", buttons=(screens.back(ctx),), setting=ctx.texts[setting.label])
    return True


async def _confirm(ctx: ModuleContext, key: str, value: object, shown: str | None = None) -> None:
    """Preview a value (AD-076), unless only the owner may switch to it (E-D226)."""
    if await _owner_refused(ctx, key, value):
        return
    _section, setting = step.of(ctx, key)
    # A kind with its own screens has no such words: its module's refusal says them.
    await step.confirm(ctx, key, value, _NOT_THAT.get(type(setting.kind), "AD-088"), shown)


async def _take_number(ctx: ModuleContext, key: str, text: str, msg: InboundMessage) -> None:  # noqa: ARG001  # the takers' one signature
    if len(text) > _NUMBER_MAX_CHARS or not (text.isascii() and text.isdigit()):
        await _say_refused(ctx, key, (step.cancel(ctx, key),))
        return
    await _confirm(ctx, key, int(text))


async def _take_folder(ctx: ModuleContext, key: str, text: str, msg: InboundMessage) -> None:
    if (new := folder_id(text)) is None:
        await ctx.reply("AD-070", buttons=(step.cancel(ctx, key),))
        return
    await _check_later(ctx, msg, _ASK_STEP, {"key": key}, partial(_check_folder, key, new))


async def _take_sheet(ctx: ModuleContext, key: str, text: str, msg: InboundMessage) -> None:
    section, _setting = step.of(ctx, key)
    new = section.value(key)["spreadsheet_id"] if text == _KEEP_FILE else spreadsheet_id(text)
    if new is None:
        await ctx.reply("AD-071", buttons=(step.cancel(ctx, key),))
        return
    await _check_later(ctx, msg, _ASK_STEP, {"key": key}, partial(_check_sheet, key, new))


async def _take_percent(ctx: ModuleContext, key: str, text: str, msg: InboundMessage) -> None:  # noqa: ARG001  # the takers' one signature
    if (found := _PERCENT.fullmatch(text)) is None:
        await _say_refused(ctx, key, (step.cancel(ctx, key),))
        return
    await _confirm(ctx, key, found[1].replace(",", "."))


async def _take_text(ctx: ModuleContext, key: str, text: str, msg: InboundMessage) -> None:  # noqa: ARG001  # the takers' one signature
    _section, setting = step.of(ctx, key)
    if not (0 < len(text) <= _max_chars(setting.kind) and text.isprintable()):
        await _say_refused(ctx, key, (step.cancel(ctx, key),))
        return
    await _confirm(ctx, key, text)


async def _take_time(ctx: ModuleContext, key: str, text: str, msg: InboundMessage) -> None:  # noqa: ARG001  # the takers' one signature
    if (found := _TIME.fullmatch(text)) is None:
        await _say_refused(ctx, key, (step.cancel(ctx, key),))
        return
    await _confirm(ctx, key, f"{int(found[1]):02}:{found[2]}")


async def _take_image(ctx: ModuleContext, key: str, text: str, msg: InboundMessage) -> None:  # noqa: ARG001  # the takers' one signature
    if not msg.attachments:
        await _say_refused(ctx, key, (step.cancel(ctx, key),))
        return
    await _check_later(ctx, msg, IMAGE_STEP, {"key": key}, partial(_check_image, key, msg))


_TAKE: dict[type[SettingKind], Callable[[ModuleContext, str, str, InboundMessage], Awaitable[None]]] = {
    FolderKind: _take_folder,
    SheetKind: _take_sheet,
    NumberKind: _take_number,
    DayKind: _take_number,
    PercentKind: _take_percent,
    TextKind: _take_text,
    TimeKind: _take_time,
    ImageKind: _take_image,
}

#: The kinds whose typed text is a value; the others need their buttons or a picture.
_TYPED = frozenset(_TAKE) - {ImageKind}


type _Answer = Callable[[ModuleContext], Awaitable[None]]
#: Looks at a file, with no transaction open, and returns how to answer.
type _Check = Callable[[TaskContext], Awaitable[_Answer]]


async def _check_later(
    ctx: ModuleContext, msg: InboundMessage, at: str, state: dict[str, Any], check: _Check
) -> None:
    """Run ``check`` after the commit, and answer only if the person still waits for this message.

    The person stays at the step ``at`` with ``state`` meanwhile.
    """
    key = str(state["key"])
    await ctx.set_focus(at, {**state, "check": msg.external_id})

    async def job(task: TaskContext) -> None:
        answer = await check(task)
        async with task.transaction() as conn:
            later = await task.message_context(conn, msg)
            now = step.waiting(later, at, key)
            if now is None or now.get("check") != msg.external_id or screens.found(later, key) is None:
                return
            if NAME not in later.areas:  # taken away while the check ran
                return
            await answer(later)

    ctx.after_commit(job)


def _ask_again(key: str, text_id: str, **fields: str) -> _Answer:
    """Say why the file is not taken and wait for another address; nothing is saved."""

    async def answer(ctx: ModuleContext) -> None:
        await ctx.set_focus(_ASK_STEP, {"key": key})
        await ctx.reply(text_id, buttons=(step.cancel(ctx, key),), **fields)

    return answer


def _cannot_open(key: str, error: StorageUnavailable) -> _Answer:
    """Say the file could not be opened (AD-072), or not checked just now (AD-073)."""
    return _ask_again(key, "AD-072" if isinstance(error, StorageRefused) else "AD-073")


async def _check_folder(key: str, new: str, task: TaskContext) -> _Answer:
    kind = _kind_of(task, key, FolderKind)
    try:
        facts = await kind.look(new)
    except StorageUnavailable as error:
        return _cannot_open(key, error)
    if facts is None or not facts.is_folder:
        return _ask_again(key, "AD-070")
    if refused := unusable(facts):
        return _ask_again(key, refused, name=shown_name(facts))

    async def answer(ctx: ModuleContext) -> None:
        await _confirm(ctx, key, new, f"{shown_name(facts)}\n{folder_url(new)}")

    return answer


async def _check_sheet(key: str, new: str, task: TaskContext) -> _Answer:
    kind = _kind_of(task, key, SheetKind)
    try:
        facts = await kind.look(new)
        if facts is None:
            return _ask_again(key, "AD-071")
        if refused := unusable(facts):
            return _ask_again(key, refused, name=shown_name(facts))
        tabs = list(await kind.tabs_of(new))
    except StorageUnavailable as error:
        return _cannot_open(key, error)

    async def answer(ctx: ModuleContext) -> None:
        await _show_options(
            ctx, {"key": key, "id": new, "name": shown_name(facts), "titles": tabs, "page": 0}
        )

    return answer


async def _check_tab(
    refusal: TabRefusal, key: str, value: dict[str, str], shown: str, task: TaskContext
) -> _Answer:
    try:
        refused = await refusal(task.transaction, value["spreadsheet_id"], value["tab"])
    except StorageUnavailable as error:
        return _cannot_open(key, error)
    if refused:
        return _ask_again(key, refused, tab=value["tab"])

    async def answer(ctx: ModuleContext) -> None:
        await _confirm(ctx, key, value, shown)

    return answer


async def _check_image(key: str, msg: InboundMessage, task: TaskContext) -> _Answer:
    kind = _kind_of(task, key, ImageKind)
    try:
        data = await kind.read(msg.channel, msg.attachments[0])
    except MediaUnavailable:
        data, why = None, "AD-073"
    else:
        why = "AD-607"

    async def answer(ctx: ModuleContext) -> None:
        if data is None:
            await ctx.set_focus(IMAGE_STEP, {"key": key})
            await ctx.reply(why, buttons=(step.cancel(ctx, key),))
            return
        _section, setting = step.of(ctx, key)
        if await screens.owner_only_refused(ctx, setting):
            return
        before = await kind.stored(ctx.conn)
        await kind.save(ctx.conn, data, ctx.person)
        detail = {
            "before": None if before is None else {"by": before[0], "at": before[1].isoformat()},
            "after": {"bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()},
        }
        await history.record(ctx, "setting_changed", key, detail)
        await ctx.set_focus(screens.VIEW_STEP, {})
        buttons = (*screens.sample_buttons(ctx, setting), screens.back(ctx))
        await ctx.reply("AD-077", buttons=buttons, setting=screens.title(ctx, setting))

    return answer


async def _show_options(ctx: ModuleContext, state: dict[str, Any]) -> None:
    """List one page of a choice's options or a file's tabs; typing one's name picks it too."""
    key, titles, page = str(state["key"]), list(state["titles"]), int(state["page"])
    if page * _PICK_PAGE_ROWS >= len(titles):
        page = 0
    # A page turn forgets a check still running: its preview would arrive over another list.
    kept = {name: held for name, held in state.items() if name != "check"}
    await ctx.set_focus(_PICK_STEP, {**kept, "page": page})
    start = page * _PICK_PAGE_ROWS
    rows = [
        Button(id=step.marked(f"{PREFIX}pick_{index}", state), title=titles[index])
        for index in range(start, min(start + _PICK_PAGE_ROWS, len(titles)))
    ]
    if len(titles) > _PICK_PAGE_ROWS:
        rows.append(Button(id=f"{PREFIX}more", title=ctx.texts[texts.MORE]))
    text_id = "AD-083" if "values" in state else "AD-074"
    await ctx.reply(text_id, buttons=(*rows, step.cancel(ctx, key)))


async def _take_option(ctx: ModuleContext, state: dict[str, Any], index: int, msg: InboundMessage) -> None:
    """Preview the option or the tab at ``index``."""
    key = str(state["key"])
    if "values" in state:
        await _confirm(ctx, key, state["values"][index])
        return
    value = {"spreadsheet_id": state["id"], "tab": state["titles"][index]}
    _section, setting = step.of(ctx, key)
    # A list opened before this release carries no file name.
    lines = (state.get("name"), screens.shown(ctx, setting, value))
    shown = "\n".join(line for line in lines if line)
    refusal = setting.kind.tab_refusal if isinstance(setting.kind, SheetKind) else None
    # The model's own refusal first: a tab of the book's file is never called merely "in use".
    if refusal is None or await step.tried(ctx, key, value) is step.REFUSED:
        await _confirm(ctx, key, value, shown)
        return
    await _check_later(ctx, msg, _PICK_STEP, state, partial(_check_tab, refusal, key, value, shown))


async def _take_title(ctx: ModuleContext, state: dict[str, Any], name: str, msg: InboundMessage) -> None:
    """Take a typed option or tab name, ignoring case."""
    titles = [str(title).casefold() for title in state["titles"]]
    if name.casefold() in titles:
        await _take_option(ctx, state, titles.index(name.casefold()), msg)
        return
    text_id = "AD-083" if "values" in state else "AD-075"
    await ctx.reply(text_id, buttons=(step.cancel(ctx, str(state["key"])),), tab=name[:40])


def on_card(ctx: ModuleContext) -> bool:
    """True while a setting's card is open: the one view screen that remembers its key."""
    return ctx.focus is not None and ctx.focus.step == CARD_STEP and "key" in ctx.focus.state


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
    if focus.step in records.TEXT_STEPS:
        await records.typed(ctx, text.strip())
        return
    if focus.step == _PICK_STEP:
        await _take_title(ctx, focus.state, text.strip(), msg)
        return
    if focus.step == CARD_STEP and type(pair[1].kind) not in _TYPED:
        # Picks, pictures, lists and actions need their buttons: say so, never drop the text (R-A42).
        if not isinstance(pair[1].kind, StatusKind):  # a read-only card has nothing to tap
            await ctx.reply(texts.TAP_CHANGE_FIRST, setting=screens.title(ctx, pair[1]))
        await screens.card(ctx, key)
        return
    await _TAKE[type(pair[1].kind)](ctx, key, text.strip(), msg)


async def _save(ctx: ModuleContext, key: str) -> None:
    """Store the previewed value (AD-077); an old "Guardar" only shows the card."""
    if (state := step.waiting(ctx, step.CONFIRM_STEP, key)) is None:
        await screens.card(ctx, key)
        return
    await lock_settings(ctx.conn)
    if "before" in state and (await step.current(ctx, key))[1] != state["before"]:
        await screens.card(ctx, key)  # someone else changed it: nothing of theirs is undone
        return
    value = state["value"]
    if (after := await step.tried(ctx, key, value)) is step.REFUSED:
        await _say_refused(ctx, key, (step.cancel(ctx, key),))
        return
    if await _owner_refused(ctx, key, after):
        return
    section, setting = step.of(ctx, key)
    original = await step.tried(ctx, key, None)
    row = None if after == original else StoredSetting(key, value, ctx.person, ctx.now)
    kept = section.change(key)
    if row is not None and kept is not None and section.value(key) == after:
        row = kept  # a save that changes nothing keeps who changed it and when (R-G50)
    await step.store(ctx, key, row, "setting_changed", {"before": section.value(key), "after": after})
    buttons = (*screens.sample_buttons(ctx, setting), screens.back(ctx))
    name = screens.title(ctx, setting)
    if setting.sample is not None and isinstance(setting.kind, ChoiceKind):
        await ctx.reply("AD-831", buttons=buttons, setting=name, value=screens.shown(ctx, setting, after))
        return
    await ctx.reply(_applies(setting.kind)[0], buttons=buttons, setting=name)


async def _ask_restore(ctx: ModuleContext, key: str) -> None:
    """Ask before going back to the original (AD-078)."""
    section, setting = step.of(ctx, key)
    if section.change(key) is None:
        await screens.card(ctx, key)
        return
    await ctx.set_focus(_RESTORE_STEP, {"key": key})
    buttons = (Button(id=f"{PREFIX}yes_{key}", title=ctx.texts["AD-114"]), step.cancel(ctx, key))
    await ctx.reply("AD-078", buttons=buttons, setting=screens.title(ctx, setting))


async def _restore(ctx: ModuleContext, key: str) -> None:
    """Remove the stored value (AD-079), unless the original now clashes with another setting."""
    if step.waiting(ctx, _RESTORE_STEP, key) is None:
        await screens.card(ctx, key)
        return
    await lock_settings(ctx.conn)
    if (after := await step.tried(ctx, key, None)) is step.REFUSED:
        await _say_refused(ctx, key, (screens.back(ctx),))
        return
    if await _owner_refused(ctx, key, after):  # the host file's original may be the paid one
        return
    section, setting = step.of(ctx, key)
    await step.store(ctx, key, None, "setting_restored", {"before": section.value(key), "after": after})
    restored = _applies(setting.kind)[1]
    buttons = (*screens.sample_buttons(ctx, setting), screens.back(ctx))
    await ctx.reply(restored, buttons=buttons, setting=screens.title(ctx, setting))


async def _sample(ctx: ModuleContext, key: str) -> None:
    """Send the module's sample with the settings in use, then the card again (R-E49)."""
    section, setting = step.of(ctx, key)
    if setting.sample is None:  # an old button of a module that no longer offers one
        await screens.card(ctx, key)
        return
    if await screens.owner_only_refused(ctx, setting):
        return
    try:
        document = await setting.sample.make(ctx.conn, section.current, ctx.texts)
    except SampleRefused as refused:
        await ctx.reply(refused.text_id, buttons=(screens.back_to_group(ctx, setting),), **refused.values)
        return
    await ctx.reply_file(setting.sample.caption, document)
    await screens.card(ctx, key)


async def _run(ctx: ModuleContext, key: str) -> None:
    """Do the job of an action row, record what it changed and tell the result (R-E50)."""
    _section, setting = step.of(ctx, key)
    if not isinstance(setting.kind, ActionKind):  # an old button of a row that is not one now
        await screens.card(ctx, key)
        return
    if await screens.owner_only_refused(ctx, setting):
        return
    await ctx.set_focus(screens.VIEW_STEP, {})
    done = await setting.kind.run(ctx.conn, ctx.person, ctx.texts)
    for changed, detail in done.changed.items():
        await history.record(ctx, "setting_changed", changed, dict(detail))
    await ctx.reply(done.text_id, buttons=(screens.back_to_group(ctx, setting),), **done.values)


_ACTIONS: dict[str, Callable[[ModuleContext, str], Awaitable[None]]] = {
    "cancel": screens.card,
    "edit": _ask,
    "save": _save,
    "orig": _ask_restore,
    "pdf": _sample,
    "run": _run,
    "yes": _restore,
    **pairs.ACTIONS,
    **records.ACTIONS,
}


#: The buttons that act on the one preview or list they were sent with.
_MARKED = frozenset({"save", "keep", "drop", "pick", "hit", "row", "agone"})


async def _show_current(ctx: ModuleContext, subject: str) -> None:
    """Show the card of the button's setting, else of the open one, else the groups."""
    opened = "" if ctx.focus is None else str(ctx.focus.state.get("key"))
    for key in (subject, opened):
        if screens.found(ctx, key) is not None:
            await screens.card(ctx, key)
            return
    await screens.home(ctx)


async def press(ctx: ModuleContext, button: str, msg: InboundMessage) -> None:
    """Answer any Ajustes button; one of an older preview or list only shows the card."""
    button, _, mark = button.partition(step.MARK)
    verb, _, subject = button.removeprefix(PREFIX).partition("_")
    if verb in _MARKED and not step.is_open(ctx, mark):
        await _show_current(ctx, subject)
        return
    if (action := _ACTIONS.get(verb)) is not None and (found := screens.found(ctx, subject)) is not None:
        # A read-only row has nothing to change: an old button only shows it again (E-D610).
        read_only = isinstance(found[1].kind, StatusKind) or (
            isinstance(found[1].kind, ActionKind) and verb != "run"
        )
        await (screens.card if read_only else action)(ctx, subject)
        return
    if (
        await pairs.press(ctx, verb, subject)
        or await records.press(ctx, verb, subject)
        or await picks.press(ctx, verb, subject)
    ):
        return
    focus = ctx.focus
    if focus is not None and focus.step == _PICK_STEP and screens.found(ctx, str(focus.state["key"])):
        state = focus.state
        if verb == "more":
            await _show_options(ctx, {**state, "page": state["page"] + 1})
            return
        if verb == "pick" and subject.isdecimal() and int(subject) < len(state["titles"]):
            await _take_option(ctx, state, int(subject), msg)
            return
    await screens.show(ctx, button)
