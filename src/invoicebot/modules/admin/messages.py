"""Admin → Mensajes: find an ERP text and read it (admin spec R-A9 to R-A11).

Every title and sentence comes from ``ctx.texts``, so these screens can be reworded too. Typed
text searches; the focus keeps which list is open, so "Más" shows its next page.
"""

from typing import Any
from zoneinfo import ZoneInfo

from invoicebot.channels.base import Button
from invoicebot.kernel import store
from invoicebot.kernel.registry import ModuleContext
from invoicebot.kernel.text_check import fields
from invoicebot.modules.admin.message_search import search

PREFIX = "ad_m_"
HOME = f"{PREFIX}home"
_CHANGED = f"{PREFIX}changed"
_AREAS = f"{PREFIX}areas"
_MORE = f"{PREFIX}more"
_AREA = f"{PREFIX}area_"
_CARD = f"{PREFIX}card_"
#: Any ``ad_`` id the handler does not know shows the admin menu.
_TO_MENU = "ad_back"

SEARCH_STEP = "msg_search"
#: The steps where typed text is the answer, even "gastos" (R-A23).
TEXT_STEPS = frozenset({SEARCH_STEP})

_PAGE_ROWS = 8
_TITLE_MAX_CHARS = 20
_QUERY_SHOWN_CHARS = 40


def _button(ctx: ModuleContext, button_id: str, label_id: str) -> Button:
    return Button(id=button_id, title=ctx.texts[label_id])


def _back(ctx: ModuleContext, to: str = HOME) -> Button:
    return _button(ctx, to, "AD-104")


async def home(ctx: ModuleContext) -> None:
    """Ask for a word or a code (AD-039)."""
    await ctx.set_focus(SEARCH_STEP, {})
    buttons = (_button(ctx, _CHANGED, "AD-106"), _button(ctx, _AREAS, "AD-107"), _back(ctx, _TO_MENU))
    await ctx.reply("AD-039", buttons=buttons)


async def press(ctx: ModuleContext, button: str) -> None:
    """Answer a Mensajes button; one for something that no longer exists shows the home."""
    if button == _CHANGED:
        await _show_list(ctx, {"list": "changed"})
    elif button == _AREAS:
        await _show_areas(ctx)
    elif button.startswith(_AREA):
        await _show_list(ctx, {"list": "area", "prefix": button.removeprefix(_AREA)})
    elif button == _MORE and ctx.focus is not None and "list" in ctx.focus.state:
        state = ctx.focus.state
        await _show_list(ctx, {**state, "page": state.get("page", 0) + 1})
    elif (text_id := button.removeprefix(_CARD)) in ctx.texts:
        await _show_card(ctx, text_id)
    else:
        await home(ctx)


async def typed(ctx: ModuleContext, text: str) -> None:
    """Search for what was typed; an exact code opens its card."""
    query = text.strip()
    found = search(ctx.texts, query)
    if len(found) == 1 and found[0].casefold() == query.casefold():
        await _show_card(ctx, found[0])
        return
    await _show_list(ctx, {"list": "search", "query": query})


async def _show_areas(ctx: ModuleContext) -> None:
    """List the catalogs of the enabled modules by area name (AD-045)."""
    await ctx.set_focus(SEARCH_STEP, {})
    rows = [Button(id=f"{_AREA}{c.prefix}", title=c.title) for c in ctx.texts.catalogs]
    await ctx.reply("AD-045", buttons=(*rows, _back(ctx)))


async def _show_list(ctx: ModuleContext, state: dict[str, object]) -> None:
    """Show one page of the search results, the changed texts or one area's texts."""
    values: dict[str, Any] = {}
    if state["list"] == "search":
        query = str(state["query"])
        found = search(ctx.texts, query)
        text_id = "AD-040" if found else "AD-042"
        values["query"] = query[:_QUERY_SHOWN_CHARS]
    elif state["list"] == "changed":
        found = ctx.texts.changed()
        text_id = "AD-044" if found else "AD-043"
    else:
        catalog = next((c for c in ctx.texts.catalogs if c.prefix == state["prefix"]), None)
        if catalog is None:
            await home(ctx)
            return
        found = sorted(catalog.entries)
        text_id = "AD-046"
        values["area"] = catalog.title
    page = int(str(state.get("page", 0)))
    if page * _PAGE_ROWS >= len(found):
        page = 0
    await ctx.set_focus(SEARCH_STEP, {**state, "page": page})
    rows = [_row(ctx, found_id) for found_id in found[page * _PAGE_ROWS : (page + 1) * _PAGE_ROWS]]
    if len(found) > (page + 1) * _PAGE_ROWS:
        rows.append(_button(ctx, _MORE, "AD-109"))
    await ctx.reply(text_id, buttons=(*rows, _back(ctx)), count=len(found), **values)


def _row(ctx: ModuleContext, text_id: str) -> Button:
    """The id and the start of its text, as much as a row title holds."""
    title = f"{text_id} {' '.join(ctx.texts[text_id].split())}"[:_TITLE_MAX_CHARS]
    return Button(id=f"{_CARD}{text_id}", title=title.rstrip())


def _preview(ctx: ModuleContext, text_id: str, template: str) -> str:
    """``template`` filled with the made-up examples of ``text_id``."""
    examples = {name: ctx.texts.sample(text_id, name)[1] for name in fields(template)}
    return template.format(**examples)


async def _show_card(ctx: ModuleContext, text_id: str) -> None:
    """Send the text as it looks (AD-041), then its card (AD-047)."""
    await ctx.set_focus(SEARCH_STEP, {})
    template = ctx.texts[text_id]
    await ctx.reply("AD-041", preview=_preview(ctx, text_id, template))
    catalog = next(c for c in ctx.texts.catalogs if text_id in c.entries)
    buttons = [_button(ctx, f"{PREFIX}edit_{text_id}", "AD-110")]
    if ctx.texts.change_of(text_id) is not None:
        buttons.append(_button(ctx, f"{PREFIX}orig_{text_id}", "AD-111"))
    await ctx.reply(
        "AD-047",
        buttons=(*buttons, _back(ctx)),
        code=text_id,
        area=catalog.title,
        state=await _origin(ctx, text_id),
        text=template,
        notes=_notes(ctx, text_id),
    )


async def _origin(ctx: ModuleContext, text_id: str) -> str:
    """ "original", or who changed the text and when (AD-501, AD-502)."""
    change = ctx.texts.change_of(text_id)
    if change is None:
        return ctx.texts["AD-501"]
    names = {person.profile_id: person.display_name for person in await store.list_people(ctx.conn)}
    day = change.changed_at.astimezone(ZoneInfo(ctx.timezone)).strftime("%d/%m")
    return ctx.texts["AD-502"].format(date=day, name=names.get(change.changed_by, change.changed_by))


def _notes(ctx: ModuleContext, text_id: str) -> str:
    """What the bot fills in for each placeholder, or nothing (AD-503)."""
    default = ctx.texts.default(text_id)
    names = sorted(fields(default), key=lambda name: default.index(f"{{{name}}}"))
    if not names:
        return ""
    meanings = "; ".join(f"{{{name}}} {ctx.texts.sample(text_id, name)[0]}" for name in names)
    return ctx.texts["AD-503"].format(list=meanings)
