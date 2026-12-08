"""The net weights of the packing list's lines: who holds each, and asking what is missing (R-E22).

A line sold in its product's export unit uses the catalog's weight; any other keeps it on the operation.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from invoicebot.channels.base import InboundMessage
from invoicebot.kernel.amounts import plain
from invoicebot.kernel.registry import ModuleContext
from invoicebot.modules.catalog import api as catalog_api
from invoicebot.modules.exports import documents, packing, records
from invoicebot.modules.exports.audit import By
from invoicebot.modules.exports.screens import Seams, button, screen, step
from invoicebot.modules.exports.screens_card import card
from invoicebot.modules.exports.screens_place import workable
from invoicebot.modules.sales import api as sales_api


@dataclass(frozen=True, slots=True)
class _Line:
    position: int
    sold: sales_api.SaleLine
    #: The product whose catalog weight this line uses; None when the operation keeps it.
    product_id: int | None
    net_kg: Decimal | None


async def _read(ctx: ModuleContext, operation: records.Operation) -> tuple[int, list[_Line]]:
    """The agreed version and its lines with the net weight known for each."""
    sale = await sales_api.sale(ctx.conn, operation.quote_id)
    if sale is None or sale.agreed_version is None:
        raise RuntimeError(f"{operation.number}: an open operation has no agreed version")
    kept = await documents.weights(ctx.conn, operation.id)
    sold_lines = await sales_api.sale_lines(ctx.conn, sale.id, sale.agreed_version)
    lines = []
    for position, sold in enumerate(sold_lines, start=1):
        product = None
        if sold.product_id is not None:
            product = await catalog_api.get_product(ctx.conn, ctx.areas, sold.product_id)
        if product is not None and sold.unit is not None and sold.unit == product.export_unit:
            lines.append(_Line(position, sold, product.id, product.net_weight_kg))
        else:
            lines.append(_Line(position, sold, None, kept.get(position)))
    return sale.agreed_version, lines


async def _advance(
    ctx: ModuleContext, seams: Seams, operation: records.Operation, *, every_after: int | None = None
) -> None:
    """Ask the next weight; with none left, check them against the ticket.

    ``every_after`` is the position "Corregir" asked last (0 at its start): it asks every later line.
    """
    version, lines = await _read(ctx, operation)
    again = [line for line in lines if every_after is not None and line.position > every_after]
    missing = [line for line in lines if line.net_kg is None]
    if asked := next(iter(again or missing), None):
        state = {"operation": operation.id, "version": version, "position": asked.position}
        await ctx.set_focus("net_weight", state | {"every": every_after is not None})
        unit = asked.sold.unit or ctx.texts["EM-529"]
        await ctx.reply("EM-043", record=operation.number, unit=unit, product=asked.sold.text)
        return
    ticket_kg = (await documents.get(ctx.conn, operation.id)).ticket_kg
    if ticket_kg is None:  # a newer ticket that could not be read
        await ctx.set_focus("ticket_weight", {"operation": operation.id})
        await ctx.reply("EM-040", record=operation.number)
        return
    await ctx.close_focus()
    net = sum((line.sold.quantity * line.net_kg for line in lines if line.net_kg is not None), Decimal(0))
    if net > ticket_kg:
        buttons = (button("reweigh", ctx.texts["EM-124"], operation.id),)
        values = {"net": plain(net), "gross": plain(ticket_kg)}
        await ctx.reply("EM-044", record=operation.number, buttons=buttons, **values)
        return
    # shortcut: the list itself (R-E23) is a later step of this phase; until then the card answers.
    await card(ctx, seams, operation.id)


@screen("packing")
async def _packing(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """ "Ver packing list"."""
    if (operation := await workable(ctx, arg)) is not None:
        await _advance(ctx, seams, operation)


@screen("reweigh")
async def _reweigh(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """ "Corregir": every line's net weight again."""
    if (operation := await workable(ctx, arg)) is not None:
        await _advance(ctx, seams, operation, every_after=0)


@step("net_weight")
async def _typed(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, text: str) -> None:
    state = ctx.focus.state if ctx.focus is not None else {}
    if (operation := await workable(ctx, str(state.get("operation", "")))) is None:
        await ctx.close_focus()
        return
    version, lines = await _read(ctx, operation)
    line = next((each for each in lines if each.position == state["position"]), None)
    if version != state["version"] or line is None:  # another proforma was agreed meanwhile
        await _advance(ctx, seams, operation)
        return
    if (weight := packing.typed_net_weight(text)) is None:
        unit = line.sold.unit or ctx.texts["EM-529"]
        await ctx.reply("EM-043", record=operation.number, unit=unit, product=line.sold.text)
        return
    if line.product_id is None:
        by = By(ctx.person, ctx.now)
        await documents.save_weight(ctx.conn, by, operation, line.position, weight)
    else:
        await catalog_api.set_net_weight(
            ctx.conn, ctx.areas, line.product_id, weight, actor=ctx.person, now=ctx.now
        )
    await _advance(ctx, seams, operation, every_after=line.position if state["every"] else None)
