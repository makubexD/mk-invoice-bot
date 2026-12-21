"""The partner desk: the menu, the company's operations and the read-only catalog (R-PD2, R-PD3, R-PD12)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Final

from invoicebot.channels.base import Button, InboundMessage
from invoicebot.kernel import numbers
from invoicebot.kernel import screens as kernel_screens
from invoicebot.kernel.access import Roles
from invoicebot.kernel.amounts import money
from invoicebot.kernel.registry import ModuleContext
from invoicebot.kernel.screens import page_turns
from invoicebot.modules.catalog import api as catalog_api
from invoicebot.modules.partner import ids, store, texts_es
from invoicebot.sunat.port import SunatPort


@dataclass(frozen=True)
class Seams:
    """What the partner screens need beyond the kernel's context (R-PD13)."""

    sunat: SunatPort
    #: Builds the series for quotation numbers with the owner's time zone: sales' prefix and the
    #: kernel's yearly counter (R-Q22).
    series: Callable[[str], numbers.Series]
    #: Who the owner is, for the notices the partner screens send to them (R-PD8).
    roles: Roles


#: Operations and products at a time; "Más" takes the next page (R-K45).
_PAGE = 5
#: A number in a button is an id or an offset; more digits than this overflows the database's bigint.
_DIGITS_MAX = 18
#: What a product without any price shows after its name.
_NO_PRICE: Final = "—"
#: What the partner module refuses as the owner's work (PD-070).
_VIEW_ACTION: Final = "ver eso"
#: The catalog's read-only view of the collaborator area (R-PD3).
_AREAS: Final[frozenset[str]] = frozenset({ids.AREA})

#: shortcut: the catalog api has no product page this slice, so visible product ids are read
#: directly and each product and cost is loaded through the catalog api (R-PD3).
_PRODUCT_IDS_SQL = """
    SELECT id
    FROM catalog_products
    WHERE hidden_at IS NULL AND merged_into IS NULL
    ORDER BY catalog_fold(name), id
    LIMIT %s OFFSET %s
"""

#: The ``pd_`` screens.
TABLE: kernel_screens.ScreenTable[Seams] = kernel_screens.ScreenTable(ids.PREFIX)
screen, button = TABLE.screen, TABLE.button


async def _company(ctx: ModuleContext) -> int | None:
    """The person's active company; when there is none, answer K-006 and return None (R-PD12)."""
    company = await store.company_of(ctx.conn, ctx.person)
    if company is None:
        await ctx.reply("K-006")
    return company


async def company_name(ctx: ModuleContext, company_id: int) -> str:
    """The active company's name."""
    cur = await ctx.conn.execute("SELECT name FROM partner_companies WHERE id = %s", (company_id,))
    row = await cur.fetchone()
    if row is None:
        raise LookupError(f"no partner company {company_id}")
    return str(row[0])


async def person_name(ctx: ModuleContext) -> str:
    """The person's display name, or the plain word ``colaborador`` when the row has none."""
    cur = await ctx.conn.execute("SELECT display_name FROM k_people WHERE profile_id = %s", (ctx.person,))
    row = await cur.fetchone()
    if row is None or not str(row[0]).strip():
        return "colaborador"
    return str(row[0])


async def _customer_name(ctx: ModuleContext, customer_id: int) -> str:
    """The customer's name through the catalog api, or "Cliente <id>" when the area cannot read it."""
    try:
        party = await catalog_api.get_customer(ctx.conn, _AREAS, customer_id)
    except catalog_api.CatalogDenied:
        # shortcut: ``colaborador`` lacks ``view_customers`` in this slice, so the operation shows
        # the customer label and id instead of the name (R-PD3).
        return f"Cliente {customer_id}"
    return party.short_name if party is not None else f"Cliente {customer_id}"


async def _product_ids(ctx: ModuleContext, offset: int, limit: int) -> list[int]:
    """One page of the visible product ids, ordered by name without accents or case."""
    cur = await ctx.conn.execute(_PRODUCT_IDS_SQL, (limit, offset))
    return [int(row[0]) for row in await cur.fetchall()]


async def _cost(ctx: ModuleContext, product_id: int) -> str:
    """The cheapest of the product's newest cost prices, or "—" when it has none."""
    found = await catalog_api.cost_prices(ctx.conn, _AREAS, product_id)
    if not found.prices:
        return _NO_PRICE
    cheapest = min(found.prices, key=lambda price: price.amount)
    return money(cheapest.amount, cheapest.currency)


def _back(ctx: ModuleContext) -> Button:
    return button("menu", ctx.texts[texts_es.BACK], 0)


def _turns(ctx: ModuleContext, name: str, offset: int, has_more: bool) -> tuple[Button, ...]:
    """The page's "Más" and "Volver" buttons; "Volver" leads to the menu on every page."""
    back = _back(ctx)
    more = button(name, ctx.texts[texts_es.MORE], offset + _PAGE)
    turns = page_turns(offset, has_more, more, back)
    return turns if offset else (*turns, back)


@screen(kernel_screens.HOME)
@screen("menu")
async def _menu(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, _arg: str) -> None:
    """The partner's desk: greeting and the two screens of this slice (PD-010)."""
    company = await _company(ctx)
    if company is None:
        return
    await ctx.close_focus()
    name = await person_name(ctx)
    company_title = await company_name(ctx, company)
    buttons = (
        button("new", ctx.texts[texts_es.NEW_QUOTE_BUTTON], 0),
        button("mine", ctx.texts[texts_es.MINE_BUTTON], 0),
        button("operations", ctx.texts[texts_es.OPERATIONS_BUTTON], 0),
        button("catalog", ctx.texts[texts_es.CATALOG_BUTTON], 0),
    )
    await ctx.reply(texts_es.HELLO, buttons=buttons, name=name, company=company_title)


async def _operations_page(ctx: ModuleContext, company: int, offset: int) -> None:
    """One page of the company's operations, newest first (PD-011 or PD-013)."""
    found = await store.operations_of(ctx.conn, company, _PAGE + 1, offset)
    if not found and offset:
        offset, found = 0, await store.operations_of(ctx.conn, company, _PAGE + 1, 0)
    page = found[:_PAGE]
    back = _back(ctx)
    if not page:
        await ctx.reply(texts_es.NO_OPERATIONS, buttons=(back,))
        return
    lines = []
    for one in page:
        customer = await _customer_name(ctx, one.customer_id)
        lines.append(f"{one.number} · {customer}")
    buttons = _turns(ctx, "operations", offset, len(found) > _PAGE)
    company_title = await company_name(ctx, company)
    await ctx.reply(texts_es.OPERATIONS, buttons=buttons, company=company_title, lines="\n".join(lines))


@screen("operations")
async def _operations(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """The company's operations, five to a page (PD-011, R-PD2)."""
    company = await _company(ctx)
    if company is None:
        return
    await ctx.close_focus()
    await _operations_page(ctx, company, _offset(arg))


@screen("operation")
@screen("op")
async def _operation(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """A press naming an operation: only the company's own; else PD-070 (R-PD2)."""
    company = await _company(ctx)
    if company is None:
        return
    operation_id = _number(arg)
    if operation_id is None or not await store.operation_in_company(ctx.conn, operation_id, company):
        await ctx.reply(texts_es.OWNER_ONLY, action=_VIEW_ACTION)
        return
    await ctx.close_focus()
    await _operations_page(ctx, company, 0)


async def _catalog_page(ctx: ModuleContext, offset: int) -> None:
    """One page of the read-only product list with costs (PD-012 or PD-014)."""
    product_ids = await _product_ids(ctx, offset, _PAGE + 1)
    if not product_ids and offset:
        offset, product_ids = 0, await _product_ids(ctx, 0, _PAGE + 1)
    page = product_ids[:_PAGE]
    back = _back(ctx)
    if not page:
        await ctx.reply(texts_es.NO_PRODUCTS, buttons=(back,))
        return
    lines = []
    for product_id in page:
        product = await catalog_api.get_product(ctx.conn, _AREAS, product_id)
        if product is None:
            continue
        cost = await _cost(ctx, product.id)
        lines.append(f"{product.name} · {cost}")
    if not lines:
        await ctx.reply(texts_es.NO_PRODUCTS, buttons=(back,))
        return
    buttons = _turns(ctx, "catalog", offset, len(product_ids) > _PAGE)
    await ctx.reply(texts_es.CATALOG, buttons=buttons, lines="\n".join(lines))


@screen("catalog")
async def _catalog(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """The read-only catalog with cost prices, five to a page (PD-012, R-PD3)."""
    company = await _company(ctx)
    if company is None:
        return
    await ctx.close_focus()
    await _catalog_page(ctx, _offset(arg))


def _offset(arg: str) -> int:
    """The page offset in a button; anything else is the first page."""
    return int(arg) if arg.isascii() and arg.isdecimal() and len(arg) <= _DIGITS_MAX else 0


def _number(arg: str) -> int | None:
    """The id in a button; None when it is not one."""
    if not (arg.isascii() and arg.isdecimal() and len(arg) <= _DIGITS_MAX):
        return None
    return int(arg)


from invoicebot.modules.partner import screens_build, screens_markup  # noqa: E402, F401  registers screens
