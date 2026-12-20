"""The packing list in the chat: asking each line's net weight, then making the list (R-E22, R-E23).

A line sold in its product's export unit uses the catalog's weight; any other keeps it on the operation.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from invoicebot.channels.base import InboundMessage
from invoicebot.kernel.amounts import plain
from invoicebot.kernel.drive_links import file_url, spreadsheet_url
from invoicebot.kernel.files import MediaUnavailable
from invoicebot.kernel.registry import ModuleContext
from invoicebot.kernel.storage import StorageUnavailable
from invoicebot.modules.catalog import api as catalog_api
from invoicebot.modules.exports import documents, packing, packing_data, packing_file, records
from invoicebot.modules.exports.audit import By
from invoicebot.modules.exports.screens import Seams, back_button, button, screen, step
from invoicebot.modules.exports.screens_bl import resealed
from invoicebot.modules.exports.screens_card import card
from invoicebot.modules.exports.screens_place import workable
from invoicebot.modules.sales import api as sales_api

#: EM-045 shows this many lines, each cut short, so the message stays under P1's 1024 characters.
_SHOWN_LINES, _SHOWN_CHARS = 6, 30
#: The unit's seals the list's Sheet holds.
SEALS = ("seal_customs", "seal_line")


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
        await ctx.reply(
            "EM-043",
            record=operation.number,
            buttons=(back_button(ctx.texts, operation.id),),
            unit=unit,
            product=asked.sold.text,
        )
        return
    ticket_kg = (await documents.get(ctx.conn, operation.id)).ticket_kg
    if ticket_kg is None:  # a newer ticket that could not be read
        await ctx.set_focus("ticket_weight", {"operation": operation.id})
        await ctx.reply(
            "EM-040",
            record=operation.number,
            buttons=(back_button(ctx.texts, operation.id),),
        )
        return
    await ctx.close_focus()
    net = sum((line.sold.quantity * line.net_kg for line in lines if line.net_kg is not None), Decimal(0))
    if net > ticket_kg:
        buttons = (button("reweigh", ctx.texts["EM-124"], operation.id),)
        values = {"net": plain(net), "gross": plain(ticket_kg)}
        await ctx.reply("EM-044", record=operation.number, buttons=buttons, **values)
        return
    await _print(ctx, seams, operation, _weighed(lines, ticket_kg))


def _weighed(lines: list[_Line], ticket_kg: Decimal) -> list[packing_data.Line]:
    """The list's lines, each with its share of the ticket's weight (R-E23)."""
    nets = [(line.sold.quantity, line.net_kg) for line in lines if line.net_kg is not None]
    gross = packing.spread([quantity * net for quantity, net in nets], ticket_kg)
    return [
        packing_data.Line(line.sold.quantity, packing_file.description(line.sold.text), net, share)
        for line, (_, net), share in zip(lines, nets, gross, strict=True)
    ]


async def _print(
    ctx: ModuleContext,
    seams: Seams,
    operation: records.Operation,
    lines: list[packing_data.Line] | None,
) -> None:
    """Make the files and show EM-045, or say why not (EM-083, EM-064)."""
    again = button("repdf", ctx.texts["EM-533"], operation.id)
    try:
        async with seams.slots.hold():
            made = await packing_file.make(ctx, seams, operation, lines)
    except packing_data.PackingListError as error:
        await ctx.reply(
            "EM-083",
            record=operation.number,
            buttons=(again, back_button(ctx.texts, operation.id)),
            cell=error.cell,
            field=error.name,
        )
        return
    except (MediaUnavailable, StorageUnavailable):
        await ctx.reply(
            "EM-064",
            record=operation.number,
            buttons=(again, back_button(ctx.texts, operation.id)),
        )
        return
    buttons = (
        button("packok", ctx.texts["EM-123"], f"{operation.id}_{_stamp(ctx.now)}"),
        again,
        button("reweigh", ctx.texts["EM-124"], operation.id),
        back_button(ctx.texts, operation.id),
    )
    await ctx.reply("EM-045", record=operation.number, buttons=buttons, **_summary(ctx, made))


def _stamp(printed_at: datetime) -> int:
    """What "Correcto" carries, so it confirms only the PDF it came with."""
    return int(printed_at.timestamp() * 1_000_000)


def _summary(ctx: ModuleContext, made: packing_file.Made) -> dict[str, str]:
    """What EM-045 says of the printed list; the typed gross total wins and is warned about (EM-084)."""
    data = made.data
    shown = [
        f"{plain(line.quantity)} {line.description[:_SHOWN_CHARS]}: "
        f"{plain(line.quantity * line.net_kg)} / {plain(line.gross_kg)} kg"
        for line in data.lines[:_SHOWN_LINES]
    ]
    if len(data.lines) > _SHOWN_LINES:
        shown.append(ctx.texts["EM-528"].format(n=len(data.lines) - _SHOWN_LINES))
    links = f"{spreadsheet_url(made.sheet_id)}\n{file_url(made.pdf_id)}"
    if (added := packing_data.gross_difference(data)) is not None:
        warning = ctx.texts["EM-084"].format(total=plain(data.gross_total_kg), sum=plain(added))
        links = f"{links}\n{warning}"
    return {
        "pallets": "-" if data.pallets is None else plain(data.pallets),
        "lines": "\n".join(shown),
        "cases": plain(sum((line.quantity for line in data.lines), Decimal(0))),
        "net": plain(sum((line.quantity * line.net_kg for line in data.lines), Decimal(0))),
        "gross": plain(data.gross_total_kg),
        "links": links,
    }


async def new_lines(ctx: ModuleContext, seams: Seams, operation: records.Operation) -> None:
    """Another version is in use: its lines go in the Sheet of the unsent list (R-E20, EM-085).

    A weight still unknown is asked first, which writes the Sheet once all are known.
    """
    noted = await documents.get(ctx.conn, operation.id)
    if noted.packing_sheet_id is None:
        return
    _, lines = await _read(ctx, operation)
    nets = [line.sold.quantity * line.net_kg for line in lines if line.net_kg is not None]
    ticket_kg = noted.ticket_kg
    if ticket_kg is None or len(nets) < len(lines) or sum(nets, Decimal(0)) > ticket_kg:
        await _advance(ctx, seams, operation)
        return
    try:
        async with seams.slots.hold():
            await packing_file.rewrite(seams, noted.packing_sheet_id, _weighed(lines, ticket_kg), ticket_kg)
    except (packing_data.PackingListError, MediaUnavailable, StorageUnavailable):
        again = button("packing", ctx.texts["EM-130"], operation.id)  # stale: writes the lines again
        await ctx.reply(
            "EM-064",
            record=operation.number,
            buttons=(again, back_button(ctx.texts, operation.id)),
        )
        return
    await documents.save(ctx.conn, By(ctx.person, ctx.now), operation, {"packing_stale": False})
    buttons = (
        button("repdf", ctx.texts["EM-533"], operation.id),
        back_button(ctx.texts, operation.id),
    )
    await ctx.reply("EM-085", record=operation.number, buttons=buttons)


async def change_seals(
    ctx: ModuleContext, seams: Seams, operation: records.Operation, seals: Mapping[str, object]
) -> None:
    """Before other seals are noted: the Sheet takes them, and the list and the BL are redone (R-E29).

    Raises:
        PackingListError: the Sheet's rows cannot be named; nothing changed.
        StorageUnavailable: Drive or Sheets cannot be used now; nothing changed.
    """
    noted = await records.get_unit(ctx.conn, operation.id)
    old = {name: getattr(noted, name, None) or "" for name in SEALS}
    typed = {name: str(seals[name] or "") for name in SEALS if name in seals}
    new = {name: value for name, value in typed.items() if value.upper() != old[name].upper()}
    if not new:
        return
    held = await documents.get(ctx.conn, operation.id)
    changes = dict(documents.BL_UNAPPROVED)
    if held.packing_sheet_id is not None:
        await packing_file.reseal(seams, held.packing_sheet_id, **(old | new))
        changes |= documents.LIST_UNDONE
    if (checked := held.bl_checks) is not None:
        for name, value in new.items():
            checked = resealed(checked, name, old[name], value)
        changes["bl_checks"] = checked
    await documents.save(ctx.conn, By(ctx.person, ctx.now), operation, changes)


async def seals_taken(
    ctx: ModuleContext, seams: Seams, operation: records.Operation, read: Mapping[str, object]
) -> bool:
    """:func:`change_seals` for what is about to be noted; False, with EM-064, when nothing may be.

    Every path that notes a unit's seals asks this first.
    """
    try:
        await change_seals(ctx, seams, operation, read)
    except (packing_data.PackingListError, StorageUnavailable):
        await ctx.reply(
            "EM-064",
            record=operation.number,
            buttons=(back_button(ctx.texts, operation.id),),
        )
        return False
    return True


async def _gone(seams: Seams, sheet_id: str) -> bool:
    """Whether the Sheet is gone; a Drive that cannot answer is left to ``_print`` to report."""
    try:
        return await packing_file.is_gone(seams, sheet_id)
    except StorageUnavailable:
        return False


async def _show_list(ctx: ModuleContext, seams: Seams, operation: records.Operation) -> None:
    """The Sheet as it is now; with none, one in the bin, or its lines out of date, made from the weights."""
    held = await documents.get(ctx.conn, operation.id)
    if held.packing_sheet_id is None or held.packing_stale or await _gone(seams, held.packing_sheet_id):
        await _advance(ctx, seams, operation)
        return
    await _print(ctx, seams, operation, None)


@screen("repdf")
async def _again(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """ "Nuevo PDF"."""
    if (operation := await workable(ctx, arg)) is not None:
        await _show_list(ctx, seams, operation)


@screen("packok")
async def _confirmed(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """ "Correcto": the list is the one to send; a button of an earlier PDF only shows the card."""
    operation_id, _, stamp = arg.partition("_")
    if (operation := await workable(ctx, operation_id)) is None:
        return
    drawn = (await documents.get(ctx.conn, operation.id)).packing_printed_at
    if drawn is not None and stamp == str(_stamp(drawn)):
        by = By(ctx.person, ctx.now)
        await documents.save(ctx.conn, by, operation, {"packing_list_at": ctx.now})
    await card(ctx, seams, operation.id)


@screen("packing")
async def _packing(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """ "Ver packing list"."""
    if (operation := await workable(ctx, arg)) is not None:
        await _show_list(ctx, seams, operation)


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
        # "12,5" has a decimal comma: say what is wanted, not the same question again.
        comma = packing.typed_net_weight(text.replace(",", ".", 1)) is not None
        if comma:
            await ctx.reply(
                "EM-537",
                record=operation.number,
                buttons=(back_button(ctx.texts, operation.id),),
                unit=unit,
                product=line.sold.text,
            )
            return
        await ctx.reply(
            "EM-043",
            record=operation.number,
            buttons=(back_button(ctx.texts, operation.id),),
            unit=unit,
            product=line.sold.text,
        )
        return
    if line.product_id is None:
        by = By(ctx.person, ctx.now)
        await documents.save_weight(ctx.conn, by, operation, line.position, weight)
    else:
        await catalog_api.set_net_weight(
            ctx.conn, ctx.areas, line.product_id, weight, actor=ctx.person, now=ctx.now
        )
    await _advance(ctx, seams, operation, every_after=line.position if state["every"] else None)
