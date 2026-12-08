"""The Admin → Ajustes screens that show settings: the groups, a group and a card (R-A19).

Admin reads only what a module declares about a setting, never the module's model (E-D172).
Changing and restoring one is ``settings_change``.
"""

from collections.abc import Callable, Sequence
from typing import Any

from invoicebot.channels.base import BUTTON_DESCRIPTION_MAX, Button
from invoicebot.kernel.drive_links import folder_url, spreadsheet_url
from invoicebot.kernel.live_settings import (
    EXPENSES,
    FILES,
    MESSAGING,
    PURCHASES,
    SALES,
    SCHEDULES,
    ChoiceKind,
    DayKind,
    FolderKind,
    LiveSection,
    NumberKind,
    PairsKind,
    PercentKind,
    Setting,
    SettingKind,
    SheetKind,
    TextKind,
    TimeKind,
)
from invoicebot.kernel.registry import ModuleContext
from invoicebot.modules.admin import texts_es as texts
from invoicebot.modules.admin.origin import origin

PREFIX = "ad_s_"
HOME = f"{PREFIX}home"
_GROUP = f"{PREFIX}group_"
_PAGE = f"{PREFIX}page_"
_PAIRS_PAGE_ROWS = 8
#: Eight pairs of this length still fit a message with buttons.
_PAIR_SIDE_CHARS = 45
CARD = f"{PREFIX}card_"
#: Any ``ad_`` id the handler does not know shows the admin menu.
_TO_MENU = "ad_back"

#: A screen that asks for nothing: a command word is the command.
VIEW_STEP = "set_view"

#: Each group's name, in the order the groups are listed.
_GROUP_LABELS = {
    FILES: texts.FILES_GROUP,
    SCHEDULES: texts.SCHEDULES_GROUP,
    SALES: texts.SALES_GROUP,
    PURCHASES: texts.PURCHASES_GROUP,
    EXPENSES: texts.EXPENSES_GROUP,
    MESSAGING: texts.MESSAGING_GROUP,
}
#: How many characters of a folder id tell two folders apart on a row.
_FOLDER_END_CHARS = 6


def _folder(ctx: ModuleContext, kind: Any, value: Any) -> tuple[str, str]:  # noqa: ARG001  # one signature per kind
    return ctx.texts["AD-508"].format(end=str(value)[-_FOLDER_END_CHARS:]), folder_url(str(value))


def _sheet(ctx: ModuleContext, kind: Any, value: Any) -> tuple[str, str]:  # noqa: ARG001  # one signature per kind
    tab = ctx.texts["AD-507"].format(tab=value["tab"])
    return tab, f"{tab}\n{spreadsheet_url(value['spreadsheet_id'])}"


def _plain(ctx: ModuleContext, kind: Any, value: Any) -> tuple[str, str]:  # noqa: ARG001  # one signature per kind
    return str(value), str(value)


def _percent(ctx: ModuleContext, kind: Any, value: Any) -> tuple[str, str]:  # noqa: ARG001  # one signature per kind
    return f"{value}%", f"{value}%"


def _time(ctx: ModuleContext, kind: Any, value: Any) -> tuple[str, str]:  # noqa: ARG001  # one signature per kind
    hour_and_minute = str(value)[:5]  # a model's time is dumped with its seconds
    return hour_and_minute, hour_and_minute


def _choice(ctx: ModuleContext, kind: ChoiceKind, value: Any) -> tuple[str, str]:
    title = ctx.texts["AD-509"] if value is None else dict(kind.options(ctx.texts)).get(value, str(value))
    return title, title


def _count(ctx: ModuleContext, kind: Any, value: Any) -> tuple[str, str]:  # noqa: ARG001  # one signature per kind
    count = str(len(value)) if value else ctx.texts["AD-509"]
    return count, count


async def pair_lines(ctx: ModuleContext, kind: PairsKind, pairs: Sequence[Sequence[str]]) -> list[str]:
    """Each pair as "first → second", by name; an id no longer known shows as itself."""
    names = await kind.names(ctx.conn, [found for pair in pairs for found in pair])
    return [" → ".join(names.get(found, found)[:_PAIR_SIDE_CHARS] for found in pair) for pair in pairs]


async def _pairs_page(
    ctx: ModuleContext, setting: Setting, kind: PairsKind, value: Any, page: int
) -> tuple[str, list[Button]]:
    """One page of the pairs as the card's value, and the buttons that change the list."""
    value = value or []  # a model's list may be None
    if page * _PAIRS_PAGE_ROWS >= len(value):
        page = 0
    start = page * _PAIRS_PAGE_ROWS
    lines = await pair_lines(ctx, kind, value[start : start + _PAIRS_PAGE_ROWS])
    buttons = [Button(id=f"{PREFIX}add_{setting.key}", title=ctx.texts[texts.ADD])]
    if value:
        buttons.append(Button(id=f"{PREFIX}del_{setting.key}", title=ctx.texts[texts.REMOVE]))
    if len(value) > _PAIRS_PAGE_ROWS:
        more = f"{_PAGE}{page + 1}_{setting.key}"
        buttons.append(Button(id=more, title=ctx.texts[texts.MORE]))
    numbered = [f"{start + n}. {line}" for n, line in enumerate(lines, 1)]
    return "\n".join(numbered) or ctx.texts["AD-509"], buttons


#: Each kind's value as ``(on a row, on a card)``.
_SHOWN: dict[type[SettingKind], Callable[[ModuleContext, Any, Any], tuple[str, str]]] = {
    FolderKind: _folder,
    SheetKind: _sheet,
    NumberKind: _plain,
    DayKind: _plain,
    PercentKind: _percent,
    TextKind: _plain,
    TimeKind: _time,
    ChoiceKind: _choice,
    PairsKind: _count,
}


def shown(ctx: ModuleContext, setting: Setting, value: object) -> str:
    """``value`` of ``setting`` in full, as a card or a confirmation shows it."""
    return _SHOWN[type(setting.kind)](ctx, setting.kind, value)[1]


def back(ctx: ModuleContext, to: str = HOME) -> Button:
    """The "Volver" button that goes to ``to``."""
    return Button(id=to, title=ctx.texts["AD-104"])


def found(ctx: ModuleContext, key: str) -> tuple[LiveSection[Any], Setting] | None:
    """The setting called ``key`` and its section, or None when no module declares it now."""
    section = ctx.settings.section(key)
    return None if section is None else (section, section.items[key])


def settings_button(ctx: ModuleContext) -> Button | None:
    """The "Ajustes" row of the admin menu, or None when no module declares a setting (R-A2)."""
    return Button(id=HOME, title=ctx.texts[texts.SETTINGS]) if ctx.settings.items() else None


async def home(ctx: ModuleContext) -> None:
    """List the groups that hold a setting (AD-064)."""
    await ctx.set_focus(VIEW_STEP, {})
    present = {setting.group for setting in ctx.settings.items()}
    rows = tuple(
        Button(id=f"{_GROUP}{group}", title=ctx.texts[label])
        for group, label in _GROUP_LABELS.items()
        if group in present
    )
    await ctx.reply("AD-064", buttons=(*rows, back(ctx, _TO_MENU)))


async def group_screen(ctx: ModuleContext, group: str) -> None:
    """List a group's settings, each with its current value (AD-065, R-A19)."""
    await ctx.set_focus(VIEW_STEP, {})
    rows = []
    for setting in ctx.settings.items():
        if setting.group != group or (section := ctx.settings.section(setting.key)) is None:
            continue
        short = _SHOWN[type(setting.kind)](ctx, setting.kind, section.value(setting.key))[0]
        rows.append(
            Button(
                id=f"{CARD}{setting.key}",
                title=ctx.texts[setting.label],
                description=short[:BUTTON_DESCRIPTION_MAX],
            )
        )
    await ctx.reply("AD-065", buttons=(*rows, back(ctx)), group=ctx.texts[_GROUP_LABELS[group]])


async def card(ctx: ModuleContext, key: str, page: int = 0) -> None:
    """Show one setting: its value and whether it is the original (AD-066)."""
    if (pair := found(ctx, key)) is None:
        await home(ctx)
        return
    section, setting = pair
    await ctx.set_focus(VIEW_STEP, {})
    change = section.change(key)
    if isinstance(setting.kind, PairsKind):
        value, buttons = await _pairs_page(ctx, setting, setting.kind, section.value(key), page)
    else:
        value = shown(ctx, setting, section.value(key))
        buttons = [Button(id=f"{PREFIX}edit_{key}", title=ctx.texts[texts.CHANGE])]
    if change is not None:
        buttons.append(Button(id=f"{PREFIX}orig_{key}", title=ctx.texts["AD-111"]))
    state = ctx.texts["AD-501"] if change is None else await origin(ctx, change.changed_by, change.changed_at)
    await ctx.reply(
        "AD-066",
        buttons=(*buttons, back(ctx, f"{_GROUP}{setting.group}")),
        setting=ctx.texts[setting.label],
        state=state,
        value=value,
    )


async def show(ctx: ModuleContext, button: str) -> None:
    """Answer a button that shows something; one for something that is gone shows the groups."""
    if button.startswith(CARD):
        await card(ctx, button.removeprefix(CARD))
        return
    page, _, key = button.removeprefix(_PAGE).partition("_")
    if button.startswith(_PAGE) and page.isdecimal():
        await card(ctx, key, int(page))
        return
    group = button.removeprefix(_GROUP)
    listed = group in _GROUP_LABELS  # the notices' routes are edited in Avisos (R-Q6)
    if button.startswith(_GROUP) and listed and any(item.group == group for item in ctx.settings.items()):
        await group_screen(ctx, group)
        return
    await home(ctx)
