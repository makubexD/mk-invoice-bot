"""Adding a supplier: its RUC, what SUNAT says, a short name and its categories (R-C5 to R-C8).

Until it is saved the supplier lives in the focus draft: the RUC, SUNAT's facts (``source`` is
None when nobody answered), the short name and the ids of the marked categories.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import asdict
from typing import Any, Final
from zoneinfo import ZoneInfo

from invoicebot.channels.base import InboundMessage
from invoicebot.modules.catalog import ids, parties, texts_es
from invoicebot.modules.catalog.format import month
from invoicebot.modules.catalog.handler import CatalogContext, focus_state, screen, step
from invoicebot.modules.catalog.ruc import rucs_in_text
from invoicebot.modules.catalog.suppliers import (
    Existing,
    Found,
    Invalid,
    SupplierFacts,
    Unknown,
    flagged,
    lookup_supplier,
    verification_for,
)
from invoicebot.modules.catalog.view import back, button, show

# A reply this short made of digits and separators is a RUC; anything else is a forwarded email.
_TYPED_RUC: Final = re.compile(r"[0-9 -]{1,15}")
_LEGAL_FORMS: Final = frozenset({"SAC", "SA", "SRL", "EIRL", "SAA"})
_SHORT_NAME_SUGGESTED: Final = 20
_SHORT_NAME_MAX: Final = 40
#: With "Más" and "Listo" a page of categories fills the list's 10 rows.
_CATEGORY_ROWS: Final = 8
#: How many RUCs of an email are offered: the list's 10 rows but "Volver".
_RUC_ROWS: Final = 9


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


@screen("newsupplier")
async def _new_supplier(ctx: CatalogContext, _msg: InboundMessage, _arg: str) -> None:
    await ctx.set_focus("sup_ruc", focus_state("newsupplier"))
    await show(ctx, "CA-002")


@step("sup_ruc")
@step("sup_pick_ruc")
async def _typed_ruc(ctx: CatalogContext, msg: InboundMessage, text: str) -> None:
    """Look up a typed RUC, or the one in a forwarded email (R-C5)."""
    await ctx.set_focus("sup_ruc", focus_state("newsupplier"))
    if _TYPED_RUC.fullmatch(text):
        await _look_up(ctx, msg, text)
        return
    found = rucs_in_text(text, exclude=ctx.catalog.deps.company_ruc)
    if not found:
        await show(ctx, "CA-004")
    elif len(found) == 1:
        await _look_up(ctx, msg, found[0])
    else:
        offered = found[:_RUC_ROWS]
        await ctx.set_focus("sup_pick_ruc", focus_state("newsupplier", draft={"rucs": offered}))
        rows = [button(ids.button_id("suppick", record=int(ruc)), ruc) for ruc in offered]
        await show(ctx, "CA-110", [*rows, back(ids.HOME_BUTTON)])


@screen("suppick")
async def _picked_ruc(ctx: CatalogContext, msg: InboundMessage, arg: str) -> None:
    draft = _draft(ctx, "rucs")
    if draft is None or arg not in draft["rucs"]:
        await ctx.open("suppliers", msg)
        return
    await ctx.set_focus("sup_ruc", focus_state("newsupplier"))
    await _look_up(ctx, msg, arg)


async def _look_up(ctx: CatalogContext, msg: InboundMessage, text: str) -> None:
    """Ask the catalog and SUNAT about a RUC and say what comes next (R-C6, R-C7)."""
    outcome = await lookup_supplier(ctx.conn, ctx.catalog.deps.sunat, text)
    if isinstance(outcome, Invalid):
        await show(ctx, "CA-003", reason=outcome.reason)
    elif isinstance(outcome, Existing):
        await _already_there(ctx, msg, outcome.party)
    elif isinstance(outcome, Unknown):
        await show(ctx, "CA-005", ruc=_digits(text))
    elif isinstance(outcome, Found):
        draft = asdict(outcome.facts)
        if flagged(outcome.facts.estado, outcome.facts.condicion) is None:
            await _ask_name(ctx, draft)
        else:
            await _warn(ctx, draft)
    else:
        draft = {"ruc": _digits(text), "source": None}
        await ctx.set_focus("sup_name", focus_state("newsupplier", draft=draft))
        await show(ctx, "CA-007")


async def _already_there(ctx: CatalogContext, msg: InboundMessage, party: parties.Party) -> None:
    await show(ctx, "CA-006", short_name=party.short_name, since=_since(ctx, party))
    await ctx.open(party.kind, msg, str(party.id))


async def _warn(ctx: CatalogContext, draft: dict[str, Any]) -> None:
    await ctx.set_focus("sup_flagged", focus_state("newsupplier", draft=draft))
    rows = [
        button(ids.button_id("supkeep"), texts_es.KEEP_ANYWAY),
        button(ids.button_id("supdrop"), texts_es.DROP),
    ]
    await show(
        ctx,
        "CA-008",
        rows,
        legal_name=draft["legal_name"],
        estado=draft["estado"].lower(),
        condicion=draft["condicion"].lower(),
    )


@step("sup_flagged")
async def _typed_on_warning(ctx: CatalogContext, msg: InboundMessage, _text: str) -> None:
    draft = _draft(ctx, "legal_name")
    if draft is None:
        await ctx.open("suppliers", msg)
        return
    await _warn(ctx, draft)


@screen("supkeep")
async def _keep_anyway(ctx: CatalogContext, msg: InboundMessage, _arg: str) -> None:
    draft = _draft(ctx, "legal_name")
    if draft is None:
        await ctx.open("suppliers", msg)
        return
    await _ask_name(ctx, draft)


@screen("supdrop")
async def _drop(ctx: CatalogContext, msg: InboundMessage, _arg: str) -> None:
    await show(ctx, "CA-111")
    await ctx.open("suppliers", msg)


async def _ask_name(ctx: CatalogContext, draft: dict[str, Any]) -> None:
    """Show what SUNAT says and ask the short name, suggesting one (R-C6)."""
    await ctx.set_focus("sup_name", focus_state("newsupplier", draft=draft))
    suggestion = suggest_short_name(draft["legal_name"])
    rows = [button(ids.button_id("supname"), suggestion)] if suggestion else []
    rows.append(button(ids.button_id("supother"), texts_es.TYPE_ANOTHER))
    await show(
        ctx,
        "CA-010",
        rows,
        legal_name=draft["legal_name"],
        estado=draft["estado"].lower(),
        condicion=draft["condicion"].lower(),
        address=draft["address"] or texts_es.NO_ADDRESS,
    )


@screen("supname")
async def _take_suggestion(ctx: CatalogContext, msg: InboundMessage, _arg: str) -> None:
    draft = _draft(ctx, "legal_name")
    if draft is None:
        await ctx.open("suppliers", msg)
        return
    await _choose_categories(ctx, {**draft, "short_name": suggest_short_name(draft["legal_name"])})


@screen("supother")
async def _type_another(ctx: CatalogContext, msg: InboundMessage, _arg: str) -> None:
    if _draft(ctx, "ruc") is None:
        await ctx.open("suppliers", msg)
        return
    await show(ctx, "CA-112")


@step("sup_name")
async def _typed_name(ctx: CatalogContext, msg: InboundMessage, text: str) -> None:
    draft = _draft(ctx, "ruc")
    if draft is None:
        await ctx.open("suppliers", msg)
        return
    if not 1 <= len(text) <= _SHORT_NAME_MAX:
        await show(ctx, "CA-112")
        return
    await _choose_categories(ctx, {**draft, "short_name": text})


async def _choose_categories(ctx: CatalogContext, draft: dict[str, Any], *, page: int = 0) -> None:
    """Show a page of category toggles, or say there are none and save nothing."""
    available = await parties.categories(ctx.conn)
    if not available:
        await ctx.set_focus(ids.HOME, focus_state(ids.HOME))
        await show(ctx, "CA-115", [back(ids.HOME_BUTTON)])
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
    await ctx.set_focus("sup_categories", focus_state("newsupplier", page=page, draft=draft))
    rows = []
    for category in available[page * _CATEGORY_ROWS : (page + 1) * _CATEGORY_ROWS]:
        marked = category.id in draft["categories"]
        title = texts_es.MARKED.format(name=category.name) if marked else category.name
        rows.append(button(ids.button_id("supcat", "toggle", category.id), title))
    if len(available) > _CATEGORY_ROWS:
        # "Más" goes round, so an earlier page's marks can be reached again.
        following = 0 if (page + 1) * _CATEGORY_ROWS >= len(available) else page + 1
        rows.append(button(ids.button_id("supcat", "page", following), texts_es.MORE))
    rows.append(button(ids.button_id("supcat", "done"), texts_es.DONE))
    await show(ctx, text_id, rows, record=draft["short_name"])


@screen("supcat")
async def _category_press(ctx: CatalogContext, msg: InboundMessage, arg: str) -> None:
    draft = _draft(ctx, "categories")
    if draft is None or ctx.focus is None:
        await ctx.open("suppliers", msg)
        return
    action, _, number = arg.partition("_")
    available = await parties.categories(ctx.conn)
    page = ctx.focus.state["page"]
    if action == "done":
        await _finish(ctx, draft, available, page=page)
        return
    if action == "page" and number.isdecimal():
        page = int(number)
    elif action == "toggle" and number.isdecimal():
        draft = {**draft, "categories": sorted(set(draft["categories"]) ^ {int(number)})}
    await _show_categories(ctx, "CA-113", draft, available, page=page)


@step("sup_categories")
async def _typed_on_categories(ctx: CatalogContext, msg: InboundMessage, _text: str) -> None:
    await _category_press(ctx, msg, "")


async def _finish(
    ctx: CatalogContext, draft: dict[str, Any], available: Sequence[parties.Category], *, page: int
) -> None:
    # A category hidden since it was marked is left out.
    chosen = [category for category in available if category.id in draft["categories"]]
    if not chosen:
        await _show_categories(ctx, "CA-114", draft, available, page=page)
        return
    existing = await parties.party_by_ruc(ctx.conn, draft["ruc"])
    if existing is not None:
        # Added from another chat while this one was choosing.
        await show(ctx, "CA-006", short_name=existing.short_name, since=_since(ctx, existing))
        await ctx.set_focus("suppliers", focus_state("suppliers"))
        return
    await _save(ctx, draft, chosen)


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
        button(ids.button_id("newcontact", record=party.id), texts_es.ADD_CONTACT),
        button(ids.button_id("supplier", record=party.id), texts_es.SEE_CARD),
        button(ids.button_id("suppliers"), texts_es.DONE),
    ]
    await show(
        ctx,
        "CA-011",
        rows,
        record=party.short_name,
        categories=", ".join(category.name for category in chosen),
        missing=", ".join(texts_es.MISSING[lack] for lack in lacks),
    )
    mark = None if facts is None else flagged(facts.estado, facts.condicion)
    if mark is not None:
        await show(ctx, "CA-116", record=party.short_name, condicion=mark)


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
