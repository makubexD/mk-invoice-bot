"""The price screens: a product's price history, a new price and a correction (R-C17).

Prices are only ever added: a correction is a new row naming the one it replaces, which is shown
struck through. The focus keeps the product's id in ``record``.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from decimal import Decimal
from typing import Any, Final
from zoneinfo import ZoneInfo

from invoicebot.channels.base import InboundMessage
from invoicebot.kernel.context import heading
from invoicebot.kernel.shown import file_name
from invoicebot.kernel.store import person_names
from invoicebot.modules.catalog import ids, parties, prices, products, texts_es
from invoicebot.modules.catalog import search as catalog_search
from invoicebot.modules.catalog.back import REASK, ask_at, back_row
from invoicebot.modules.catalog.format import currency_word, day, money, month, numbered, row_title, strike
from invoicebot.modules.catalog.handler import CatalogContext, focus_state, screen, step
from invoicebot.modules.catalog.rights import require
from invoicebot.modules.catalog.screens_suppliers import supplier_of
from invoicebot.modules.catalog.suppliers import marked_name
from invoicebot.modules.catalog.view import back, button, clip, show

_SCREEN: Final = "prices"
_SOURCE: Final = "typed"
#: What a text with buttons takes on both channels, the heading included (R-C22).
_TEXT_MAX: Final = 1024
_HISTORY_LINES: Final = 20
#: With "Otro proveedor" and "Volver" these and a search's suppliers fit the list's 10 rows.
_SUGGESTED_ROWS: Final = 7
_FOUND_ROWS: Final = 8
#: With "Más" and "Volver" a page of prices to correct fills the list's 10 rows.
_FIX_ROWS: Final = 8
_SEARCH_MIN: Final = 2
_SUPPLIER_STEPS: Final = ("price_supplier", "price_supplier_search")
_SUPPLIER_HITS: Final[tuple[catalog_search.HitKind, ...]] = ("supplier",)
_CURRENCY_MARKS: Final = re.compile(r"S/|US\$|€|\s", re.IGNORECASE)
_GROUPED: Final = re.compile(r"[1-9][0-9]{0,2}(,[0-9]{3})+(\.[0-9]*)?")
# Below 10^8 with at most 4 decimals, as the amount column holds it.
_AMOUNT: Final = re.compile(r"[0-9]{1,8}(\.[0-9]{1,4})?")


def parse_amount(text: str) -> Decimal | None:
    """Return the price typed, or None when it is not one.

    The point is the decimal mark. A comma only groups thousands ("2,500.00"), so one
    anywhere else, as in "119,90", is None.
    """
    bare = _CURRENCY_MARKS.sub("", text)
    if _GROUPED.fullmatch(bare):
        bare = bare.replace(",", "")
    if not _AMOUNT.fullmatch(bare):
        return None
    amount = Decimal(bare)
    return amount if amount > 0 else None


@screen(_SCREEN, "view_prices")
async def _price_history(ctx: CatalogContext, msg: InboundMessage, arg: str) -> None:
    product = await _product(ctx, int(arg) if arg.isdecimal() else None)
    if product is None:
        await ctx.open("products", msg)
        return
    await _show_history(ctx, product)


@step("price_list", "view_prices")
async def _typed_on_history(ctx: CatalogContext, msg: InboundMessage, _text: str) -> None:
    await _price_history(ctx, msg, str(_record(ctx)))


async def _show_history(ctx: CatalogContext, product: products.Product) -> None:
    """Show every price by supplier, newest first (A6)."""
    await ctx.set_focus("price_list", focus_state(_SCREEN, record=product.id))
    history = await prices.prices_for(ctx.conn, product.id)
    add = button(ids.button_id("pricenew", record=product.id), ctx.texts[texts_es.ADD_PRICE])
    to_card = back(ctx, ids.button_id("product", record=product.id))
    record = _heading(ctx, product)
    if not history:
        await show(ctx, "CA-181", [add, to_card], record=record)
        return
    fix = button(ids.button_id("pricefix", record=product.id), ctx.texts[texts_es.FIX_PRICE])
    lines = await _history_lines(ctx, history, room=_TEXT_MAX - len(heading(ids.AREA, record)) - 1)
    await show(ctx, "CA-180", [add, fix, to_card], record=record, lines=lines)


async def _history_lines(ctx: CatalogContext, history: Sequence[prices.Price], *, room: int) -> str:
    """Return the listing in ``room`` characters and 20 lines, saying how many rows are left out.

    A struck character counts twice: its combining mark is a character too.
    """
    names = await _names(ctx)
    suppliers = await _supplier_names(ctx, history)
    shown: list[str] = []
    party_id = None
    for position, price in enumerate(history):
        added = [] if price.party_id == party_id else [suppliers[price.party_id]]
        added.append(_history_line(ctx, price, names))
        left = len(history) - position - 1
        # While rows follow, the closing line that would count them must still fit.
        closing = [ctx.texts[texts_es.PIECES["more_rows"]].format(count=left)] if left else []
        too_long = len("\n".join([*shown, *added, *closing])) > room
        if too_long or len(shown) + len(added) > _HISTORY_LINES:
            shown.append(ctx.texts[texts_es.PIECES["more_rows"]].format(count=left + 1))
            break
        shown += added
        party_id = price.party_id
    return "\n".join(shown)


def _history_line(ctx: CatalogContext, price: prices.Price, names: dict[str, str]) -> str:
    amount = money(price.amount, price.currency)
    when = month(price.priced_on)
    if price.corrected_at is not None:
        return ctx.texts[texts_es.PIECES["corrected_price"]].format(
            amount=strike(amount),
            month=when,
            name=_name(names, price.corrected_by_person),
            day=day(price.corrected_at.astimezone(ZoneInfo(ctx.timezone)).date()),
        )
    source = ctx.texts[texts_es.PRICE_SOURCES[price.source]].format(
        ref=file_name(price.source_ref, 60) if price.source_ref else texts_es.FORMATS["empty"],
        name=_name(names, price.created_by),
    )
    return texts_es.FORMATS["history_price"].format(amount=amount, month=when, source=source)


@screen("pricenew", "add_price")
async def _new_price(ctx: CatalogContext, msg: InboundMessage, arg: str) -> None:
    """Offer the suppliers who have priced the product, newest price first."""
    product = await _product(ctx, int(arg) if arg.isdecimal() else None)
    if product is None:
        await ctx.open("products", msg)
        return
    await _ask_supplier(ctx, product)


async def _ask_supplier(ctx: CatalogContext, product: products.Product) -> None:
    offered = []
    for party_id in await prices.suppliers_for(ctx.conn, product.id):
        party = await supplier_of(ctx, party_id)
        if party is not None and party.hidden_at is None:
            name = marked_name(party.short_name, party.sunat_estado, party.sunat_condicion)
            offered.append((party.id, name))
    await ctx.set_focus("price_supplier", focus_state(_SCREEN, record=product.id))
    other = button(ids.button_id("pricesearch"), ctx.texts[texts_es.OTHER_SUPPLIER])
    await _show_suppliers(ctx, product, offered[:_SUGGESTED_ROWS], [other])


async def _show_suppliers(
    ctx: CatalogContext,
    product: products.Product,
    offered: Sequence[tuple[int, str]],
    extra: Sequence[Any],
) -> None:
    # The product is in the id: prices are only added, so an old row must not price another one.
    rows = [button(ids.button_id("pricesup", str(product.id), party_id), name) for party_id, name in offered]
    # A name a row had to cut is written out in the message.
    cut = [clip(name) for _, name in offered if row_title(name) != name]
    lines = "".join(f"\n{line}" for line in cut)
    to_prices = back(ctx, ids.button_id(_SCREEN, record=product.id))
    await show(ctx, "CA-182", [*rows, *extra, to_prices], record=_heading(ctx, product), lines=lines)


@screen("pricesearch", "add_price")
async def _other_supplier(ctx: CatalogContext, msg: InboundMessage, _arg: str) -> None:
    product = await _product(ctx, _record(ctx))
    if product is None:
        await ctx.open("products", msg)
        return
    await _ask_which_supplier(ctx, product)


def _question_state(
    product: products.Product, focus_step: str, draft: Mapping[str, Any] | None = None
) -> dict[str, Any]:
    """Return the state of one price question, with "Volver" to the price history (R-K46)."""
    return {
        **focus_state(_SCREEN, record=product.id, draft=None if draft is None else dict(draft)),
        "field": focus_step,
        "target": [_SCREEN, product.id],
    }


async def _ask_which_supplier(ctx: CatalogContext, product: products.Product) -> None:
    """Ask for part of the supplier's name (CA-183), with "Volver" (R-K46)."""
    await ask_at(ctx, "price_supplier_search", _question_state(product, "price_supplier_search"))
    await show(ctx, "CA-183", [back_row(ctx)], record=_heading(ctx, product))


@step("price_supplier", "add_price")
@step("price_supplier_search", "add_price")
async def _typed_supplier(ctx: CatalogContext, msg: InboundMessage, text: str) -> None:
    product = await _product(ctx, _record(ctx))
    if product is None:
        await ctx.open("products", msg)
        return
    if len(text) < _SEARCH_MIN:
        await _ask_which_supplier(ctx, product)
        return
    hits = await catalog_search.search(ctx.conn, text, kinds=_SUPPLIER_HITS, limit=_FOUND_ROWS)
    await ask_at(ctx, "price_supplier_search", _question_state(product, "price_supplier_search"))
    if not hits:
        to_prices = back(ctx, ids.button_id(_SCREEN, record=product.id))
        await show(ctx, "CA-103", [to_prices], record=_heading(ctx, product))
        return
    found = [(hit.id, marked_name(hit.title, hit.sunat_estado, hit.sunat_condicion)) for hit in hits]
    await _show_suppliers(ctx, product, found, [])


@screen("pricesup", "add_price")
async def _picked_supplier(ctx: CatalogContext, msg: InboundMessage, arg: str) -> None:
    asked_for, _, number = arg.partition("_")
    product = await _product(ctx, _record(ctx))
    supplier = await supplier_of(ctx, int(number) if number.isdecimal() else None)
    asking = ctx.focus is not None and ctx.focus.step in _SUPPLIER_STEPS
    if product is None or supplier is None or not asking or asked_for != str(product.id):
        await ctx.open("products", msg)
        return
    await _ask_amount(ctx, product, supplier)


async def _ask_amount(ctx: CatalogContext, product: products.Product, supplier: parties.Party) -> None:
    """Ask for the new price (CA-184), with "Volver" (R-K46)."""
    state = _question_state(product, "price_amount", {"supplier": supplier.id})
    await ask_at(ctx, "price_amount", state)
    await show(
        ctx,
        "CA-184",
        [back_row(ctx)],
        record=_heading(ctx, product),
        unit=product.purchase_unit or ctx.texts[texts_es.UNKNOWN_UNIT],
        currency_word=currency_word(ctx.texts, supplier.currency),
    )


@step("price_amount", "add_price")
async def _typed_amount(ctx: CatalogContext, msg: InboundMessage, text: str) -> None:
    product = await _product(ctx, _record(ctx))
    supplier = await supplier_of(ctx, _drafted(ctx, "supplier"))
    if product is None or supplier is None:
        await ctx.open("products", msg)
        return
    amount = parse_amount(text)
    if amount is None:
        await show(ctx, "CA-185", [back_row(ctx)], record=_heading(ctx, product))
        return
    today = ctx.now.astimezone(ZoneInfo(ctx.timezone)).date()
    new = prices.NewPrice(
        product.id, supplier.id, amount, supplier.currency, product.purchase_unit, today, _SOURCE, None
    )
    await _store(ctx, new)
    names = await _names(ctx)
    await show(
        ctx,
        "CA-016",
        record=_heading(ctx, product),
        supplier=supplier.short_name,
        amount=money(amount, new.currency),
        month=month(today),
        source=ctx.texts[texts_es.PRICE_SOURCES[_SOURCE]].format(name=_name(names, ctx.person)),
    )
    await _show_history(ctx, product)


@screen("pricefix", "add_price")
async def _fix(ctx: CatalogContext, msg: InboundMessage, arg: str) -> None:
    product = await _product(ctx, int(arg) if arg.isdecimal() else None)
    if product is None:
        await ctx.open("products", msg)
        return
    await _pick_price(ctx, product, page=0)


@screen("pricefixpage", "add_price")
async def _more_to_fix(ctx: CatalogContext, msg: InboundMessage, arg: str) -> None:
    product = await _product(ctx, _record(ctx))
    number = arg.rpartition("_")[2]
    if product is None or not number.isdecimal():
        await ctx.open("products", msg)
        return
    await _pick_price(ctx, product, page=int(number))


async def _pick_price(ctx: CatalogContext, product: products.Product, *, page: int) -> None:
    """List the prices that can still be corrected, newest first."""
    live = [p for p in await prices.prices_for(ctx.conn, product.id) if p.corrected_by is None]
    live.sort(key=lambda price: (price.priced_on, price.id), reverse=True)
    if not live:
        await _show_history(ctx, product)
        return
    if page * _FIX_ROWS >= len(live):
        page = 0
    await ctx.set_focus("price_fix_pick", focus_state(_SCREEN, page=page, record=product.id))
    shown = live[page * _FIX_ROWS : (page + 1) * _FIX_ROWS]
    suppliers = await _supplier_names(ctx, shown)
    rows = []
    for price in shown:
        title = texts_es.FORMATS["price_row"].format(
            supplier=suppliers[price.party_id], amount=money(price.amount, price.currency)
        )
        rows.append(button(ids.button_id("pricerow", record=price.id), title))
    if (page + 1) * _FIX_ROWS < len(live):
        rows.append(button(ids.button_id("pricefixpage", "page", page + 1), ctx.texts[texts_es.MORE]))
    rows.append(back(ctx, ids.button_id(_SCREEN, record=product.id)))
    # A row cuts the amount of a long name, so every choice is written out.
    lines = numbered(
        [
            texts_es.FORMATS["price_choice"].format(
                supplier=suppliers[price.party_id],
                amount=money(price.amount, price.currency),
                month=month(price.priced_on),
            )
            for price in shown
        ]
    )
    await show(ctx, "CA-186", rows, record=_heading(ctx, product), lines=lines)


@step("price_fix_pick", "add_price")
async def _typed_on_pick(ctx: CatalogContext, msg: InboundMessage, _text: str) -> None:
    await _more_to_fix(ctx, msg, str(0 if ctx.focus is None else ctx.focus.state["page"]))


@screen("pricerow", "add_price")
async def _picked_price(ctx: CatalogContext, msg: InboundMessage, arg: str) -> None:
    product = await _product(ctx, _record(ctx))
    price = None if product is None else await _correctable(ctx, product, arg)
    if product is None or price is None:
        await ctx.open("products", msg)
        return
    await _ask_correct_amount(ctx, product, price)


async def _ask_correct_amount(ctx: CatalogContext, product: products.Product, price: prices.Price) -> None:
    """Ask for the corrected price (CA-187), with "Volver" (R-K46)."""
    state = _question_state(product, "price_fix_amount", {"price": price.id})
    await ask_at(ctx, "price_fix_amount", state)
    await show(
        ctx,
        "CA-187",
        [back_row(ctx)],
        record=_heading(ctx, product),
        unit=product.purchase_unit or ctx.texts[texts_es.UNKNOWN_UNIT],
        currency_word=currency_word(ctx.texts, price.currency),
    )


@step("price_fix_amount", "add_price")
async def _typed_correction(ctx: CatalogContext, msg: InboundMessage, text: str) -> None:
    product = await _product(ctx, _record(ctx))
    if product is None:
        await ctx.open("products", msg)
        return
    old = await _correctable(ctx, product, str(_drafted(ctx, "price")))
    if old is None:
        # Corrected from another chat meanwhile.
        await _show_history(ctx, product)
        return
    amount = parse_amount(text)
    if amount is None:
        await show(ctx, "CA-185", [back_row(ctx)], record=_heading(ctx, product))
        return
    # The correction is of the same quote: its supplier, currency and date stay.
    new = prices.NewPrice(
        product.id,
        old.party_id,
        amount,
        old.currency,
        product.purchase_unit,
        old.priced_on,
        _SOURCE,
        None,
        corrects_id=old.id,
    )
    await _store(ctx, new)
    suppliers = await _supplier_names(ctx, [old])
    await show(
        ctx,
        "CA-188",
        record=_heading(ctx, product),
        supplier=suppliers[old.party_id],
        amount=money(amount, old.currency),
        month=month(old.priced_on),
    )
    await _show_history(ctx, product)


async def _reask_supplier_search(ctx: CatalogContext, msg: InboundMessage, state: dict[str, Any]) -> None:
    """Ask for part of the supplier's name again for "Volver" (R-K46)."""
    require(ctx.areas, "add_price")
    record = state.get("record")
    product = await _product(ctx, record if isinstance(record, int) else None)
    if state.get("screen") != _SCREEN or product is None:
        await ctx.open("products", msg)
        return
    await _ask_which_supplier(ctx, product)


async def _reask_amount(ctx: CatalogContext, msg: InboundMessage, state: dict[str, Any]) -> None:
    """Ask for the new price again for "Volver" (R-K46)."""
    require(ctx.areas, "add_price")
    record = state.get("record")
    product = await _product(ctx, record if isinstance(record, int) else None)
    draft = state.get("draft")
    supplier_id = draft.get("supplier") if isinstance(draft, Mapping) else None
    supplier = await supplier_of(ctx, supplier_id if isinstance(supplier_id, int) else None)
    if state.get("screen") != _SCREEN or product is None or supplier is None:
        await ctx.open("products", msg)
        return
    await _ask_amount(ctx, product, supplier)


async def _reask_fix_amount(ctx: CatalogContext, msg: InboundMessage, state: dict[str, Any]) -> None:
    """Ask for the corrected price again for "Volver" (R-K46)."""
    require(ctx.areas, "add_price")
    record = state.get("record")
    product = await _product(ctx, record if isinstance(record, int) else None)
    draft = state.get("draft")
    price_id = draft.get("price") if isinstance(draft, Mapping) else None
    if state.get("screen") != _SCREEN or product is None or not isinstance(price_id, int):
        await ctx.open("products", msg)
        return
    old = await _correctable(ctx, product, str(price_id))
    if old is None:
        # Corrected from another chat meanwhile.
        await _show_history(ctx, product)
        return
    await _ask_correct_amount(ctx, product, old)


REASK["price_supplier_search"] = _reask_supplier_search
REASK["price_amount"] = _reask_amount
REASK["price_fix_amount"] = _reask_fix_amount


async def _store(ctx: CatalogContext, price: prices.NewPrice) -> None:
    require(ctx.areas, "add_price")
    await prices.add_price(ctx.conn, price, actor=ctx.person, now=ctx.now)


async def _correctable(ctx: CatalogContext, product: products.Product, price_id: str) -> prices.Price | None:
    """Return the product's price ``price_id`` if no row corrects it yet."""
    history = await prices.prices_for(ctx.conn, product.id)
    return next((p for p in history if str(p.id) == price_id and p.corrected_by is None), None)


async def _product(ctx: CatalogContext, product_id: int | None) -> products.Product | None:
    """Return the product ``product_id`` stands for now, following its merges."""
    return None if product_id is None else await products.live_product(ctx.conn, product_id)


async def _names(ctx: CatalogContext) -> dict[str, str]:
    return await person_names(ctx.conn)


def _name(names: dict[str, str], profile_id: str | None) -> str:
    # Someone no longer active is not listed; their id is all there is.
    if profile_id is None:
        return texts_es.FORMATS["empty"]
    return names.get(profile_id, profile_id)


async def _supplier_names(ctx: CatalogContext, priced: Sequence[prices.Price]) -> dict[int, str]:
    found = {}
    for party_id in {price.party_id for price in priced}:
        party = await parties.get_party(ctx.conn, party_id)
        if party is None:
            raise RuntimeError(f"a price names no party {party_id}")
        found[party_id] = party.short_name
    return found


def _heading(ctx: CatalogContext, product: products.Product) -> str:
    return ctx.texts[texts_es.PIECES["prices_heading"]].format(name=clip(product.name))


def _record(ctx: CatalogContext) -> int | None:
    """Return the id of the product whose prices the person is on."""
    if ctx.focus is None or ctx.focus.state.get("screen") != _SCREEN:
        return None
    record = ctx.focus.state.get("record")
    return record if isinstance(record, int) else None


def _drafted(ctx: CatalogContext, key: str) -> int | None:
    """Return the id the focus draft holds under ``key``."""
    if _record(ctx) is None or ctx.focus is None:
        return None
    value = ctx.focus.state["draft"].get(key)
    return value if isinstance(value, int) else None
