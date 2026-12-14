"""The Admin → Mensajes screens: find an ERP text, read it, change it (admin spec R-A9 to R-A13).

Every title and sentence comes from ``ctx.texts``, so these screens can be reworded too. Typed
text searches, or is the new wording once "Cambiar" asked for it. Nothing is stored before
"Guardar"; the focus keeps which list is open and which change waits.
"""

from collections.abc import Awaitable, Callable
from typing import Any

from invoicebot.channels.base import Button
from invoicebot.kernel.registry import ModuleContext
from invoicebot.kernel.text_check import (
    EMAIL_BODY,
    EMAIL_SUBJECT,
    LABEL,
    MENU_DESCRIPTION,
    SHEET_ROW,
    SIGNATURE,
    Problem,
    ProblemKind,
    check_edit,
    fields,
)
from invoicebot.kernel.text_store import StoredText, delete_text, lock_texts, save_text, stored_texts
from invoicebot.kernel.texts import LiveTexts
from invoicebot.modules.admin import history, texts_es
from invoicebot.modules.admin.limits import LIST_ROWS, TITLE_MAX_CHARS
from invoicebot.modules.admin.message_search import search
from invoicebot.modules.admin.origin import origin
from invoicebot.modules.admin.settings_step import MARK, is_open, marked

PREFIX = "ad_m_"
HOME = f"{PREFIX}home"
_CHANGED = f"{PREFIX}changed"
_AREAS = f"{PREFIX}areas"
_MORE = f"{PREFIX}more"
_AREA = f"{PREFIX}area_"
_CARD = f"{PREFIX}card_"
_KIND = f"{PREFIX}kind_"
#: The lists of the texts that are written outside the chat: their label and kinds (R-A28).
_KIND_LISTS = {
    "mail": (texts_es.MAIL_TEXTS, (EMAIL_SUBJECT, EMAIL_BODY, SIGNATURE)),
    "sheet": (texts_es.SHEET_TEXTS, (SHEET_ROW,)),
}
#: Any ``ad_`` id the handler does not know shows the admin menu.
_TO_MENU = "ad_back"

SEARCH_STEP = "msg_search"
_EDIT_STEP = "msg_edit"
_CONFIRM_STEP = "msg_confirm"
_RESTORE_STEP = "msg_restore"
#: A screen that asks for nothing: typed text still searches, but a command word is the command.
_VIEW_STEP = "msg_view"
#: The steps where typed text is the answer, even "gastos" (R-A23).
TEXT_STEPS = frozenset({SEARCH_STEP, _EDIT_STEP, _CONFIRM_STEP})
#: Every Mensajes step.
STEPS = TEXT_STEPS | {_RESTORE_STEP, _VIEW_STEP}

_PAGE_ROWS = 8
_QUERY_SHOWN_CHARS = 40


def _button(ctx: ModuleContext, button_id: str, label_id: str) -> Button:
    return Button(id=button_id, title=ctx.texts[label_id])


def _back(ctx: ModuleContext, to: str = HOME) -> Button:
    return _button(ctx, to, "AD-104")


async def home(ctx: ModuleContext) -> None:
    """Ask for a word or a code (AD-039)."""
    await ctx.set_focus(SEARCH_STEP, {})
    lists = [
        _button(ctx, f"{_KIND}{name}", label)
        for name, (label, _) in _KIND_LISTS.items()
        if _of_kind(ctx.texts, name)
    ]
    buttons = (_button(ctx, _CHANGED, "AD-106"), _button(ctx, _AREAS, "AD-107"), *lists, _back(ctx, _TO_MENU))
    await ctx.reply("AD-039", buttons=buttons)


def _of_kind(texts: LiveTexts, name: str) -> list[str]:
    """The ids of the kinds of list ``name``, by catalog and then id."""
    kinds = _KIND_LISTS[name][1]
    ids = (text_id for catalog in texts.catalogs for text_id in sorted(catalog.entries))
    return [text_id for text_id in ids if texts.kind(text_id) in kinds]


async def press(ctx: ModuleContext, button: str) -> None:
    """Answer a Mensajes button; one for something that no longer exists shows the home."""
    verb, _, subject = button.removeprefix(PREFIX).partition("_")
    subject, _, mark = subject.partition(MARK)
    if verb == "save" and subject in ctx.texts:
        await _save(ctx, subject, mark)
    elif (action := _ACTIONS.get(verb)) is not None and subject in ctx.texts:
        await action(ctx, subject)
    elif button == _CHANGED:
        await _show_list(ctx, {"list": "changed"})
    elif button == _AREAS:
        await _show_areas(ctx)
    elif button.startswith(_KIND) and subject in _KIND_LISTS and _of_kind(ctx.texts, subject):
        await _show_list(ctx, {"list": "kind", "name": subject})
    elif button.startswith(_AREA):
        await _show_list(ctx, {"list": "area", "prefix": button.removeprefix(_AREA)})
    elif button == _MORE and ctx.focus is not None and "list" in ctx.focus.state:
        state = ctx.focus.state
        page = state.get("page", 0) + 1
        if state["list"] == "areas":
            await _show_areas(ctx, page)
        else:
            await _show_list(ctx, {**state, "page": page})
    else:
        await home(ctx)


async def typed(ctx: ModuleContext, text: str) -> None:
    """Take the new wording when one was asked for; else search, and an exact code opens its card."""
    focus = ctx.focus
    if focus is not None and focus.step in (_EDIT_STEP, _CONFIRM_STEP):
        text_id = str(focus.state.get("id"))
        if text_id in ctx.texts:
            await _take_text(ctx, text_id, text.strip())
            return
    query = text.strip()
    found = search(ctx.texts, query)
    if len(found) == 1 and found[0].casefold() == query.casefold():
        await _show_card(ctx, found[0])
        return
    await _show_list(ctx, {"list": "search", "query": query})


async def _show_areas(ctx: ModuleContext, page: int = 0) -> None:
    """List the catalogs of the enabled modules by area name (AD-045).

    Catalogs that do not fit one list with "Volver" are shown in pages, as the texts are (R-A10).
    """
    rows = [Button(id=f"{_AREA}{c.prefix}", title=c.title) for c in ctx.texts.catalogs]
    state: dict[str, object] = {}
    if len(rows) + 1 > LIST_ROWS:
        page = page if page * _PAGE_ROWS < len(rows) else 0
        state = {"list": "areas", "page": page}
        more = [_button(ctx, _MORE, "AD-109")] if len(rows) > (page + 1) * _PAGE_ROWS else []
        rows = [*rows[page * _PAGE_ROWS : (page + 1) * _PAGE_ROWS], *more]
    await ctx.set_focus(_VIEW_STEP, state)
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
    elif state["list"] == "kind":
        name = str(state["name"])
        found = _of_kind(ctx.texts, name)
        text_id = "AD-046"
        values["area"] = ctx.texts[_KIND_LISTS[name][0]]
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
    step = SEARCH_STEP if state["list"] == "search" else _VIEW_STEP
    await ctx.set_focus(step, {**state, "page": page})
    rows = [_row(ctx, found_id) for found_id in found[page * _PAGE_ROWS : (page + 1) * _PAGE_ROWS]]
    if len(found) > (page + 1) * _PAGE_ROWS:
        rows.append(_button(ctx, _MORE, "AD-109"))
    await ctx.reply(text_id, buttons=(*rows, _back(ctx)), count=len(found), **values)


def _row(ctx: ModuleContext, text_id: str) -> Button:
    """The id and the start of its text, as much as a row title holds."""
    title = f"{text_id} {' '.join(ctx.texts[text_id].split())}"[:TITLE_MAX_CHARS]
    return Button(id=f"{_CARD}{text_id}", title=title.rstrip())


def _preview(ctx: ModuleContext, text_id: str, template: str) -> str:
    """``template`` filled with the made-up examples of ``text_id``."""
    examples = {name: ctx.texts.sample(text_id, name)[1] for name in fields(template)}
    return template.format(**examples)


async def _show_card(ctx: ModuleContext, text_id: str) -> None:
    """Send the text as it looks (AD-041), then its card (AD-047)."""
    await ctx.set_focus(_VIEW_STEP, {})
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
        state=await _state_of(ctx, text_id),
        text=template,
        notes=_notes(ctx, text_id),
    )


async def _state_of(ctx: ModuleContext, text_id: str) -> str:
    """ "original", or who changed the text and when (AD-501, AD-502)."""
    change = ctx.texts.change_of(text_id)
    if change is None:
        return ctx.texts["AD-501"]
    return await origin(ctx, change.changed_by, change.changed_at)


def _notes(ctx: ModuleContext, text_id: str) -> str:
    """What the bot fills in for each placeholder, or nothing (AD-503)."""
    names = _placeholders(ctx, text_id)
    if not names:
        return ""
    meanings = "; ".join(f"{{{name}}} {ctx.texts.sample(text_id, name)[0]}" for name in names)
    return ctx.texts["AD-503"].format(list=meanings)


def _joined(names: list[str]) -> str:
    """``{a}, {b} y {c}``."""
    braced = [f"{{{name}}}" for name in names]
    return " y ".join(filter(None, [", ".join(braced[:-1]), braced[-1]]))


def _placeholders(ctx: ModuleContext, text_id: str) -> list[str]:
    """The placeholders of the default, in the order they appear."""
    default = ctx.texts.default(text_id)
    return sorted(fields(default), key=lambda name: default.index(f"{{{name}}}"))


def _check(texts: LiveTexts, text_id: str, new: str) -> Problem | None:
    taken = texts.other_labels(text_id) if texts.kind(text_id) is LABEL else ()
    return check_edit(texts.default(text_id), new, texts.kind(text_id), taken)


async def _locked_texts(ctx: ModuleContext) -> LiveTexts:
    """The texts as the database has them, held until commit: another admin may just have saved one."""
    await lock_texts(ctx.conn)
    texts = LiveTexts(ctx.texts.catalogs)
    texts.load(await stored_texts(ctx.conn))
    return texts


async def _ask_text(ctx: ModuleContext, text_id: str) -> None:
    """Ask for the new wording, naming the placeholders to keep (AD-048, AD-049)."""
    await ctx.set_focus(_EDIT_STEP, {"id": text_id})
    cancel = (_button(ctx, f"{PREFIX}cancel_{text_id}", "AD-113"),)
    names = _placeholders(ctx, text_id)
    if names:
        await ctx.reply("AD-048", buttons=cancel, placeholders=_joined(names))
    else:
        await ctx.reply("AD-049", buttons=cancel)


async def _take_text(ctx: ModuleContext, text_id: str, new: str) -> None:
    """Preview a valid wording (AD-050), or say what is wrong and wait for another."""
    problem = _check(ctx.texts, text_id, new)
    if problem is not None:
        await _refuse(ctx, text_id, problem, new)
        return
    state = {"id": text_id, "new": new}
    await ctx.set_focus(_CONFIRM_STEP, state)
    buttons = (
        _button(ctx, marked(f"{PREFIX}save_{text_id}", state), "AD-112"),
        _button(ctx, f"{PREFIX}edit_{text_id}", "AD-110"),
        _button(ctx, f"{PREFIX}cancel_{text_id}", "AD-113"),
    )
    await ctx.reply("AD-050", buttons=buttons, preview=_preview(ctx, text_id, new))


async def _refuse(ctx: ModuleContext, text_id: str, problem: Problem, new: str) -> None:
    """Say why ``new`` cannot be used; the person stays on the same step (R-A6)."""
    if problem.kind is ProblemKind.EMPTY:
        await _ask_text(ctx, text_id)
        return
    await ctx.set_focus(_EDIT_STEP, {"id": text_id})
    cancel = (_button(ctx, f"{PREFIX}cancel_{text_id}", "AD-113"),)
    placeholders = _placeholders(ctx, text_id)
    values: dict[str, Any] = {"placeholders": _joined(placeholders)} if placeholders else {}
    named = _joined(list(problem.names)) if problem.names else ""
    if problem.kind is ProblemKind.UNKNOWN:
        refusal = "AD-054" if placeholders else "AD-055"
        values["unknown"] = named
    elif problem.kind is ProblemKind.MISSING:
        refusal = "AD-056"
        values["missing"] = named
    elif problem.kind is ProblemKind.REPEAT:
        refusal = "AD-061"
        values["repeated"] = named
    elif problem.kind is ProblemKind.LENGTH:
        refusal = "AD-058"
        values |= {"max": problem.limit, "length": problem.length}
    elif problem.kind is ProblemKind.LINES and ctx.texts.kind(text_id) is not LABEL:
        refusal = "AD-063"
    else:
        refusal = _PLAIN_REFUSALS[problem.kind]
        values["text"] = new
    await ctx.reply(refusal, buttons=cancel, **values)


async def _save(ctx: ModuleContext, text_id: str, mark: str) -> None:
    """Store the previewed wording (AD-051); an old "Guardar" only shows the card."""
    focus = ctx.focus
    preview = focus if focus is not None and focus.step == _CONFIRM_STEP else None
    if preview is None or preview.state.get("id") != text_id or not is_open(ctx, mark):
        await _show_card(ctx, text_id)
        if preview is not None:
            await ctx.set_focus(preview.step, preview.state)  # a newer preview keeps waiting
        return
    new = str(preview.state["new"])
    if (problem := _check(await _locked_texts(ctx), text_id, new)) is not None:
        await _refuse(ctx, text_id, problem, new)
        return
    await _store(ctx, text_id, new, "text_changed")
    await ctx.reply("AD-051", buttons=(_back(ctx),), code=text_id)


async def _ask_restore(ctx: ModuleContext, text_id: str) -> None:
    """Show the original wording and ask before going back to it (AD-052)."""
    if ctx.texts.change_of(text_id) is None:
        await _show_card(ctx, text_id)
        return
    await ctx.set_focus(_RESTORE_STEP, {"id": text_id})
    buttons = (
        _button(ctx, f"{PREFIX}yes_{text_id}", "AD-114"),
        _button(ctx, f"{PREFIX}cancel_{text_id}", "AD-113"),
    )
    await ctx.reply("AD-052", buttons=buttons, text=ctx.texts.default(text_id))


async def _restore(ctx: ModuleContext, text_id: str) -> None:
    """Go back to the original (AD-053), unless another button now says the same (AD-062)."""
    focus = ctx.focus
    if focus is None or focus.step != _RESTORE_STEP or focus.state.get("id") != text_id:
        await _show_card(ctx, text_id)
        return
    default = ctx.texts.default(text_id)
    if (problem := _check(await _locked_texts(ctx), text_id, default)) is not None:
        await ctx.reply(_PLAIN_REFUSALS[problem.kind], buttons=(_back(ctx),), text=default)
        return
    await _store(ctx, text_id, default, "text_restored")
    await ctx.reply("AD-053", buttons=(_back(ctx),), code=text_id)


async def _store(ctx: ModuleContext, text_id: str, new: str, action: str) -> None:
    """Write the change and its audit row in the message's transaction (R-A4, R-A13)."""
    before = ctx.texts[text_id]
    row = None if new == ctx.texts.default(text_id) else StoredText(text_id, new, ctx.person, ctx.now)
    if row is None:
        await delete_text(ctx.conn, text_id)
    else:
        await save_text(ctx.conn, row)
    await history.record(ctx, action, text_id, {"before": before, "after": new})
    ctx.text_changed(text_id, row)
    if ctx.texts.kind(text_id) is MENU_DESCRIPTION:
        ctx.refresh_all_menus()
    await ctx.set_focus(_VIEW_STEP, {})


_PLAIN_REFUSALS = {
    ProblemKind.BRACES: "AD-057",
    ProblemKind.LINES: "AD-059",
    ProblemKind.TAKEN: "AD-062",
}

_ACTIONS: dict[str, Callable[[ModuleContext, str], Awaitable[None]]] = {
    "card": _show_card,
    "cancel": _show_card,
    "edit": _ask_text,
    "orig": _ask_restore,
    "yes": _restore,
}
