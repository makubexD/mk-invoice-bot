"""The catalog's home, its search and the supplier, customer and product lists (R-C3, R-C4)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final

from invoicebot.channels.base import Button, InboundMessage
from invoicebot.modules.catalog import doubts, ids, load, parties, products, texts_es
from invoicebot.modules.catalog import search as catalog_search
from invoicebot.modules.catalog.back import REASK, ask_at, back_row
from invoicebot.modules.catalog.format import numbered, row_title
from invoicebot.modules.catalog.handler import (
    INSIDE,
    NEEDS,
    CatalogContext,
    focus_state,
    screen,
    step,
)
from invoicebot.modules.catalog.match import similarity
from invoicebot.modules.catalog.normalize import normalize
from invoicebot.modules.catalog.rights import allowed, require
from invoicebot.modules.catalog.ruc import is_valid_ruc
from invoicebot.modules.catalog.screens_history import home_row
from invoicebot.modules.catalog.suppliers import FLAG, marked_name, party_mark
from invoicebot.modules.catalog.view import back, button, clip, page_number, show

# A list holds at most 10 rows (R-C22); these are what each screen's own rows leave for records.
_HIT_ROWS: Final = 7
# A vendor is Gastos' record (E-D048): the catalog has no card or result line for one.
_HOME_KINDS: Final[tuple[catalog_search.HitKind, ...]] = ("supplier", "customer", "product", "category")
_LIST_ROWS: Final = 6
_SIMILAR_ROWS: Final = 7
_SIMILAR_MIN: Final = 0.5
_MIN_TEXT: Final = 2
_FOUND: Final = "found"
#: The focus step of CA-104, the search-words question (R-K46).
_SEARCH_WORDS: Final = "search"


@dataclass(frozen=True)
class _List:
    """One of the three record lists."""

    title: str
    kind: catalog_search.HitKind
    card: str
    new_screen: str
    new_title: str


_LISTS: Final = {
    "suppliers": _List(texts_es.SUPPLIERS, "supplier", "supplier", "newsupplier", texts_es.NEW_SUPPLIER),
    "customers": _List(texts_es.CUSTOMERS, "customer", "customer", "newcustomer", texts_es.NEW_CUSTOMER),
    "products": _List(texts_es.PRODUCTS, "product", "product", "newproduct", texts_es.NEW_PRODUCT),
}


@screen(ids.HOME, INSIDE)
async def _home(ctx: CatalogContext, _msg: InboundMessage, arg: str) -> None:
    """Show the home; the "Más" of a search typed on it lands here too."""
    if arg.startswith(_FOUND):
        await _next_page(ctx, ids.HOME, arg)
        return
    await _show_home(ctx)


@screen("loadsum", "doubts")
async def _load_summary(ctx: CatalogContext, _msg: InboundMessage, _arg: str) -> None:
    """Show what the first load created (CA-031, R-C24)."""
    made = await load.summary(ctx.conn)
    rows = [
        button(ids.button_id("doubts"), ctx.texts[texts_es.LOAD_REVIEW]),
        button(ids.button_id("doubts", "later"), ctx.texts[texts_es.LATER]),
    ]
    await show(
        ctx,
        "CA-031",
        rows,
        suppliers=made.suppliers,
        unverified=made.unverified,
        products=made.products,
        names=made.names,
        prices=made.prices,
        doubts=made.doubts,
    )


async def _show_home(ctx: CatalogContext) -> None:
    """Show the counts and the catalog's sections."""
    open_doubts = await doubts.count_open(ctx.conn)
    sections = (
        ("suppliers", ctx.texts[texts_es.SUPPLIERS]),
        ("customers", ctx.texts[texts_es.CUSTOMERS]),
        ("products", ctx.texts[texts_es.PRODUCTS]),
        ("categories", ctx.texts[texts_es.CATEGORIES]),
        ("doubts", ctx.texts[texts_es.REVIEW_DOUBTS].format(n=open_doubts)),
    )
    rows = [button(ids.button_id(name), title) for name, title in sections]
    if allowed(ctx.areas, "edit_vendor_email"):
        rows.append(button(ids.button_id("vmails"), ctx.texts["CA-253"]))
    history = home_row(ctx)
    if history is not None:
        rows.append(history)
    await ctx.set_focus(ids.HOME, focus_state(ids.HOME))
    await show(
        ctx,
        "CA-001",
        [*rows, _last_row(ctx)],
        suppliers=await parties.count_parties(ctx.conn, "supplier"),
        customers=await parties.count_parties(ctx.conn, "customer"),
        products=await products.count_products(ctx.conn),
        doubts=open_doubts,
    )


def _last_row(ctx: CatalogContext) -> Button:
    """Return "Volver" to Admin for an admin; ``/admin`` is closed to anyone else (R-C3)."""
    if "admin" in ctx.areas:
        return back(ctx, ids.ADMIN_MENU)
    return button(ids.button_id("exit"), ctx.texts[texts_es.EXIT])


@screen("exit", INSIDE)
async def _leave(ctx: CatalogContext, _msg: InboundMessage, _arg: str) -> None:
    """Leave the catalog and say so."""
    await ctx.close_focus()
    await show(ctx, "CA-210")


@screen("suppliers", "view_suppliers")
async def _suppliers(ctx: CatalogContext, _msg: InboundMessage, arg: str) -> None:
    await _list_screen(ctx, "suppliers", arg)


@screen("customers", "view_customers")
async def _customers(ctx: CatalogContext, _msg: InboundMessage, arg: str) -> None:
    await _list_screen(ctx, "customers", arg)


@screen("products", "view_products")
async def _products(ctx: CatalogContext, _msg: InboundMessage, arg: str) -> None:
    await _list_screen(ctx, "products", arg)


@step(ids.HOME, INSIDE)
async def _typed_on_home(ctx: CatalogContext, msg: InboundMessage, text: str) -> None:
    await _search(ctx, ids.HOME, text, page=0, msg=msg)


@step("suppliers", "view_suppliers")
async def _typed_on_suppliers(ctx: CatalogContext, msg: InboundMessage, text: str) -> None:
    await _search(ctx, "suppliers", text, page=0, msg=msg)


@step("customers", "view_customers")
async def _typed_on_customers(ctx: CatalogContext, _msg: InboundMessage, text: str) -> None:
    await _search(ctx, "customers", text, page=0)


@step("products", "view_products")
async def _typed_on_products(ctx: CatalogContext, _msg: InboundMessage, text: str) -> None:
    await _search(ctx, "products", text, page=0)


@screen("similar", INSIDE)
async def _similar(ctx: CatalogContext, _msg: InboundMessage, _arg: str) -> None:
    """List the products whose names are close to the typed text, best first (A5)."""
    text = _draft_text(ctx)
    if text is None:
        await _show_home(ctx)
        return
    found = await _similar_products(ctx, text)
    to_home = back(ctx, ids.HOME_BUTTON)
    if not found:
        create = button(ids.CREATE_PRODUCT, ctx.texts[texts_es.CREATE_PRODUCT])
        await show(ctx, "CA-103", [create, to_home])
        return
    rows = [button(ids.button_id("product", record=item_id), name) for item_id, name in found]
    lines = numbered([clip(name) for _, name in found])
    await show(ctx, "CA-102", [*rows, to_home], text=clip(text), lines=lines)


async def _list_screen(ctx: CatalogContext, name: str, arg: str) -> None:
    """Show one page of a record list, or the next page of a search typed on it."""
    if arg.startswith(_FOUND):
        await _next_page(ctx, name, arg)
        return
    listed = _LISTS[name]
    page = _page_of(arg)
    records = await _records(ctx, listed, offset=page * _LIST_ROWS)
    if listed.kind == "product":
        count = await products.count_products(ctx.conn)
    else:
        count = await parties.count_parties(ctx.conn, listed.kind)
    shown = records[:_LIST_ROWS]
    rows = [button(ids.button_id(listed.card, record=item_id), title) for item_id, title, _ in shown]
    if len(records) > _LIST_ROWS:
        rows.append(button(ids.button_id(name, "page", page + 1), ctx.texts[texts_es.MORE]))
    rows += [
        button(ids.button_id(listed.new_screen), ctx.texts[listed.new_title]),
        button(ids.button_id("hidden", name), ctx.texts[texts_es.HIDDEN]),
        back(ctx, ids.HOME_BUTTON),
    ]
    # A name a row had to cut is written out in the message.
    cut = [clip(full) for _, title, full in shown if row_title(title) != title]
    lines = "".join(f"\n{line}" for line in cut)
    await ctx.set_focus(name, focus_state(name, page=page))
    await show(ctx, "CA-105", rows, title=ctx.texts[listed.title], count=count, lines=lines)


async def _records(ctx: CatalogContext, listed: _List, *, offset: int) -> list[tuple[int, str, str]]:
    """Return one row more than a page of ``(id, row title, full name)``, to tell if more follow."""
    if listed.kind == "product":
        found = await products.list_products(ctx.conn, offset=offset, limit=_LIST_ROWS + 1)
        return [(product.id, product.name, product.name) for product in found]
    listed_parties = await parties.list_parties(ctx.conn, listed.kind, offset=offset, limit=_LIST_ROWS + 1)
    rows = []
    for party in listed_parties:
        row = marked_name(party.short_name, party.sunat_estado, party.sunat_condicion)
        rows.append((party.id, row, party.short_name))
    return rows


async def _next_page(ctx: CatalogContext, name: str, arg: str) -> None:
    """Show another page of the last search, if the person is still on it."""
    text = _draft_text(ctx)
    if text is None or ctx.focus is None or ctx.focus.step != name:
        await _show_home(ctx)
        return
    await _search(ctx, name, text, page=_page_of(arg))


async def _search(
    ctx: CatalogContext, name: str, text: str, *, page: int, msg: InboundMessage | None = None
) -> None:
    """Answer text typed on the home (every kind) or on a list (its kind only) (R-C4, R-K46)."""
    if len(text) < _MIN_TEXT:
        await _ask_search_words(ctx, focus_state(name, page=page))
        return
    listed = _LISTS.get(name)
    kinds = _HOME_KINDS if listed is None else (listed.kind,)
    hits = await catalog_search.search(
        ctx.conn, text, kinds=kinds, offset=page * _HIT_ROWS, limit=_HIT_ROWS + 1
    )
    await ctx.set_focus(name, focus_state(name, page=page, draft={"text": text}))
    if hits:
        await _show_hits(ctx, name, hits, page=page)
    elif msg is not None and name in (ids.HOME, "suppliers") and is_valid_ruc(text):
        # An unknown RUC typed here is a new supplier (R-C4).
        await ctx.take("sup_ruc", msg, text)
    else:
        await _show_nothing(ctx, listed, text)


async def _ask_search_words(ctx: CatalogContext, state: Mapping[str, Any]) -> None:
    """Ask for search words, with "Volver" to the catalog menu (R-K46)."""
    await ask_at(ctx, _SEARCH_WORDS, {**state, "target": [ids.HOME, ""]})
    await show(ctx, "CA-104", [back_row(ctx)])


@step(_SEARCH_WORDS, INSIDE)
async def _typed_at_search_words(ctx: CatalogContext, msg: InboundMessage, text: str) -> None:
    """Search the screen whose CA-104 question was asked, with its right (R-K46, R-C4, R-C18)."""
    state = ctx.focus.state if ctx.focus is not None else {}
    name = str(state.get("screen", ids.HOME))
    page = state.get("page", 0)
    needs = NEEDS.get(("step", name))
    if needs is not None:
        require(ctx.areas, needs)
    await _search(ctx, name, text, page=page if isinstance(page, int) else 0, msg=msg)


async def _reask_search_words(ctx: CatalogContext, _msg: InboundMessage, state: dict[str, Any]) -> None:
    """Re-ask for search words, checking the right of the typed step it came from (R-K46, R-C18)."""
    needs = NEEDS.get(("step", str(state.get("screen", ids.HOME))))
    if needs is not None:
        require(ctx.areas, needs)
    await _ask_search_words(ctx, state)


REASK[_SEARCH_WORDS] = _reask_search_words


async def _show_hits(
    ctx: CatalogContext, name: str, hits: Sequence[catalog_search.Hit], *, page: int
) -> None:
    shown = hits[:_HIT_ROWS]
    rows = [
        button(
            ids.button_id(hit.kind, record=hit.id),
            marked_name(hit.title, hit.sunat_estado, hit.sunat_condicion),
        )
        for hit in shown
    ]
    if len(hits) > _HIT_ROWS:
        rows.append(button(ids.button_id(name, _FOUND, page + 1), ctx.texts[texts_es.MORE]))
    listed = _LISTS.get(name, _LISTS["suppliers"])
    rows += [
        button(ids.button_id(listed.new_screen), ctx.texts[listed.new_title]),
        back(ctx, ids.HOME_BUTTON),
    ]
    lines = numbered([_hit_line(ctx, hit) for hit in shown])
    await show(ctx, "CA-101", rows, lines=lines)


def _hit_line(ctx: CatalogContext, hit: catalog_search.Hit) -> str:
    line = ctx.texts[texts_es.HIT_LINES[hit.kind]].format(title=clip(hit.title), detail=hit.detail)
    mark = party_mark(hit.sunat_estado, hit.sunat_condicion)
    return line if mark is None else f"{line} {FLAG}{mark}"


async def _show_nothing(ctx: CatalogContext, listed: _List | None, text: str) -> None:
    """Offer to create the product; on a party list, to add one."""
    if listed is None or listed.kind == "product":
        choices = [
            button(ids.CREATE_PRODUCT, ctx.texts[texts_es.CREATE_PRODUCT]),
            button(ids.SEARCH_SIMILAR, ctx.texts[texts_es.SEARCH_SIMILAR]),
        ]
        await show(ctx, "CA-013", choices, text=clip(text))
        return
    choices = [
        button(ids.button_id(listed.new_screen), ctx.texts[listed.new_title]),
        back(ctx, ids.HOME_BUTTON),
    ]
    await show(ctx, "CA-103", choices)


async def _similar_products(ctx: CatalogContext, text: str) -> list[tuple[int, str]]:
    """Return up to a page of ``(id, name)`` scoring at least the similarity floor, best first."""
    key = normalize(text, ctx.catalog.dictionary)
    best: dict[int, float] = {}
    for candidate in await products.candidates(ctx.conn, ctx.catalog.dictionary):
        score = similarity(key, candidate.key)
        if score >= _SIMILAR_MIN and score > best.get(candidate.product_id, 0.0):
            best[candidate.product_id] = score
    ranked = sorted(best, key=lambda product_id: (-best[product_id], product_id))
    found = []
    for product_id in ranked[:_SIMILAR_ROWS]:
        product = await products.get_product(ctx.conn, product_id)
        if product is not None:
            found.append((product.id, product.name))
    return found


def _draft_text(ctx: CatalogContext) -> str | None:
    """Return the text the person last searched for, if their focus still holds one."""
    if ctx.focus is None:
        return None
    draft = ctx.focus.state.get("draft")
    return draft.get("text") if isinstance(draft, dict) else None


def _page_of(arg: str) -> int:
    """Read the page number at the end of ``page_<n>`` or ``found_<n>``; the first page otherwise."""
    return page_number(arg.rpartition("_")[2])
