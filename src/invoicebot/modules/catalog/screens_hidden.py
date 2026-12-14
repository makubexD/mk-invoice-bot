"""Hiding a supplier, customer or product, and showing it again (R-C16)."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Final

from invoicebot.channels.base import InboundMessage
from invoicebot.modules.catalog import ids, parties, prices, products, texts_es
from invoicebot.modules.catalog.format import numbered, row_title
from invoicebot.modules.catalog.handler import CatalogContext, focus_state, screen, step
from invoicebot.modules.catalog.suppliers import marked_name
from invoicebot.modules.catalog.view import back, button, clip, show

#: With "Más" and "Volver" a page of hidden records fills the list's 10 rows.
_HIDDEN_ROWS: Final = 8
# shortcut: every hidden record is read to count and page them; an owner hides only a few.
_HIDDEN_MAX: Final = 1000
_STEP: Final = "hide_confirm"


@dataclass(frozen=True)
class _Record:
    """What hiding needs to know of a record."""

    id: int
    name: str
    hidden: bool


@dataclass(frozen=True)
class _Kind:
    """One kind of record that can be hidden."""

    hide_screen: str
    card: str
    list_screen: str
    list_title: str
    find: Callable[[CatalogContext, int], Awaitable[_Record | None]]
    hidden: Callable[[CatalogContext], Awaitable[list[_Record]]]
    set_hidden: Callable[[CatalogContext, int, bool], Awaitable[None]]
    history: Callable[[CatalogContext, int], Awaitable[int]]


async def _find_party(ctx: CatalogContext, kind: str, record_id: int) -> _Record | None:
    party = await parties.get_party(ctx.conn, record_id)
    if party is None or party.kind != kind:
        return None
    return _Record(party.id, party.short_name, party.hidden_at is not None)


async def _hidden_parties(ctx: CatalogContext, kind: str) -> list[_Record]:
    found = await parties.list_parties(ctx.conn, kind, hidden=True, limit=_HIDDEN_MAX)
    return [
        _Record(party.id, marked_name(party.short_name, party.sunat_estado, party.sunat_condicion), True)
        for party in found
    ]


async def _set_party_hidden(ctx: CatalogContext, record_id: int, hidden: bool) -> None:
    await parties.hide_party(ctx.conn, record_id, hidden, actor=ctx.person, now=ctx.now)


async def _party_history(ctx: CatalogContext, record_id: int) -> int:
    return (await parties.history_counts(ctx.conn, record_id))["prices"]


async def _find_product(ctx: CatalogContext, record_id: int) -> _Record | None:
    product = await products.get_product(ctx.conn, record_id)
    if product is None or product.merged_into is not None:
        return None
    return _Record(product.id, product.name, product.hidden_at is not None)


async def _hidden_products(ctx: CatalogContext) -> list[_Record]:
    found = await products.list_products(ctx.conn, hidden=True, limit=_HIDDEN_MAX)
    return [_Record(product.id, product.name, True) for product in found]


async def _set_product_hidden(ctx: CatalogContext, record_id: int, hidden: bool) -> None:
    await products.hide_product(ctx.conn, record_id, hidden, actor=ctx.person, now=ctx.now)


async def _product_history(ctx: CatalogContext, record_id: int) -> int:
    return await prices.count_prices(ctx.conn, record_id)


def _party_kind(kind: str, hide_screen: str, list_screen: str, list_title: str) -> _Kind:
    return _Kind(
        hide_screen,
        kind,
        list_screen,
        list_title,
        lambda ctx, record_id: _find_party(ctx, kind, record_id),
        lambda ctx: _hidden_parties(ctx, kind),
        _set_party_hidden,
        _party_history,
    )


#: By the list screen, which is also what its "Ocultos" row names.
_KINDS: Final = {
    kind.list_screen: kind
    for kind in (
        _party_kind("supplier", "suphide", "suppliers", texts_es.SUPPLIERS),
        _party_kind("customer", "cushide", "customers", texts_es.CUSTOMERS),
        _Kind(
            "prodhide",
            "product",
            "products",
            texts_es.PRODUCTS,
            _find_product,
            _hidden_products,
            _set_product_hidden,
            _product_history,
        ),
    )
}


@screen("suphide", "hide")
async def _supplier_press(ctx: CatalogContext, msg: InboundMessage, arg: str) -> None:
    await _hide_press(ctx, msg, _KINDS["suppliers"], arg)


@screen("cushide", "hide")
async def _customer_press(ctx: CatalogContext, msg: InboundMessage, arg: str) -> None:
    await _hide_press(ctx, msg, _KINDS["customers"], arg)


@screen("prodhide", "hide")
async def _product_press(ctx: CatalogContext, msg: InboundMessage, arg: str) -> None:
    await _hide_press(ctx, msg, _KINDS["products"], arg)


async def _hide_press(ctx: CatalogContext, msg: InboundMessage, kind: _Kind, arg: str) -> None:
    """Ask to hide a record (``<id>``), hide it (``yes_<id>``) or show it (``show_<id>``)."""
    action, _, number = arg.rpartition("_")
    record = await kind.find(ctx, int(number)) if number.isdecimal() else None
    if record is None:
        await ctx.open(kind.list_screen, msg)
    elif action == "show":
        await _change(ctx, msg, kind, record, hidden=False)
    elif action == "yes" and _confirming(ctx, kind, record.id):
        await _change(ctx, msg, kind, record, hidden=True)
    else:
        await _ask(ctx, kind, record)


def _confirming(ctx: CatalogContext, kind: _Kind, record_id: int) -> bool:
    """Return whether the question on screen is about this record, so an old "Ocultar" asks again."""
    focus = ctx.focus
    if focus is None or focus.step != _STEP:
        return False
    asked: tuple[str, int] = (focus.state["screen"], focus.state["record"])
    return asked == (kind.list_screen, record_id)


async def _ask(ctx: CatalogContext, kind: _Kind, record: _Record) -> None:
    """Say what hiding keeps, and ask for it (CA-012)."""
    await ctx.set_focus(_STEP, focus_state(kind.list_screen, record=record.id))
    count = await kind.history(ctx, record.id)
    piece = {0: "no_history", 1: "history_one_price"}.get(count, "history_prices")
    history = ctx.texts[texts_es.PIECES[piece]].format(count=count)
    rows = [
        button(ids.button_id(kind.hide_screen, "yes", record.id), ctx.texts[texts_es.HIDE]),
        button(ids.button_id(kind.card, record=record.id), ctx.texts[texts_es.CANCEL]),
    ]
    await show(ctx, "CA-012", rows, record=record.name, history=history)


@step(_STEP, "hide")
async def _typed_on_confirm(ctx: CatalogContext, msg: InboundMessage, _text: str) -> None:
    if ctx.focus is None:
        return
    kind = _KINDS[ctx.focus.state["screen"]]
    record = await kind.find(ctx, ctx.focus.state["record"])
    if record is None:
        await ctx.open(kind.list_screen, msg)
        return
    await _ask(ctx, kind, record)


async def _change(
    ctx: CatalogContext, msg: InboundMessage, kind: _Kind, record: _Record, *, hidden: bool
) -> None:
    """Hide or show the record, say so and show its list; a repeated press changes nothing."""
    if record.hidden != hidden:
        await kind.set_hidden(ctx, record.id, hidden)
    await show(ctx, "CA-195" if hidden else "CA-196", record=record.name, list=ctx.texts[kind.list_title])
    await ctx.open(kind.list_screen, msg)


@screen("hidden", "hide")
async def _hidden_list(ctx: CatalogContext, msg: InboundMessage, arg: str) -> None:
    """Show one page of a list's hidden records."""
    name, _, number = arg.partition("_")
    kind = _KINDS.get(name)
    if kind is None:
        await ctx.open(ids.HOME, msg)
        return
    records = await kind.hidden(ctx)
    page = int(number) if number.isdecimal() else 0
    if page * _HIDDEN_ROWS >= len(records):
        page = 0
    shown = records[page * _HIDDEN_ROWS : (page + 1) * _HIDDEN_ROWS]
    rows = [button(ids.button_id(kind.card, record=record.id), record.name) for record in shown]
    if len(records) > (page + 1) * _HIDDEN_ROWS:
        rows.append(button(ids.button_id("hidden", name, page + 1), ctx.texts[texts_es.MORE]))
    rows.append(back(ctx, ids.button_id(name)))
    # A name a row had to cut is written out in the message.
    cut = [clip(record.name) for record in shown if row_title(record.name) != record.name]
    lines = f"\n{numbered(cut)}" if cut else ""
    # No step takes text here, so typing opens the home.
    await ctx.set_focus("hidden", focus_state("hidden"))
    await show(
        ctx,
        "CA-198",
        rows,
        record=ctx.texts[texts_es.PIECES["hidden_title"]].format(title=ctx.texts[kind.list_title]),
        count=len(records),
        lines=lines,
    )
