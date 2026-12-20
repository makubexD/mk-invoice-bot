"""The end of an operation: a seal changed at the port, the sailing and the DAM (R-E29, R-E30)."""

from __future__ import annotations

from datetime import date
from zoneinfo import ZoneInfo

from invoicebot.channels.base import InboundMessage
from invoicebot.kernel.registry import ModuleContext
from invoicebot.modules.exports import documents, records, unit
from invoicebot.modules.exports.audit import By
from invoicebot.modules.exports.screens import (
    FILED,
    Seams,
    Upload,
    back_button,
    button,
    screen,
    step,
)
from invoicebot.modules.exports.screens_card import card, collected
from invoicebot.modules.exports.screens_issue import waits
from invoicebot.modules.exports.screens_load import load_day
from invoicebot.modules.exports.screens_packing import SEALS, seals_taken
from invoicebot.modules.exports.screens_place import workable
from invoicebot.modules.exports.screens_unit import GUIDE
from invoicebot.modules.sales import api as sales_api

#: The seals a port inspection replaces.
_VESSEL_MAX = 60
#: Date, vessel and arrival date.
_SAILING_LINES = 3


async def _sailed(ctx: ModuleContext, operation: records.Operation) -> bool:
    """Whether the sailing is noted (R-E30); a seal changes at the port, so not after it (R-E29)."""
    return (await documents.get(ctx.conn, operation.id)).sailed_on is not None


@screen("seal")
async def _seal(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """ "Cambió precinto": which one."""
    if (operation := await workable(ctx, arg)) is None:
        return
    if await _sailed(ctx, operation):
        await card(ctx, seams, operation.id)
        return
    noted = await records.get_unit(ctx.conn, operation.id)
    rows = tuple(
        button("sealof", unit.label(name), f"{operation.id}_{name}")
        for name in SEALS
        if getattr(noted, name, None)
    )
    if not rows:
        await card(ctx, seams, operation.id)
        return
    back = button("open", ctx.texts["EM-117"], operation.id)
    await ctx.reply("EM-062", record=operation.number, buttons=(*rows, back))


@screen("sealof")
async def _seal_of(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    operation_arg, _, column = arg.partition("_")
    if column not in SEALS or (operation := await workable(ctx, operation_arg)) is None:
        return
    if await _sailed(ctx, operation):
        await card(ctx, seams, operation.id)
        return
    if await waits(ctx, operation, GUIDE):
        return
    await ctx.set_focus("new_seal", {"operation": operation.id, "column": column})
    await ctx.reply(
        "EM-062",
        record=operation.number,
        buttons=(back_button(ctx.texts, operation.id),),
    )


@step("new_seal")
async def _new_seal(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, text: str) -> None:
    """The Sheet first: when it cannot be written, nothing changes and the step stays."""
    state = ctx.focus.state if ctx.focus is not None else {}
    column = str(state.get("column"))
    operation = await workable(ctx, str(state.get("operation", "")))
    if operation is None or column not in SEALS:
        await ctx.close_focus()
        return
    if await waits(ctx, operation, GUIDE):
        await ctx.close_focus()
        return
    if await _sailed(ctx, operation):
        await ctx.close_focus()
        await card(ctx, seams, operation.id)
        return
    noted = await records.get_unit(ctx.conn, operation.id)
    new = str(unit.read(column, text.strip()) or "")
    if noted is None or not new:
        await ctx.reply(
            "EM-062",
            record=operation.number,
            buttons=(back_button(ctx.texts, operation.id),),
        )
        return
    if not await seals_taken(ctx, seams, operation, {column: new}):
        return
    await records.save_unit(ctx.conn, By(ctx.person, ctx.now), operation, {column: new})
    await ctx.close_focus()
    if (await documents.get(ctx.conn, operation.id)).packing_sheet_id is None:
        await card(ctx, seams, operation.id)
        return
    again = (
        button("repdf", ctx.texts["EM-533"], operation.id),
        back_button(ctx.texts, operation.id),
    )
    await ctx.reply("EM-063", record=operation.number, buttons=again)


@screen("sail")
async def _sail(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """ "Zarpó"."""
    if (operation := await workable(ctx, arg)) is None:
        return
    if await _sailed(ctx, operation):
        await card(ctx, seams, operation.id)
        return
    await ctx.set_focus("sailing", {"operation": operation.id})
    await ctx.reply(
        "EM-060",
        record=operation.number,
        buttons=(back_button(ctx.texts, operation.id),),
    )


def _sailing(text: str, today: date) -> dict[str, object] | str:
    """The date, vessel and arrival date, one per line, or the id of the text that refuses them."""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if len(lines) != _SAILING_LINES or len(lines[1]) > _VESSEL_MAX:
        return "EM-060"
    sailed, arrives = load_day(lines[0], today), load_day(lines[2], today)
    if sailed is None or arrives is None or arrives < sailed:
        return "EM-060"
    if sailed > today:
        return "EM-619"
    return {"sailed_on": sailed, "vessel": lines[1], "arrives_on": arrives}


@step("sailing")
async def _sailing_taken(ctx: ModuleContext, seams: Seams, msg: InboundMessage, text: str) -> None:
    state = ctx.focus.state if ctx.focus is not None else {}
    if (operation := await workable(ctx, str(state.get("operation", "")))) is None:
        await ctx.close_focus()
        return
    if await _sailed(ctx, operation):
        await ctx.close_focus()
        await card(ctx, seams, operation.id)
        return
    today = ctx.now.astimezone(ZoneInfo(ctx.timezone)).date()
    changes = _sailing("\n".join(msg.text_lines) or text, today)
    if isinstance(changes, str):
        back = (back_button(ctx.texts, operation.id),)
        if changes == "EM-619":  # it says what is wrong; EM-060 says what to type again
            await ctx.reply(changes, record=operation.number)
            await ctx.reply("EM-060", record=operation.number, buttons=back)
        else:
            await ctx.reply(changes, record=operation.number, buttons=back)
        return
    await documents.save(ctx.conn, By(ctx.person, ctx.now), operation, changes)
    await records.drop_reminder(ctx.conn, operation.id, "bl")
    await ctx.close_focus()
    await card(ctx, seams, operation.id)


async def _dam(ctx: ModuleContext, seams: Seams, operation: records.Operation, upload: Upload) -> None:
    """After "Zarpó" the regularised DAM asks whether to close (EM-069); it is not compared (E-D410).

    Before that the file is only kept: the numbered DAM exists from loading day.
    """
    if not await _sailed(ctx, operation):
        await card(ctx, seams, operation.id)
        return
    await ctx.close_focus()
    buttons = (
        button("close", ctx.texts["EM-536"], f"{operation.id}_{upload.file.id}"),
        button("open", ctx.texts["EM-117"], operation.id),
    )
    await ctx.reply("EM-069", record=operation.number, buttons=buttons)


FILED["dam"] = _dam


@screen("close")
async def _close(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """ "Cerrar operación", for the newest DAM; a closed operation cannot be reopened (R-E30)."""
    operation_arg, _, file_arg = arg.partition("_")
    if (operation := await workable(ctx, operation_arg)) is None:
        return
    filed = await records.files_of(ctx.conn, operation.id)
    newest = next((f.id for f in reversed(filed) if f.kind == "dam"), None)
    sailed = (await documents.get(ctx.conn, operation.id)).sailed_on is not None
    if not sailed or str(newest) != file_arg:
        await card(ctx, seams, operation.id)
        return
    sale = await sales_api.sale(ctx.conn, operation.quote_id)
    if sale is None:
        raise RuntimeError("an operation without its quotation")
    by = By(ctx.person, ctx.now)
    await documents.save(ctx.conn, by, operation, {"closed_at": ctx.now})
    await records.close_operation(ctx.conn, by, operation)
    for kind in ("guide", "documents", "bl"):
        await records.drop_reminder(ctx.conn, operation.id, kind)
    back = (button("open", ctx.texts["EM-117"], operation.id),)
    paid = await collected(ctx, seams, sale)
    await ctx.reply("EM-061", record=operation.number, buttons=back, paid=paid)
