"""The list under ``/embarques``: open operations, what waits to be confirmed, and the closed (R-E7)."""

from __future__ import annotations

from collections.abc import Sequence

from invoicebot.channels.base import Button, InboundMessage
from invoicebot.kernel.registry import ModuleContext
from invoicebot.kernel.screens import HOME, page_turns
from invoicebot.modules.catalog import api as catalog_api
from invoicebot.modules.exports import documents, gate, records, rights, steps
from invoicebot.modules.exports.screens import Seams, button, screen
from invoicebot.modules.sales import api as sales_api

#: Records of one page; "Ver más", "Cerradas" and "Volver" take the list's other rows at most (P1, R-K45).
_PAGE = 8

#: How a row says what its operation waits for.
_WAITING = {
    "load": "EM-502",
    "unit": "EM-503",
    "guide": "EM-504",
    "ticket": "EM-505",
    "packing": "EM-506",
    "bl": "EM-508",
    "sailing": "EM-509",
}

type Record = records.Operation | sales_api.Sale


async def home(ctx: ModuleContext, offset: int = 0) -> None:
    """EM-001 with the open operations, then the accepted quotations that have none.

    Whoever may not work on operations is shown no record.
    """
    if not rights.allowed(ctx.areas, "work"):
        await ctx.reply("EM-001")
        return
    waiting = [s for s in await sales_api.accepted_sales(ctx.conn) if s.agreed_version is None]
    found: list[Record] = [*await records.open_operations(ctx.conn), *waiting]
    rows = await _rows(ctx, found, offset, "list")
    if offset == 0 and await records.closed_operations(ctx.conn):
        rows += (button("closed", ctx.texts["EM-107"], 0),)
    await ctx.reply("EM-001", buttons=rows)


@screen(HOME)
async def _home(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, _arg: str) -> None:
    await home(ctx)


async def _rows(ctx: ModuleContext, found: Sequence[Record], offset: int, more: str) -> tuple[Button, ...]:
    """One page of ``found``, and the turns: "Ver más" while ``more`` has another, "Volver" to 0 (R-K45)."""
    rows = [await _row(ctx, record) for record in found[offset : offset + _PAGE]]
    turns = page_turns(
        offset,
        len(found) > offset + _PAGE,
        button(more, ctx.texts["EM-171"], offset + _PAGE),
        button(more, ctx.texts["EM-117"], 0),
    )
    return (*rows, *turns)


async def _row(ctx: ModuleContext, record: Record) -> Button:
    """``<number> · <customer>``, described by what it waits for."""
    customer = await catalog_api.get_customer(ctx.conn, ctx.areas, record.customer_id)
    title = f"{record.number} · {'' if customer is None else customer.short_name}"
    if isinstance(record, sales_api.Sale):
        row = button("sale", title, record.id)
        return row.model_copy(update={"description": ctx.texts["EM-501"]})
    row = button("open", title, record.id)
    return row.model_copy(update={"description": ctx.texts[await _waiting(ctx, record)]})


async def _waiting(ctx: ModuleContext, operation: records.Operation) -> str:
    if operation.state == "closed":
        return "EM-510"
    sale = await sales_api.sale(ctx.conn, operation.quote_id)
    if sale is not None and sale.state == "cancelled":
        return "EM-511"
    unit = await records.get_unit(ctx.conn, operation.id)
    noted = await documents.get(ctx.conn, operation.id)
    waits = steps.next_step(operation, unit, noted)
    if waits == "packing" and noted.packing_list_at is not None:
        return "EM-507"  # the list is done; the step still waits for the invoice
    if waits == "bl" and noted.unsent:
        return "EM-524"
    return _WAITING[waits]


@screen("list")
async def _more(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, arg: str) -> None:
    await home(ctx, int(arg) if arg.isdecimal() else 0)


@screen("closed")
async def _closed(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, arg: str) -> None:
    if not rights.allowed(ctx.areas, "work"):
        await home(ctx)
        return
    found = await records.closed_operations(ctx.conn)
    rows = await _rows(ctx, found, int(arg) if arg.isdecimal() else 0, "closed")
    await ctx.reply("EM-107", buttons=rows)


@screen("sale")
async def _sale(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """An accepted quotation with no operation: the admin is asked about its container again."""
    sale = await sales_api.sale(ctx.conn, int(arg)) if arg.isdecimal() else None
    if sale is None or sale.state != "accepted" or sale.agreed_version is not None:
        await home(ctx)
        return
    if not rights.allowed(ctx.areas, "confirm"):
        await ctx.reply("EM-005", record=sale.number)
        return
    buttons = gate.admin_buttons(ctx.texts, sale.id, linkable=bool(await gate.candidates(ctx.conn)))
    values = await gate.proforma(ctx.conn, sale)
    await ctx.reply("EM-002", record=sale.number, buttons=buttons, **values)
