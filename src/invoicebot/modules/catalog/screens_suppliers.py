"""The supplier screens: adding one, and its card and fields (R-C5 to R-C8).

Until it is saved a new supplier lives in the focus draft: the RUC, SUNAT's facts (``source`` is
None when nobody answered), the short name and the ids of the marked categories. A saved one's
card keeps its id in the focus ``record``, and the draft holds the answers not saved yet.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict
from functools import partial
from typing import Any, Final
from zoneinfo import ZoneInfo

from invoicebot.channels.base import Button, InboundMessage
from invoicebot.kernel.mail_address import is_mail_address
from invoicebot.kernel.screens import page_turns
from invoicebot.modules.catalog import ids, parties, prices, texts_es
from invoicebot.modules.catalog.back import REASK, ask_at, back_row
from invoicebot.modules.catalog.choices import choice_id, choice_of, stamped
from invoicebot.modules.catalog.format import CURRENCY_CODES, currency_word, day, month, row_title
from invoicebot.modules.catalog.handler import CatalogContext, focus_state, screen, step
from invoicebot.modules.catalog.rights import Action, require
from invoicebot.modules.catalog.ruc import RUC_LENGTH, rucs_in_text
from invoicebot.modules.catalog.screens_history import history_row
from invoicebot.modules.catalog.suppliers import (
    Existing,
    Found,
    Invalid,
    NotInPadron,
    SupplierFacts,
    Unknown,
    flagged,
    lookup_supplier,
    party_mark,
    verification_for,
)
from invoicebot.modules.catalog.view import back, button, card_rows, clip, hide_row, show

# A reply this short made of digits and separators is a RUC; anything else is a forwarded email.
_TYPED_RUC: Final = re.compile(r"[0-9 -]{1,15}")
_LEGAL_FORMS: Final = frozenset({"SAC", "SA", "SRL", "EIRL", "SAA"})
_SHORT_NAME_SUGGESTED: Final = 20
_SHORT_NAME_MAX: Final = 40
#: With "Listo", "Más" and "Volver" a page of categories fills the list's 10 rows (R-K45).
_CATEGORY_ROWS: Final = 7
#: How many RUCs of an email are offered: the list's 10 rows but "Volver".
_RUC_ROWS: Final = 9
#: With "Más" and "Volver" a page of a supplier's products fills the list's 10 rows.
_PRODUCT_ROWS: Final = 8
# The longest answer each typed field takes; a longer one is asked again.
_TERMS_MAX: Final = 200
_BANK_NAME_MAX: Final = 40
_ACCOUNT_MAX: Final = 34
#: The card's rows but "Volver" fill a list's 10 rows with this many.
_CARD_ROWS_MAX: Final = 9
#: The card's rows and the screen each opens; "Volver" is added after them.
_CARD_ROWS: Final = (
    ("supedit", texts_es.CARD_EDIT),
    ("contacts", texts_es.CARD_CONTACTS),
    ("branches", texts_es.CARD_BRANCHES),
    ("supcats", texts_es.CARD_CATEGORIES),
    ("supprices", texts_es.CARD_PRODUCTS),
    ("supemail", texts_es.CARD_QUOTE_EMAIL),
    ("supterms", texts_es.CARD_TERMS),
    ("supbank", texts_es.CARD_BANK),
)
#: The question at the short-name step that asks to choose a name, not to type one (R-K46).
_NAME_FIELD: Final = "sup_name"
#: The typed-name question at the short-name step (R-K46).
_TYPED_FIELD: Final = "sup_typed"
#: The text id of the open short-name screen, for "Volver" to ask it again (R-K46).
_PROMPT: Final = "prompt"


def suggest_short_name(legal_name: str) -> str:
    """Return the legal name without its legal form, title-cased, cut at a word to 20 characters.

    '' when nothing but the legal form is there.
    """
    words = [w for w in legal_name.split() if w.upper().replace(".", "").strip(",") not in _LEGAL_FORMS]
    name = " ".join(words).strip(" ,-").title()
    if len(name) <= _SHORT_NAME_SUGGESTED:
        return name
    head, space, _ = name[: _SHORT_NAME_SUGGESTED + 1].rpartition(" ")
    return head.rstrip(" ,-") if space else name[:_SHORT_NAME_SUGGESTED]


@screen("newsupplier", "add_supplier")
async def _new_supplier(ctx: CatalogContext, _msg: InboundMessage, _arg: str) -> None:
    state = {**focus_state("newsupplier", draft=stamped({})), "target": ["suppliers", ""]}
    await _show_ruc(ctx, state)


async def _show_ruc(ctx: CatalogContext, state: Mapping[str, Any]) -> None:
    """Ask for the RUC (CA-002), with "Volver" to the suppliers list (R-K46)."""
    await ask_at(ctx, "sup_ruc", state)
    await show(ctx, "CA-002", [back_row(ctx)])


async def _focus_ruc(ctx: CatalogContext) -> None:
    """Move the focus to the RUC question, keeping the flow's token, trail and target (R-K46)."""
    await ask_at(ctx, "sup_ruc", focus_state("newsupplier"))


@step("sup_ruc", "add_supplier")
@step("sup_pick_ruc", "add_supplier")
async def _typed_ruc(ctx: CatalogContext, msg: InboundMessage, text: str) -> None:
    """Look up a typed RUC, or the one in a forwarded email (R-C5)."""
    await _focus_ruc(ctx)
    if _TYPED_RUC.fullmatch(text):
        await _look_up(ctx, msg, text)
        return
    found = rucs_in_text(text, exclude=ctx.catalog.deps.company_ruc)
    if not found:
        await show(ctx, "CA-004", [back_row(ctx)])
    elif len(found) == 1:
        await _look_up(ctx, msg, found[0])
    else:
        await _offer_rucs(ctx, {"rucs": found[:_RUC_ROWS]})


async def _offer_rucs(ctx: CatalogContext, draft: dict[str, Any]) -> None:
    await _show_pick_ruc(ctx, focus_state("newsupplier", draft=draft))


async def _show_pick_ruc(ctx: CatalogContext, state: Mapping[str, Any]) -> None:
    """Ask which RUC of a forwarded email is the supplier's (CA-110) (R-C5)."""
    await ask_at(ctx, "sup_pick_ruc", state)
    focus = ctx.focus
    draft: Mapping[str, Any] = focus.state["draft"] if focus is not None else state.get("draft", {})
    rows = [button(choice_id("suppick", f"r{ruc}", draft), ruc) for ruc in draft["rucs"]]
    await show(ctx, "CA-110", [*rows, back(ctx, ids.HOME_BUTTON)])


@screen("suppick", "add_supplier")
async def _picked_ruc(ctx: CatalogContext, msg: InboundMessage, arg: str) -> None:
    draft = _draft(ctx, "rucs")
    if draft is None:
        await ctx.open("suppliers", msg)
        return
    choice = choice_of(arg, draft)
    if choice is None:
        await _offer_rucs(ctx, draft)
        return
    ruc = choice.removeprefix("r")
    if ruc not in draft["rucs"]:
        await ctx.open("suppliers", msg)
        return
    await _focus_ruc(ctx)
    await _look_up(ctx, msg, ruc)


async def _look_up(ctx: CatalogContext, msg: InboundMessage, text: str) -> None:
    """Ask the catalog and SUNAT about a RUC and say what comes next (R-C6, R-C7)."""
    outcome = await lookup_supplier(ctx.conn, ctx.catalog.deps.sunat, text)
    if isinstance(outcome, Invalid):
        why = ctx.texts[texts_es.RUC_PROBLEMS[outcome.reason.kind]]
        await show(
            ctx,
            "CA-003",
            [back_row(ctx)],
            reason=why.format(length=outcome.reason.length, needed=RUC_LENGTH),
        )
    elif isinstance(outcome, Existing):
        await _already_there(ctx, msg, outcome.party)
    elif isinstance(outcome, Unknown):
        await show(ctx, "CA-005", [back_row(ctx)], ruc=_digits(text))
    elif isinstance(outcome, Found):
        draft = asdict(outcome.facts)
        if flagged(outcome.facts.estado, outcome.facts.condicion) is None:
            await _ask_name(ctx, draft)
        else:
            await _warn(ctx, draft)
    elif isinstance(outcome, NotInPadron):
        await _ask_unverified_name(ctx, text, "CA-241")
    else:
        await _ask_unverified_name(ctx, text, "CA-007")


async def _ask_unverified_name(ctx: CatalogContext, text: str, text_id: str) -> None:
    """Wait for the short name of a supplier SUNAT could not confirm; it is saved unverified (R-C6)."""
    await _show_unverified_name(ctx, {"ruc": _digits(text), "source": None}, text_id)


async def _show_unverified_name(ctx: CatalogContext, draft: Mapping[str, Any], text_id: str) -> None:
    """Ask for the short name of a supplier SUNAT did not confirm (CA-007, CA-241) (R-K46)."""
    state = {
        **focus_state("newsupplier", draft=dict(draft)),
        "field": _TYPED_FIELD,
        _PROMPT: text_id,
    }
    await ask_at(ctx, "sup_name", state)
    values = {"ruc": draft["ruc"]} if text_id == "CA-241" else {}
    await show(ctx, text_id, [back_row(ctx)], **values)


async def _already_there(ctx: CatalogContext, msg: InboundMessage, party: parties.Party) -> None:
    if party.kind == "vendor":
        # No vendor card exists, so the way on is here.
        await ctx.set_focus("suppliers", focus_state("suppliers"))
        rows = [
            button(ids.button_id("mksupplier", record=party.id), ctx.texts[texts_es.MAKE_SUPPLIER]),
            back(ctx, ids.HOME_BUTTON),
        ]
        await show(ctx, "CA-572", rows, short_name=party.short_name)
        return
    await show(ctx, "CA-006", short_name=party.short_name, since=_since(ctx, party))
    await ctx.open(party.kind, msg, str(party.id))


@screen("mksupplier", "add_supplier")
async def _make_supplier(ctx: CatalogContext, msg: InboundMessage, arg: str) -> None:
    """Ask a vendor's categories; a supplier needs at least one (R-C8)."""
    party = await parties.get_party(ctx.conn, int(arg)) if arg.isdecimal() else None
    if party is None or party.kind != "vendor":
        await ctx.open("suppliers", msg)
        return
    draft: dict[str, Any] = {"vendor_id": party.id, "short_name": party.short_name}
    estado, condicion = party.sunat_estado, party.sunat_condicion
    if estado and condicion and flagged(estado, condicion) is not None:
        legal_name = party.legal_name or party.short_name
        await _warn(ctx, {**draft, "legal_name": legal_name, "estado": estado, "condicion": condicion})
        return
    await _choose_categories(ctx, draft)


async def _warn(ctx: CatalogContext, draft: dict[str, Any]) -> None:
    await _show_warning(ctx, focus_state("newsupplier", draft=draft))


async def _show_warning(ctx: CatalogContext, state: Mapping[str, Any]) -> None:
    """Warn about a flagged supplier and offer to keep it (CA-008), with "Volver" (R-C7, R-K46)."""
    await ask_at(ctx, "sup_flagged", state)
    focus = ctx.focus
    draft: Mapping[str, Any] = focus.state["draft"] if focus is not None else state.get("draft", {})
    rows = [
        button(choice_id("supkeep", None, draft), ctx.texts[texts_es.KEEP_ANYWAY]),
        button(choice_id("supdrop", None, draft), ctx.texts[texts_es.DROP]),
        back_row(ctx),
    ]
    await show(
        ctx,
        "CA-008",
        rows,
        legal_name=draft["legal_name"],
        estado=draft["estado"].lower(),
        condicion=draft["condicion"].lower(),
    )


@step("sup_flagged", "add_supplier")
async def _typed_on_warning(ctx: CatalogContext, msg: InboundMessage, _text: str) -> None:
    draft = _draft(ctx, "legal_name")
    if draft is None:
        await ctx.open("suppliers", msg)
        return
    await _warn(ctx, draft)


def _at_step(ctx: CatalogContext, step_name: str) -> bool:
    """Whether the person's focus is on ``step_name``: a button of an earlier question is then stale."""
    return ctx.focus is not None and ctx.focus.step == step_name


async def _warning_answered(ctx: CatalogContext, msg: InboundMessage, arg: str) -> dict[str, Any] | None:
    """Return the warning's draft when ``arg`` is a button of this warning.

    Otherwise show the warning again, or open the list when the focus has left it.
    """
    draft = _draft(ctx, "legal_name")
    if draft is not None and choice_of(arg, draft) == "" and _at_step(ctx, "sup_flagged"):
        return draft
    if draft is None or not _at_step(ctx, "sup_flagged"):
        await ctx.open("suppliers", msg)
    else:
        await _warn(ctx, draft)
    return None


@screen("supkeep", "add_supplier")
async def _keep_anyway(ctx: CatalogContext, msg: InboundMessage, arg: str) -> None:
    draft = await _warning_answered(ctx, msg, arg)
    if draft is None:
        return
    if "vendor_id" in draft:
        # A vendor already has its name.
        await _choose_categories(ctx, draft)
    else:
        await _ask_name(ctx, draft)


@screen("supdrop", "add_supplier")
async def _drop(ctx: CatalogContext, msg: InboundMessage, arg: str) -> None:
    if await _warning_answered(ctx, msg, arg) is not None:
        await show(ctx, "CA-111")
        await ctx.open("suppliers", msg)


async def _ask_name(ctx: CatalogContext, draft: dict[str, Any]) -> None:
    """Show what SUNAT says and ask the short name, suggesting one (R-C6)."""
    suggestion = suggest_short_name(draft["legal_name"])
    state = {
        **focus_state("newsupplier", draft=draft),
        "field": _NAME_FIELD if suggestion else _TYPED_FIELD,
        _PROMPT: "CA-010",
    }
    await ask_at(ctx, "sup_name", state)
    focus = ctx.focus
    asked: Mapping[str, Any] = focus.state["draft"] if focus is not None else draft
    rows = [button(choice_id("supname", None, asked), suggestion)] if suggestion else []
    rows.append(button(choice_id("supother", None, asked), ctx.texts[texts_es.TYPE_ANOTHER]))
    rows.append(back_row(ctx))
    await show(
        ctx,
        "CA-010",
        rows,
        legal_name=draft["legal_name"],
        estado=draft["estado"].lower(),
        condicion=draft["condicion"].lower(),
        address=draft["address"] or ctx.texts[texts_es.NO_ADDRESS],
    )


async def _ask_typed_name(ctx: CatalogContext, draft: Mapping[str, Any]) -> None:
    """Ask the short name to be typed (CA-112), with "Volver" (R-K46)."""
    state = {
        **focus_state("newsupplier", draft=dict(draft)),
        "field": _TYPED_FIELD,
        _PROMPT: "CA-112",
    }
    await ask_at(ctx, "sup_name", state)
    await show(ctx, "CA-112", [back_row(ctx)])


async def _name_answered(ctx: CatalogContext, msg: InboundMessage, arg: str) -> dict[str, Any] | None:
    """Return the name question's draft when ``arg`` is a button of this question.

    Otherwise ask the current name again, or open the list when no question with buttons is up.
    """
    # The unverified-name question has no buttons, and its draft has no legal name.
    draft = _draft(ctx, "legal_name")
    if draft is None or not _at_step(ctx, "sup_name"):
        await ctx.open("suppliers", msg)
    elif choice_of(arg, draft) != "":
        await _ask_name(ctx, draft)
    else:
        return draft
    return None


@screen("supname", "add_supplier")
async def _take_suggestion(ctx: CatalogContext, msg: InboundMessage, arg: str) -> None:
    draft = await _name_answered(ctx, msg, arg)
    if draft is not None:
        await _choose_categories(ctx, {**draft, "short_name": suggest_short_name(draft["legal_name"])})


@screen("supother", "add_supplier")
async def _type_another(ctx: CatalogContext, msg: InboundMessage, arg: str) -> None:
    draft = await _name_answered(ctx, msg, arg)
    if draft is not None:
        await _ask_typed_name(ctx, draft)


@step("sup_name", "add_supplier")
async def _typed_name(ctx: CatalogContext, msg: InboundMessage, text: str) -> None:
    draft = _draft(ctx, "ruc")
    if draft is None:
        await ctx.open("suppliers", msg)
        return
    if not 1 <= len(text) <= _SHORT_NAME_MAX:
        await _ask_typed_name(ctx, draft)
        return
    await _choose_categories(ctx, {**draft, "short_name": text})


async def _reask_ruc(ctx: CatalogContext, msg: InboundMessage, state: dict[str, Any]) -> None:
    """Ask for the RUC again for "Volver" (R-K46)."""
    require(ctx.areas, "add_supplier")
    if state.get("screen") != "newsupplier":
        await ctx.open("suppliers", msg)
        return
    await _show_ruc(ctx, state)


async def _reask_pick_ruc(ctx: CatalogContext, msg: InboundMessage, state: dict[str, Any]) -> None:
    """Ask which RUC of a forwarded email again for "Volver" (R-K46)."""
    require(ctx.areas, "add_supplier")
    draft = state.get("draft")
    if state.get("screen") != "newsupplier" or not isinstance(draft, Mapping) or not draft.get("rucs"):
        await ctx.open("suppliers", msg)
        return
    await _show_pick_ruc(ctx, state)


async def _reask_flagged(ctx: CatalogContext, msg: InboundMessage, state: dict[str, Any]) -> None:
    """Warn about the flagged supplier again for "Volver" (R-K46)."""
    require(ctx.areas, "add_supplier")
    draft = state.get("draft")
    keys = {"legal_name", "estado", "condicion"}
    if state.get("screen") != "newsupplier" or not isinstance(draft, Mapping) or not keys <= draft.keys():
        await ctx.open("suppliers", msg)
        return
    await _show_warning(ctx, state)


async def _reask_name(ctx: CatalogContext, msg: InboundMessage, state: dict[str, Any]) -> None:
    """Ask the short-name question again for "Volver" (R-K46)."""
    require(ctx.areas, "add_supplier")
    draft = state.get("draft")
    if state.get("screen") != "newsupplier" or not isinstance(draft, Mapping) or "ruc" not in draft:
        await ctx.open("suppliers", msg)
        return
    prompt = state.get(_PROMPT)
    if prompt == "CA-010" and "legal_name" in draft:
        await _ask_name(ctx, dict(draft))
    elif prompt == "CA-112":
        await _ask_typed_name(ctx, draft)
    elif prompt == "CA-007":
        await _show_unverified_name(ctx, draft, "CA-007")
    elif prompt == "CA-241":
        await _show_unverified_name(ctx, draft, "CA-241")
    else:
        await ctx.open("suppliers", msg)


async def _reask_categories(ctx: CatalogContext, msg: InboundMessage, state: dict[str, Any]) -> None:
    """Ask the categories again for "Volver" (R-K46)."""
    draft = state.get("draft")
    is_edit = isinstance(draft, Mapping) and "party_id" in draft
    require(ctx.areas, "edit_supplier" if is_edit else "add_supplier")
    prompt = state.get(_PROMPT)
    if (
        state.get("screen") != "newsupplier"
        or not isinstance(draft, Mapping)
        or "short_name" not in draft
        or prompt not in ("CA-113", "CA-114")
    ):
        await ctx.open("suppliers", msg)
        return
    party: parties.Party | None = None
    if is_edit:
        party_id = draft["party_id"]
        party = await _visible_supplier(ctx, msg, party_id if isinstance(party_id, int) else None)
        if party is None:
            return
    available = await parties.categories(ctx.conn)
    if not available:
        if party is None:
            await ctx.set_focus(ids.HOME, focus_state(ids.HOME))
            await show(ctx, "CA-115", [back(ctx, ids.HOME_BUTTON)])
        else:
            await ctx.set_focus("sup_card", focus_state("supplier", record=party.id))
            await show(
                ctx,
                "CA-115",
                [back(ctx, ids.button_id("supplier", record=party.id))],
                record=party.short_name,
            )
        return
    text_id = "CA-114" if prompt == "CA-114" else "CA-113"
    page = state.get("page")
    await _show_categories(ctx, text_id, dict(draft), available, page=page if isinstance(page, int) else 0)


REASK["sup_ruc"] = _reask_ruc
REASK["sup_pick_ruc"] = _reask_pick_ruc
REASK["sup_flagged"] = _reask_flagged
REASK["sup_name"] = _reask_name
REASK["sup_categories"] = _reask_categories


async def _choose_categories(ctx: CatalogContext, draft: dict[str, Any], *, page: int = 0) -> None:
    """Show a page of category toggles, or say there are none and save nothing."""
    available = await parties.categories(ctx.conn)
    if not available:
        await ctx.set_focus(ids.HOME, focus_state(ids.HOME))
        await show(ctx, "CA-115", [back(ctx, ids.HOME_BUTTON)])
        return
    await _show_categories(ctx, "CA-113", {"categories": [], **draft}, available, page=page)


async def _show_categories(
    ctx: CatalogContext,
    text_id: str,
    draft: dict[str, Any],
    available: Sequence[parties.Category],
    *,
    page: int,
) -> None:
    if page * _CATEGORY_ROWS >= len(available):
        page = 0
    state: dict[str, Any] = {
        **focus_state("newsupplier", page=page, draft=draft),
        _PROMPT: text_id,
    }
    if "party_id" in draft:
        state["target"] = ["supplier", draft["party_id"]]
    await ask_at(ctx, "sup_categories", state)
    focus = ctx.focus
    asked: Mapping[str, Any] = focus.state["draft"] if focus is not None else draft
    rows = []
    for category in available[page * _CATEGORY_ROWS : (page + 1) * _CATEGORY_ROWS]:
        marked = category.id in asked["categories"]
        title = texts_es.MARKED.format(name=category.name) if marked else category.name
        rows.append(button(choice_id("supcat", f"toggle{category.id}", asked), title))
    turns = page_turns(
        page,
        len(available) > (page + 1) * _CATEGORY_ROWS,
        button(choice_id("supcat", f"page{page + 1}", asked), ctx.texts[texts_es.MORE]),
        button(choice_id("supcat", "page0", asked), ctx.texts[texts_es.BACK]),
    )
    rows.extend(turns)
    rows.append(button(choice_id("supcat", "done", asked), ctx.texts[texts_es.DONE]))
    if page == 0:
        rows.append(back_row(ctx))
    await show(ctx, text_id, rows, record=asked["short_name"])


@screen("supcat", "add_supplier")
async def _category_press(ctx: CatalogContext, msg: InboundMessage, arg: str) -> None:
    draft = _draft(ctx, "categories")
    if draft is None or ctx.focus is None or not _at_step(ctx, "sup_categories"):
        await ctx.open("suppliers", msg)
        return
    choice = choice_of(arg, draft) or ""
    available = await parties.categories(ctx.conn)
    page = ctx.focus.state["page"]
    if choice == "done":
        await _finish(ctx, msg, draft, available, page=page)
        return
    if choice.startswith("page") and choice[4:].isdecimal():
        page = int(choice[4:])
    elif choice.startswith("toggle") and choice[6:].isdecimal():
        draft = {**draft, "categories": sorted(set(draft["categories"]) ^ {int(choice[6:])})}
    await _show_categories(ctx, "CA-113", draft, available, page=page)


@step("sup_categories", "add_supplier")
async def _typed_on_categories(ctx: CatalogContext, msg: InboundMessage, _text: str) -> None:
    await _category_press(ctx, msg, "")


async def _finish(
    ctx: CatalogContext,
    msg: InboundMessage,
    draft: dict[str, Any],
    available: Sequence[parties.Category],
    *,
    page: int,
) -> None:
    # A category hidden since it was marked is left out.
    chosen = [category for category in available if category.id in draft["categories"]]
    if not chosen:
        await _show_categories(ctx, "CA-114", draft, available, page=page)
        return
    if "vendor_id" in draft:
        await _convert(ctx, msg, draft["vendor_id"], chosen)
        return
    if "party_id" in draft:
        await _save_categories(ctx, draft["party_id"], chosen, available)
        return
    existing = await parties.party_by_ruc(ctx.conn, draft["ruc"])
    if existing is not None:
        # Added from another chat while this one was choosing.
        await ctx.set_focus("suppliers", focus_state("suppliers"))
        await _already_there(ctx, msg, existing)
        return
    await _save(ctx, draft, chosen)


async def _convert(
    ctx: CatalogContext, msg: InboundMessage, party_id: int, chosen: Sequence[parties.Category]
) -> None:
    party = await parties.get_party(ctx.conn, party_id)
    if party is None or party.kind != "vendor":
        # Made a supplier from another chat while this one was choosing.
        await ctx.open("suppliers", msg)
        return
    await parties.make_supplier(ctx.conn, party_id, [c.id for c in chosen], actor=ctx.person, now=ctx.now)
    await _saved(ctx, party_id)


async def _save(ctx: CatalogContext, draft: dict[str, Any], chosen: Sequence[parties.Category]) -> None:
    """Store the supplier and say what it still lacks (R-C8)."""
    source = draft["source"]
    facts = None
    if source is not None:
        facts = SupplierFacts(
            draft["ruc"], draft["legal_name"], draft["estado"], draft["condicion"], draft["address"], source
        )
    verification = verification_for(facts)
    new = parties.NewSupplier(
        ruc=draft["ruc"],
        short_name=draft["short_name"],
        legal_name=None if facts is None else facts.legal_name,
        estado=None if facts is None else facts.estado,
        condicion=None if facts is None else facts.condicion,
        address=None if facts is None else facts.address,
        verification=verification,
        checked_at=ctx.now if verification == "verified" else None,
        category_ids=[category.id for category in chosen],
    )
    party = await parties.add_supplier(ctx.conn, new, actor=ctx.person, now=ctx.now)
    lacks = ["verification"] if verification == "unverified" else []
    lacks += ["quote_email", "contacts"]
    await ctx.set_focus("suppliers", focus_state("suppliers"))
    rows = [
        button(ids.button_id("newcontact", record=party.id), ctx.texts[texts_es.ADD_CONTACT]),
        button(ids.button_id("supplier", record=party.id), ctx.texts[texts_es.SEE_CARD]),
        button(ids.button_id("suppliers"), ctx.texts[texts_es.DONE]),
        back(ctx, ids.button_id("supcard", record=party.id)),
    ]
    await show(
        ctx,
        "CA-011",
        rows,
        record=party.short_name,
        categories=", ".join(category.name for category in chosen),
        missing=", ".join(ctx.texts[texts_es.MISSING[lack]] for lack in lacks),
    )
    mark = None if facts is None else flagged(facts.estado, facts.condicion)
    if mark is not None:
        await show(ctx, "CA-116", record=party.short_name, condicion=mark)


@screen("supplier", "view_suppliers")
async def _supplier_card(ctx: CatalogContext, msg: InboundMessage, arg: str) -> None:
    party = await supplier_of(ctx, int(arg) if arg.isdecimal() else None)
    if party is None:
        await ctx.open("suppliers", msg)
        return
    await _show_card(ctx, party)


@screen("supcard", "view_suppliers")
async def _supplier_card_from_saved(ctx: CatalogContext, msg: InboundMessage, arg: str) -> None:
    """Open the supplier's card from CA-011's "Volver" (R-K46)."""
    await _supplier_card(ctx, msg, arg)


@step("sup_card", "view_suppliers")
async def _typed_on_card(ctx: CatalogContext, msg: InboundMessage, _text: str) -> None:
    record = None if ctx.focus is None else ctx.focus.state.get("record")
    await _supplier_card(ctx, msg, str(record))


async def supplier_of(ctx: CatalogContext, party_id: int | None) -> parties.Party | None:
    """Return the supplier ``party_id``, or None when it is not one."""
    party = None if party_id is None else await parties.get_party(ctx.conn, party_id)
    return party if party is not None and party.kind == "supplier" else None


async def _visible_supplier(
    ctx: CatalogContext, msg: InboundMessage, party_id: int | None
) -> parties.Party | None:
    """Return the supplier ``party_id`` when it is visible, else show the suppliers list (R-K46)."""
    party = await supplier_of(ctx, party_id)
    if party is None or party.hidden_at is not None:
        await ctx.open("suppliers", msg)
        return None
    return party


async def _show_card(ctx: CatalogContext, party: parties.Party) -> None:
    """Show everything the catalog knows about a supplier (A3, R-C7, R-C8)."""
    await ctx.set_focus("sup_card", focus_state("supplier", record=party.id))
    rows = card_rows(ctx, party.id, _CARD_ROWS)
    hide = hide_row(ctx, "suphide", party.id, ctx.texts[texts_es.CARD_HIDE], party.hidden_at)
    if hide is not None:
        rows.append(hide)
    # shortcut: the bank row fills the 10 rows; that person opens "Historial" from the home.
    history = history_row(ctx, party.kind, party.id)
    if history is not None and len(rows) < _CARD_ROWS_MAX:
        rows.append(history)
    mark = _mark(party)
    await show(
        ctx,
        "CA-120",
        [*rows, back(ctx, ids.button_id("suppliers"))],
        record=party.short_name,
        flag="" if mark is None else texts_es.FORMATS["flag_line"].format(mark=mark),
        identity=_identity(party),
        sunat=_sunat_line(ctx, party),
        categories=_listed([c.name for c in await parties.party_categories(ctx.conn, party.id)]),
        quote_email=clip(party.quote_email or texts_es.FORMATS["empty"]),
        currency_word=currency_word(ctx.texts, party.currency),
        terms=clip(party.terms or texts_es.FORMATS["empty"]),
        bank=_bank_line(ctx.texts, party.bank),
        contacts=await _contacts_line(ctx, party.id),
        branches=await _branches_line(ctx, party.id),
        products=await _products_line(ctx, party.id),
    )


def _mark(party: parties.Party) -> str | None:
    return party_mark(party.sunat_estado, party.sunat_condicion)


def _identity(party: parties.Party) -> str:
    if party.legal_name is None:
        return texts_es.FORMATS["bare_ruc"].format(ruc=party.ruc)
    return texts_es.FORMATS["named_ruc"].format(legal_name=clip(party.legal_name), ruc=party.ruc)


def _sunat_line(ctx: CatalogContext, party: parties.Party) -> str:
    """Say what SUNAT answered and when; the padrón's facts alone do not verify a supplier."""
    facts = [value.lower() for value in (party.sunat_estado, party.sunat_condicion) if value]
    if party.verification != "verified":
        return ", ".join([ctx.texts[texts_es.PIECES["sunat_unverified"]], *facts])
    line = ", ".join(facts) or texts_es.FORMATS["empty"]
    if party.sunat_checked_at is None:
        return line
    checked = day(party.sunat_checked_at.astimezone(ZoneInfo(ctx.timezone)).date())
    return ctx.texts[texts_es.PIECES["sunat_checked"]].format(facts=line, checked=checked)


def _listed(names: Sequence[str]) -> str:
    return clip(", ".join(names)) or texts_es.FORMATS["empty"]


def _bank_line(texts: Mapping[str, str], bank: parties.Bank | None) -> str:
    if bank is None:
        return texts[texts_es.PIECES["no_bank"]]
    return texts_es.FORMATS["bank_line"].format(
        bank=clip(bank.bank), last=bank.account[-parties.ACCOUNT_SHOWN :]
    )


async def _contacts_line(ctx: CatalogContext, party_id: int) -> str:
    return _listed([contact_title(contact) for contact in await parties.contacts(ctx.conn, party_id)])


async def _branches_line(ctx: CatalogContext, party_id: int) -> str:
    return _listed([branch_title(ctx.texts, branch) for branch in await parties.branches(ctx.conn, party_id)])


def contact_title(contact: parties.Contact) -> str:
    """Return ``Eva (ventas)``, or the name alone without a role."""
    if contact.role is None:
        return contact.name
    return texts_es.FORMATS["contact_with_role"].format(name=contact.name, role=contact.role.lower())


def branch_title(texts: Mapping[str, str], branch: parties.Branch) -> str:
    """Return the branch's name with its anexo code, or saying it has none."""
    if branch.anexo_code is None:
        return texts[texts_es.PIECES["branch_no_anexo"]].format(name=branch.name)
    return texts[texts_es.PIECES["branch_with_anexo"]].format(name=branch.name, anexo=branch.anexo_code)


async def _products_line(ctx: CatalogContext, party_id: int) -> str:
    priced = await prices.supplier_products(ctx.conn, party_id)
    if not priced:
        return "0"
    return ctx.texts[texts_es.PIECES["last_price"]].format(
        count=len(priced), month=month(priced[0].priced_on)
    )


# --- The card's fields -------------------------------------------------------------------


async def ask(
    ctx: CatalogContext,
    focus_step: str,
    text_id: str,
    party: parties.Party,
    draft: dict[str, Any] | None = None,
    rows: Sequence[Button] = (),
) -> None:
    """Ask one answer about a supplier, keeping the ones already given."""
    await ctx.set_focus(focus_step, focus_state("supplier", record=party.id, draft=draft))
    await show(ctx, text_id, rows, record=party.short_name)


async def ask_edit(
    ctx: CatalogContext,
    focus_step: str,
    text_id: str,
    party: parties.Party,
    draft: dict[str, Any] | None = None,
    rows: Sequence[Button] = (),
) -> None:
    """Ask one edit question about a supplier, with "Volver" last (R-C22, R-K46)."""
    state = {
        **focus_state("supplier", record=party.id, draft=draft),
        "target": ["supplier", party.id],
    }
    await ask_at(ctx, focus_step, state)
    await show(ctx, text_id, [*rows, back_row(ctx)], record=party.short_name)


async def tell_current(ctx: CatalogContext, party: parties.Party, current: str | None) -> None:
    """Show what an edit holds now (CA-242), so a "no" is seen to clear it; nothing when it holds nothing."""
    if current:
        await show(ctx, "CA-242", record=party.short_name, value=clip(current))


async def question_at(
    ctx: CatalogContext, msg: InboundMessage, focus_step: str
) -> tuple[parties.Party, dict[str, Any]] | None:
    """Return the supplier and draft of ``focus_step``; else open the list and return None."""
    focus = ctx.focus
    if focus is not None and focus.step == focus_step:
        party = await supplier_of(ctx, focus.state.get("record"))
        if party is not None:
            return party, focus.state["draft"]
    await ctx.open("suppliers", msg)
    return None


async def _save_fields(ctx: CatalogContext, party_id: int, fields: dict[str, object]) -> None:
    """Save the fields, which writes the audit row, and show the card again (R-C19)."""
    await parties.update_party(ctx.conn, party_id, fields, actor=ctx.person, now=ctx.now)
    await _saved(ctx, party_id)


async def _saved(ctx: CatalogContext, party_id: int) -> None:
    party = await supplier_of(ctx, party_id)
    if party is None:
        raise LookupError(f"no supplier {party_id} after saving it")
    await show(ctx, "CA-121", record=party.short_name)
    await _show_card(ctx, party)


def _currency_rows(name: str, ctx: CatalogContext, draft: dict[str, Any]) -> list[Button]:
    words = {code: currency_word(ctx.texts, code) for code in CURRENCY_CODES}
    # Only the first letter: str.capitalize would lower the rest of a changed word.
    return [button(choice_id(name, c.lower(), draft), w[:1].upper() + w[1:]) for c, w in words.items()]


def _currency_of(arg: str) -> str | None:
    code = arg.upper()
    return code if code in CURRENCY_CODES else None


def _asks(
    name: str,
    needs: Action,
    focus_step: str,
    text_id: str,
    rows_for: Callable[[CatalogContext, dict[str, Any]], Sequence[Button]] | None = None,
) -> None:
    """Register the card row ``name``: it asks ``text_id`` and waits at ``focus_step``.

    ``rows_for`` builds the question's buttons from its stamped draft (R-C22).
    """

    async def open_question(ctx: CatalogContext, msg: InboundMessage, arg: str) -> None:
        party = await supplier_of(ctx, int(arg) if arg.isdecimal() else None)
        if party is None:
            await ctx.open("suppliers", msg)
            return
        draft = stamped({})
        if rows_for is None:
            await ask_edit(ctx, focus_step, text_id, party, draft)
            return
        await ask_edit(ctx, focus_step, text_id, party, draft, rows_for(ctx, draft))

    screen(name, needs)(open_question)


_asks("supedit", "edit_supplier", "sup_edit_name", "CA-112")
_asks("supemail", "edit_supplier", "sup_email", "CA-122")
_asks("supterms", "edit_supplier", "sup_currency", "CA-124", partial(_currency_rows, "supcur"))
_asks("supbank", "edit_bank", "sup_bank_name", "CA-126")


def email_of(text: str) -> str | None:
    """Return ``text`` when it looks like one email address, else None."""
    return text if is_mail_address(text) else None


@step("sup_edit_name", "edit_supplier")
async def _new_name(ctx: CatalogContext, msg: InboundMessage, text: str) -> None:
    asked = await question_at(ctx, msg, "sup_edit_name")
    if asked is None:
        return
    party, draft = asked
    if not 1 <= len(text) <= _SHORT_NAME_MAX:
        await ask_edit(ctx, "sup_edit_name", "CA-112", party, draft)
        return
    await _save_fields(ctx, party.id, {"short_name": text})


@step("sup_email", "edit_supplier")
async def _new_email(ctx: CatalogContext, msg: InboundMessage, text: str) -> None:
    asked = await question_at(ctx, msg, "sup_email")
    if asked is None:
        return
    party, draft = asked
    if email_of(text) is None:
        await ask_edit(ctx, "sup_email", "CA-123", party, draft)
        return
    await _save_fields(ctx, party.id, {"quote_email": text.lower()})


@screen("supcur", "edit_supplier")
async def _pick_currency(ctx: CatalogContext, msg: InboundMessage, arg: str) -> None:
    asked = await question_at(ctx, msg, "sup_currency")
    if asked is None:
        return
    party, draft = asked
    code = _currency_of(choice_of(arg, draft) or "")
    if code is None:
        await ask_edit(ctx, "sup_currency", "CA-124", party, draft, _currency_rows("supcur", ctx, draft))
        return
    await tell_current(ctx, party, party.terms)
    await ask_edit(ctx, "sup_terms", "CA-125", party, {**draft, "currency": code})


@step("sup_currency", "edit_supplier")
async def _typed_on_currency(ctx: CatalogContext, msg: InboundMessage, _text: str) -> None:
    await _pick_currency(ctx, msg, "")


@step("sup_terms", "edit_supplier")
async def _new_terms(ctx: CatalogContext, msg: InboundMessage, text: str) -> None:
    asked = await question_at(ctx, msg, "sup_terms")
    if asked is None:
        return
    party, draft = asked
    if not 1 <= len(text) <= _TERMS_MAX:
        await tell_current(ctx, party, party.terms)
        await ask_edit(ctx, "sup_terms", "CA-125", party, draft)
        return
    terms = None if text.lower() == texts_es.NO_ANSWER else text
    await _save_fields(ctx, party.id, {"currency": draft["currency"], "terms": terms})


@step("sup_bank_name", "edit_bank")
async def _bank_name(ctx: CatalogContext, msg: InboundMessage, text: str) -> None:
    asked = await question_at(ctx, msg, "sup_bank_name")
    if asked is None:
        return
    party, draft = asked
    if not 1 <= len(text) <= _BANK_NAME_MAX:
        await ask_edit(ctx, "sup_bank_name", "CA-126", party, draft)
        return
    draft = {**draft, "bank": text}
    await ask_edit(ctx, "sup_bank_currency", "CA-128", party, draft, _currency_rows("supbankcur", ctx, draft))


@screen("supbankcur", "edit_bank")
async def _bank_currency(ctx: CatalogContext, msg: InboundMessage, arg: str) -> None:
    asked = await question_at(ctx, msg, "sup_bank_currency")
    if asked is None:
        return
    party, draft = asked
    code = _currency_of(choice_of(arg, draft) or "")
    if code is None:
        await ask_edit(
            ctx, "sup_bank_currency", "CA-128", party, draft, _currency_rows("supbankcur", ctx, draft)
        )
        return
    await ask_edit(ctx, "sup_bank_account", "CA-127", party, {**draft, "currency": code})


@step("sup_bank_currency", "edit_bank")
async def _typed_on_bank_currency(ctx: CatalogContext, msg: InboundMessage, _text: str) -> None:
    await _bank_currency(ctx, msg, "")


@step("sup_bank_account", "edit_bank")
async def _bank_account(ctx: CatalogContext, msg: InboundMessage, text: str) -> None:
    asked = await question_at(ctx, msg, "sup_bank_account")
    if asked is None:
        return
    party, draft = asked
    if not 1 <= len(text) <= _ACCOUNT_MAX:
        await ask_edit(ctx, "sup_bank_account", "CA-127", party, draft)
        return
    bank = parties.Bank(draft["bank"], text, draft["currency"])
    await _save_fields(ctx, party.id, {"bank": bank})


def _reask_draft(state: Mapping[str, Any]) -> dict[str, Any]:
    """Return the draft of a re-asked edit question."""
    draft = state.get("draft")
    return dict(draft) if isinstance(draft, Mapping) else {}


async def _reask_party(
    ctx: CatalogContext, msg: InboundMessage, state: Mapping[str, Any], action: Action
) -> parties.Party | None:
    """Re-read the supplier of an edit question; show the list when it is hidden or gone (R-K46)."""
    require(ctx.areas, action)
    if state.get("screen") != "supplier":
        await ctx.open("suppliers", msg)
        return None
    record = state.get("record")
    return await _visible_supplier(ctx, msg, record if isinstance(record, int) else None)


async def _reask_edit_name(ctx: CatalogContext, msg: InboundMessage, state: dict[str, Any]) -> None:
    """Ask the short name to be typed again for "Volver" (R-K46)."""
    party = await _reask_party(ctx, msg, state, "edit_supplier")
    if party is not None:
        await ask_edit(ctx, "sup_edit_name", "CA-112", party, _reask_draft(state))


async def _reask_email(ctx: CatalogContext, msg: InboundMessage, state: dict[str, Any]) -> None:
    """Ask for the quote email again for "Volver" (R-K46)."""
    party = await _reask_party(ctx, msg, state, "edit_supplier")
    if party is not None:
        await ask_edit(ctx, "sup_email", "CA-122", party, _reask_draft(state))


async def _reask_currency(ctx: CatalogContext, msg: InboundMessage, state: dict[str, Any]) -> None:
    """Ask for the currency again for "Volver" (R-K46)."""
    party = await _reask_party(ctx, msg, state, "edit_supplier")
    if party is None:
        return
    draft = _reask_draft(state)
    rows = _currency_rows("supcur", ctx, draft)
    await ask_edit(ctx, "sup_currency", "CA-124", party, draft, rows)


async def _reask_terms(ctx: CatalogContext, msg: InboundMessage, state: dict[str, Any]) -> None:
    """Ask for the terms again for "Volver" (R-K46)."""
    party = await _reask_party(ctx, msg, state, "edit_supplier")
    if party is None:
        return
    draft = _reask_draft(state)
    if "currency" not in draft:
        await ctx.open("suppliers", msg)
        return
    await tell_current(ctx, party, party.terms)
    await ask_edit(ctx, "sup_terms", "CA-125", party, draft)


async def _reask_bank_name(ctx: CatalogContext, msg: InboundMessage, state: dict[str, Any]) -> None:
    """Ask for the bank name again for "Volver" (R-K46)."""
    party = await _reask_party(ctx, msg, state, "edit_bank")
    if party is not None:
        await ask_edit(ctx, "sup_bank_name", "CA-126", party, _reask_draft(state))


async def _reask_bank_currency(ctx: CatalogContext, msg: InboundMessage, state: dict[str, Any]) -> None:
    """Ask for the account's currency again for "Volver" (R-K46)."""
    party = await _reask_party(ctx, msg, state, "edit_bank")
    if party is None:
        return
    draft = _reask_draft(state)
    if "bank" not in draft:
        await ctx.open("suppliers", msg)
        return
    rows = _currency_rows("supbankcur", ctx, draft)
    await ask_edit(ctx, "sup_bank_currency", "CA-128", party, draft, rows)


async def _reask_bank_account(ctx: CatalogContext, msg: InboundMessage, state: dict[str, Any]) -> None:
    """Ask for the account number again for "Volver" (R-K46)."""
    party = await _reask_party(ctx, msg, state, "edit_bank")
    if party is None:
        return
    draft = _reask_draft(state)
    if not {"bank", "currency"} <= draft.keys():
        await ctx.open("suppliers", msg)
        return
    await ask_edit(ctx, "sup_bank_account", "CA-127", party, draft)


REASK["sup_edit_name"] = _reask_edit_name
REASK["sup_email"] = _reask_email
REASK["sup_currency"] = _reask_currency
REASK["sup_terms"] = _reask_terms
REASK["sup_bank_name"] = _reask_bank_name
REASK["sup_bank_currency"] = _reask_bank_currency
REASK["sup_bank_account"] = _reask_bank_account


@screen("supcats", "edit_supplier")
async def _edit_categories(ctx: CatalogContext, msg: InboundMessage, arg: str) -> None:
    party = await supplier_of(ctx, int(arg) if arg.isdecimal() else None)
    if party is None:
        await ctx.open("suppliers", msg)
        return
    marked = sorted(category.id for category in await parties.party_categories(ctx.conn, party.id))
    draft = stamped({"party_id": party.id, "short_name": party.short_name, "categories": marked})
    available = await parties.categories(ctx.conn)
    if not available:
        await show(
            ctx, "CA-115", [back(ctx, ids.button_id("supplier", record=party.id))], record=party.short_name
        )
        return
    await _show_categories(ctx, "CA-113", draft, available, page=0)


async def _save_categories(
    ctx: CatalogContext,
    party_id: int,
    chosen: Sequence[parties.Category],
    available: Sequence[parties.Category],
) -> None:
    offered = {category.id for category in available}
    # A hidden category has no toggle, so the supplier keeps it (R-C16).
    kept = [c.id for c in await parties.party_categories(ctx.conn, party_id) if c.id not in offered]
    await parties.set_party_categories(
        ctx.conn, party_id, [*kept, *(c.id for c in chosen)], actor=ctx.person, now=ctx.now
    )
    await _saved(ctx, party_id)


@screen("supprices", "view_prices")
async def _supplier_prices(ctx: CatalogContext, msg: InboundMessage, arg: str) -> None:
    """List the products with a price from the supplier; ``arg`` is ``<id>`` or ``p<page>_<id>``."""
    action, _, number = arg.rpartition("_")
    party = await supplier_of(ctx, int(number) if number.isdecimal() else None)
    if party is None:
        await ctx.open("suppliers", msg)
        return
    priced = await prices.supplier_products(ctx.conn, party.id)
    page = int(action[1:]) if action[1:].isdecimal() else 0
    shown = priced[page * _PRODUCT_ROWS : (page + 1) * _PRODUCT_ROWS]
    rows = [button(ids.button_id("product", record=item.product_id), item.name) for item in shown]
    if len(priced) > (page + 1) * _PRODUCT_ROWS:
        rows.append(button(ids.button_id("supprices", f"p{page + 1}", party.id), ctx.texts[texts_es.MORE]))
    rows.append(back(ctx, ids.button_id("supplier", record=party.id)))
    # A name a row had to cut is written out in the message.
    lines = "".join(f"\n{clip(item.name)}" for item in shown if row_title(item.name) != item.name)
    await show(ctx, "CA-129", rows, record=party.short_name, count=len(priced), lines=lines)


def _since(ctx: CatalogContext, party: parties.Party) -> str:
    """Return the month the party was added, on the owner's calendar."""
    return month(party.created_at.astimezone(ZoneInfo(ctx.timezone)).date())


def _draft(ctx: CatalogContext, key: str) -> dict[str, Any] | None:
    """Return the new supplier's draft if the focus still holds one with ``key``."""
    if ctx.focus is None or ctx.focus.state.get("screen") != "newsupplier":
        return None
    draft = ctx.focus.state.get("draft")
    return draft if isinstance(draft, dict) and key in draft else None


def _digits(text: str) -> str:
    return "".join(character for character in text if character.isdigit())
