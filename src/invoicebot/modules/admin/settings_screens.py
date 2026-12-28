"""The Admin → Ajustes screens that show settings: the groups, a group and a card (R-A19).

Admin reads only what a module declares about a setting, never the module's model (E-D172).
Changing and restoring one is ``settings_change``.
"""

from collections.abc import Callable, Sequence
from typing import Any

from invoicebot.channels.base import BUTTON_DESCRIPTION_MAX, Button
from invoicebot.kernel.drive_links import folder_url, spreadsheet_url
from invoicebot.kernel.live_settings import (
    ACCOUNTS,
    COMPANY,
    EXPENSES,
    EXPORTS,
    FILES,
    MESSAGING,
    PACKING_DESIGN,
    PURCHASES,
    SALES,
    SCHEDULES,
    AccountKind,
    ActionKind,
    AnexoKind,
    ChoiceKind,
    DayKind,
    FolderKind,
    ImageKind,
    LiveSection,
    NumberKind,
    PairsKind,
    PercentKind,
    PicksKind,
    Setting,
    SettingKind,
    SheetKind,
    StatusKind,
    TextKind,
    TimeKind,
)
from invoicebot.kernel.registry import ModuleContext
from invoicebot.kernel.setting_store import StoredSetting
from invoicebot.modules.admin import history
from invoicebot.modules.admin import texts_es as texts
from invoicebot.modules.admin.limits import LIST_ROWS
from invoicebot.modules.admin.origin import origin

PREFIX = "ad_s_"
HOME = f"{PREFIX}home"
HOME_MORE = f"{PREFIX}homemore"
_GROUP = f"{PREFIX}group_"
_PAGE = f"{PREFIX}page_"
_GROUP_PAGE = f"{PREFIX}grouppage_"
_PAIRS_PAGE_ROWS = 8
#: One less than the pairs: with "Más", the original and "Volver" a WhatsApp list holds 10 rows.
PICKS_PAGE_ROWS = 7
#: Eight pairs of this length still fit a message with buttons.
_PAIR_SIDE_CHARS = 45
#: Eight anexos with addresses of this length still fit a message with buttons.
_ADDRESS_CHARS = 90
CARD = f"{PREFIX}card_"
#: Any ``ad_`` id the handler does not know shows the admin menu.
_TO_MENU = "ad_back"
#: The "Google" row of Ajustes; its screen is ``google_screen`` (R-K44).
GOOGLE_HOME = "ad_g_home"
#: The "Captura" row of Ajustes; its screen is ``capture_screen`` (Q48).
CAPTURE_HOME = "ad_c_home"

#: A screen that asks for nothing: a command word is the command.
VIEW_STEP = "set_view"

#: Each group's name, in the order the groups are listed.
_GROUP_LABELS = {
    FILES: texts.FILES_GROUP,
    SCHEDULES: texts.SCHEDULES_GROUP,
    COMPANY: texts.COMPANY_GROUP,
    ACCOUNTS: texts.ACCOUNTS_GROUP,
    SALES: texts.SALES_GROUP,
    PURCHASES: texts.PURCHASES_GROUP,
    EXPENSES: texts.EXPENSES_GROUP,
    EXPORTS: texts.EXPORTS_GROUP,
    PACKING_DESIGN: texts.PACKING_DESIGN_GROUP,
    MESSAGING: texts.MESSAGING_GROUP,
}
#: How many characters of a folder id tell two folders apart on a row.
_FOLDER_END_CHARS = 6


def _folder(ctx: ModuleContext, kind: Any, value: Any) -> tuple[str, str]:  # noqa: ARG001  # one signature per kind
    return ctx.texts["AD-508"].format(end=str(value)[-_FOLDER_END_CHARS:]), folder_url(str(value))


def _sheet(ctx: ModuleContext, kind: Any, value: Any) -> tuple[str, str]:  # noqa: ARG001  # one signature per kind
    tab = ctx.texts["AD-507"].format(tab=value["tab"])
    return tab, f"{tab}\n{spreadsheet_url(value['spreadsheet_id'])}"


def _plain(ctx: ModuleContext, kind: Any, value: Any) -> tuple[str, str]:
    if value == "" and isinstance(kind, TextKind) and kind.falta_if_empty:
        word = ctx.texts[texts.VALUE_MISSING]
        return word, word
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


def _action(ctx: ModuleContext, kind: ActionKind, value: Any) -> tuple[str, str]:  # noqa: ARG001  # one signature per kind
    text = ctx.texts[kind.describe]
    return text, text


def _status(ctx: ModuleContext, kind: StatusKind, value: Any) -> tuple[str, str]:  # noqa: ARG001  # one signature per kind
    word = ctx.texts[texts.VALUE_SET if kind.put() else texts.VALUE_MISSING]
    return word, word


def _picks(ctx: ModuleContext, kind: Any, value: Any) -> tuple[str, str]:
    words = ctx.texts["AD-512"] if value is None else _count(ctx, kind, value)[0]
    return words, words


async def _picks_page(
    ctx: ModuleContext, setting: Setting, kind: PicksKind, value: Any, page: int
) -> tuple[str, list[Button]]:
    """The marked names as the card's value, and one button per option that adds or removes it."""
    options = list(await kind.options(ctx.conn))
    marked = set(await kind.defaults(ctx.conn) if value is None else value)
    if page * PICKS_PAGE_ROWS >= len(options):
        page = 0
    start = page * PICKS_PAGE_ROWS
    buttons = [
        Button(
            id=f"{PREFIX}{'pout' if found in marked else 'pin'}{found}_{setting.key}",
            title=f"✓ {name}" if found in marked else name,
        )
        for found, name in options[start : start + PICKS_PAGE_ROWS]
    ]
    if len(options) > PICKS_PAGE_ROWS:
        buttons.append(Button(id=f"{_PAGE}{page + 1}_{setting.key}", title=ctx.texts[texts.MORE]))
    names = [name for found, name in options if found in marked]
    return "\n".join(names) or ctx.texts["AD-509"], buttons


def _account(ctx: ModuleContext, kind: Any, value: Any) -> tuple[str, str]:  # noqa: ARG001  # one signature per kind
    state = ctx.texts["AD-510" if value["active"] else "AD-511"]
    mail = ctx.texts[texts.BY_MAIL_YES if value["by_mail"] else texts.BY_MAIL_NO]
    full = ctx.texts["AD-605"].format(name=value["name"], sheet_code=value["sheet_code"], state=state)
    return f"{value['name']} · {state}", f"{full}\n{mail}"


def _anexos(ctx: ModuleContext, kind: Any, value: Any) -> tuple[str, str]:
    lines = [f"{anexo['code']} · {anexo['address'][:_ADDRESS_CHARS]}" for anexo in value]
    return _count(ctx, kind, value)[0], "\n".join(lines) or ctx.texts["AD-509"]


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
    PicksKind: _picks,
    AccountKind: _account,
    AnexoKind: _anexos,
    StatusKind: _status,
    ActionKind: _action,
}


def shown(ctx: ModuleContext, setting: Setting, value: object) -> str:
    """``value`` of ``setting`` in full, as a card or a confirmation shows it."""
    return _SHOWN[type(setting.kind)](ctx, setting.kind, value)[1]


def title(ctx: ModuleContext, setting: Setting) -> str:
    """The setting's name, with the code of its item when it has one."""
    return ctx.texts[setting.label].format(code=setting.code)


def _change_buttons(ctx: ModuleContext, setting: Setting, value: Any) -> list[Button]:
    """The buttons that change a setting which is not a list of pairs."""

    def button(verb: str, label: str) -> Button:
        return Button(id=f"{PREFIX}{verb}_{setting.key}", title=ctx.texts[label])

    if isinstance(setting.kind, AccountKind):
        switch = ("off", texts.TURN_OFF) if value["active"] else ("on", texts.TURN_ON)
        mail = ("bymailoff", texts.BY_MAIL_OFF) if value["by_mail"] else ("bymailon", texts.BY_MAIL_ON)
        return [
            button("name", texts.ACCOUNT_NAME),
            button("code", texts.ACCOUNT_CODE),
            button(*switch),
            button(*mail),
        ]
    if isinstance(setting.kind, StatusKind):
        return []  # read only (E-D610)
    if isinstance(setting.kind, ActionKind):
        return [button("run", texts.RUN)]
    if isinstance(setting.kind, AnexoKind):
        remove = [button("adel", texts.REMOVE)] if value else []
        return [button("anew", texts.ADD), *remove]
    return [button("edit", texts.CHANGE)]


def sample_buttons(ctx: ModuleContext, setting: Setting) -> list[Button]:
    """ "Ver PDF", for a setting whose module can show it (R-E49)."""
    if setting.sample is None:
        return []
    return [Button(id=f"{PREFIX}pdf_{setting.key}", title=ctx.texts["AD-832"])]


def back(ctx: ModuleContext, to: str = HOME) -> Button:
    """The "Volver" button that goes to ``to``."""
    return Button(id=to, title=ctx.texts["AD-104"])


def back_to_group(ctx: ModuleContext, setting: Setting) -> Button:
    """The "Volver" button of ``setting``'s card: to its group."""
    return back(ctx, f"{_GROUP}{setting.group}")


def found(ctx: ModuleContext, key: str) -> tuple[LiveSection[Any], Setting] | None:
    """The setting called ``key`` and its section, or None when no module declares it now."""
    section = ctx.settings.section(key)
    return None if section is None else (section, section.items[key])


def settings_button(ctx: ModuleContext) -> Button | None:
    """The "Ajustes" row of the admin menu, or None when no module declares a setting (R-A2)."""
    return Button(id=HOME, title=ctx.texts[texts.SETTINGS]) if ctx.settings.items() else None


async def home(ctx: ModuleContext, *, later: bool = False) -> None:
    """List the groups that hold a setting (AD-064), then "Historial" for the owner.

    When they do not all fit one list with "Volver", "Más" shows the rest on a second one.
    """
    await ctx.set_focus(VIEW_STEP, {})
    present = {setting.group for setting in ctx.settings.items()}
    rows = [
        Button(id=f"{_GROUP}{group}", title=ctx.texts[label])
        for group, label in _GROUP_LABELS.items()
        if group in present
    ]
    rows.append(Button(id=GOOGLE_HOME, title=ctx.texts["AD-813"]))
    rows.append(Button(id=CAPTURE_HOME, title=ctx.texts[texts.CAPTURE]))
    log = history.button(ctx)
    rows += [log] if log else []
    leave = back(ctx, HOME if later else _TO_MENU)
    if len(rows) + 1 > LIST_ROWS:
        cut = LIST_ROWS - 2
        more = Button(id=HOME_MORE, title=ctx.texts[texts.MORE])
        rows, leave = (rows[cut:], leave) if later else ([*rows[:cut], more], leave)
    await ctx.reply("AD-064", buttons=(*rows, leave))


async def _picture(ctx: ModuleContext, kind: ImageKind) -> tuple[str, str]:
    """Whether there is a picture, and where it came from (R-E39)."""
    if (stored := await kind.stored(ctx.conn)) is None:
        return ctx.texts["AD-608"], ctx.texts["AD-501"]
    return ctx.texts["AD-609"], await origin(ctx, *stored)


async def group_screen(ctx: ModuleContext, group: str, page: int = 0) -> None:
    """List a group's settings, each with its current value (AD-065, R-A19).

    A group that does not fit one list with "Volver" is shown in pages, each ending in "Más".
    """
    await ctx.set_focus(VIEW_STEP, {})
    rows = []
    for setting in ctx.settings.items():
        if setting.group != group or (section := ctx.settings.section(setting.key)) is None:
            continue
        if isinstance(setting.kind, ImageKind):
            short = (await _picture(ctx, setting.kind))[0]
        else:
            short = _SHOWN[type(setting.kind)](ctx, setting.kind, section.value(setting.key))[0]
        rows.append(
            Button(
                id=f"{CARD}{setting.key}",
                title=title(ctx, setting),
                description=short[:BUTTON_DESCRIPTION_MAX],
            )
        )
    leave = back(ctx)
    if len(rows) + 1 > LIST_ROWS:
        size = LIST_ROWS - 2
        page = page if page * size < len(rows) else 0
        pages = -(-len(rows) // size)
        more = Button(id=f"{_GROUP_PAGE}{(page + 1) % pages}_{group}", title=ctx.texts[texts.MORE])
        rows = [*rows[page * size : (page + 1) * size], more]
    await ctx.reply("AD-065", buttons=(*rows, leave), group=ctx.texts[_GROUP_LABELS[group]])


async def owner_only_refused(ctx: ModuleContext, setting: Setting) -> bool:
    """Say AD-156 and return True when only the owner may change ``setting`` (R-W5)."""
    if not setting.owner_only or ctx.role == "owner":
        return False
    await ctx.reply("AD-156", buttons=(back_to_group(ctx, setting),), setting=ctx.texts[setting.label])
    return True


async def card(ctx: ModuleContext, key: str, page: int = 0, saved: StoredSetting | None = None) -> None:
    """Show one setting: its value and whether it is the original (AD-066).

    ``saved`` is a change stored by this message, which is in use only once it commits.
    """
    if (pair := found(ctx, key)) is None:
        await home(ctx)
        return
    section, setting = pair
    await ctx.set_focus(VIEW_STEP, {"key": key})  # typed text then means "Cambiar" first
    change = saved or section.change(key)
    state = ctx.texts["AD-501"] if change is None else await origin(ctx, change.changed_by, change.changed_at)
    if isinstance(setting.kind, ImageKind):
        value, state = await _picture(ctx, setting.kind)
        buttons = _change_buttons(ctx, setting, None)
    elif isinstance(setting.kind, ActionKind):
        value, state = ctx.texts[setting.kind.describe], ctx.texts[texts.ACTION]
        buttons = _change_buttons(ctx, setting, None)
    elif isinstance(setting.kind, PairsKind):
        value, buttons = await _pairs_page(ctx, setting, setting.kind, section.value(key), page)
    elif isinstance(setting.kind, PicksKind):
        picked = section.value(key) if saved is None else saved.value
        value, buttons = await _picks_page(ctx, setting, setting.kind, picked, page)
    else:
        value = shown(ctx, setting, section.value(key))
        buttons = _change_buttons(ctx, setting, section.value(key))
    buttons += sample_buttons(ctx, setting)
    if change is not None:
        buttons.append(Button(id=f"{PREFIX}orig_{key}", title=ctx.texts["AD-111"]))
    await ctx.reply(
        "AD-066",
        buttons=(*buttons, back_to_group(ctx, setting)),
        setting=title(ctx, setting),
        state=state,
        value=value,
    )


async def show(ctx: ModuleContext, button: str) -> None:
    """Answer a button that shows something; one for something that is gone shows the groups."""
    if button == HOME_MORE:
        await home(ctx, later=True)
        return
    if button.startswith(history.PREFIX):
        await history.show(ctx, history.page_of(button), back(ctx))
        return
    if button.startswith(CARD):
        await card(ctx, button.removeprefix(CARD))
        return
    page, _, key = button.removeprefix(_PAGE).partition("_")
    if button.startswith(_PAGE) and page.isdecimal():
        await card(ctx, key, int(page))
        return
    if button.startswith(_GROUP_PAGE):
        number, _, group = button.removeprefix(_GROUP_PAGE).partition("_")
        if number.isdecimal() and group in _GROUP_LABELS:
            await group_screen(ctx, group, int(number))
            return
    group = button.removeprefix(_GROUP)
    listed = group in _GROUP_LABELS  # the notices' routes are edited in Avisos (R-Q6)
    if button.startswith(_GROUP) and listed and any(item.group == group for item in ctx.settings.items()):
        await group_screen(ctx, group)
        return
    await home(ctx)
