""" "Datos de unidad": the pasted block, what was read from it and its confirmation (R-E13, R-E14)."""

from __future__ import annotations

from collections.abc import Mapping

from invoicebot.channels.base import InboundMessage
from invoicebot.kernel.registry import ModuleContext
from invoicebot.modules.exports import records, unit
from invoicebot.modules.exports.audit import By
from invoicebot.modules.exports.screens import Seams, back_button, button, mark, screen, step
from invoicebot.modules.exports.screens_card import card
from invoicebot.modules.exports.screens_issue import waits
from invoicebot.modules.exports.screens_packing import seals_taken
from invoicebot.modules.exports.screens_place import workable

#: The kind whose attempt blocks a change of the unit's data (R-E46).
GUIDE = ("guide",)
#: Each remembered extra: what it is remembered for and the unit column that is its key (R-E14).
_KEPT: Mapping[str, tuple[records.Remembered, str]] = {
    "mtc": ("carrier", "carrier_ruc"),
    "tuc_tractor": ("vehicle", "plate_tractor"),
    "tuc_trailer": ("vehicle", "plate_trailer"),
}


async def ask(ctx: ModuleContext, operation: records.Operation) -> None:
    """Ask for the pasted block (EM-020)."""
    await ctx.set_focus("unit", {"operation": operation.id})
    await ctx.reply(
        "EM-020",
        record=operation.number,
        buttons=(back_button(ctx.texts, operation.id),),
    )


async def _driver_dni(
    ctx: ModuleContext, operation: records.Operation, read: Mapping[str, unit.Value]
) -> dict[str, unit.Value]:
    """The DNI to write when the block names a licence and no DNI.

    The remembered one; none for another driver than the one noted, whose DNI must not stay.
    """
    licence = read.get("driver_licence")
    if not isinstance(licence, str) or "driver_dni" in read:
        return {}
    if (dni := await records.remembered(ctx.conn, "driver", licence)) is not None:
        return {"driver_dni": dni}
    noted = await records.get_unit(ctx.conn, operation.id)
    other = noted is not None and noted.driver_licence not in (None, licence)
    return {"driver_dni": None} if other else {}


async def _keep(
    ctx: ModuleContext, operation: records.Operation, noted: records.Unit, read: Mapping[str, unit.Value]
) -> None:
    """Remember what the block typed, under the RUC, plate or licence the unit now has."""
    by = By(ctx.person, ctx.now)
    if noted.driver_licence is not None and isinstance(dni := read.get("driver_dni"), str):
        await records.remember(ctx.conn, by, operation, "driver", noted.driver_licence, dni)
    for extra, (kind, column) in _KEPT.items():
        key = getattr(noted, column)
        if key is not None and isinstance(value := read.get(extra), str):
            await records.remember(ctx.conn, by, operation, kind, key, value)


async def facts(ctx: ModuleContext, noted: records.Unit | None) -> dict[str, object]:
    """Every fact of :func:`unit.names`: the unit's own and what is remembered for its keys."""
    known: dict[str, object] = {}
    for name in unit.names():
        if name in _KEPT:
            kind, column = _KEPT[name]
            key = getattr(noted, column, None)
            known[name] = None if key is None else await records.remembered(ctx.conn, kind, key)
        else:
            known[name] = getattr(noted, name, None)
    return known


async def note(
    ctx: ModuleContext, operation: records.Operation, read: Mapping[str, unit.Value]
) -> records.Unit | None:
    """Save the facts in ``read`` over what was noted and remember what is typed once (R-E14).

    Returns the unit as it now is, or None while no column of it is known.
    """
    changes = {name: value for name, value in read.items() if name not in unit.EXTRAS}
    changes |= await _driver_dni(ctx, operation, read)
    if changes:
        await records.save_unit(ctx.conn, By(ctx.person, ctx.now), operation, changes)
    if (noted := await records.get_unit(ctx.conn, operation.id)) is not None:
        await _keep(ctx, operation, noted, read)
    return noted


async def _shown(ctx: ModuleContext, noted: records.Unit) -> str:
    """One line per fact, "—" for what is missing."""
    return "\n".join(unit.line(name, value) for name, value in (await facts(ctx, noted)).items())


async def _ask_right(ctx: ModuleContext, operation: records.Operation, noted: records.Unit) -> None:
    """EM-019: the unit as noted, with a "Correcto" for exactly that."""
    shown = await _shown(ctx, noted)
    buttons = (
        button("unitok", ctx.texts["EM-123"], f"{operation.id}_{mark(shown)}"),
        button("unit", ctx.texts["EM-124"], operation.id),
        back_button(ctx.texts, operation.id),
    )
    await ctx.reply("EM-019", record=operation.number, buttons=buttons, unit=shown)


@screen("unit")
async def _unit(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """The card's "Datos de unidad" and EM-019's "Corregir"; not while a guide attempt waits (R-E46)."""
    if (operation := await workable(ctx, arg)) is not None and not await waits(ctx, operation, GUIDE):
        await ask(ctx, operation)


def typed_facts(text: str) -> dict[str, unit.Value]:
    """The facts a pasted block states that pass their checks.

    A value that fails its check (a typo, a tare that may mean two weights) is dropped, so it does not
    wipe what is noted.
    """
    return {name: value for name, value in unit.parse(text).items() if value is not None}


@step("unit")
async def _block(ctx: ModuleContext, seams: Seams, msg: InboundMessage, text: str) -> None:
    """Save what the block holds, over what was noted, and show it (EM-019)."""
    state = ctx.focus.state if ctx.focus is not None else {}
    if (operation := await workable(ctx, str(state.get("operation", "")))) is None:
        await ctx.close_focus()
        return
    if await waits(ctx, operation, GUIDE):
        return
    # ``text`` has the lines joined by spaces (E-D273).
    read = typed_facts("\n".join(msg.text_lines) or text)
    if not read:
        await ctx.reply(
            "EM-066",
            record=operation.number,
            buttons=(back_button(ctx.texts, operation.id),),
            hint=ctx.texts["EM-020"],
        )
        return
    if not await seals_taken(ctx, seams, operation, read):
        return
    if (noted := await note(ctx, operation, read)) is None:
        await ctx.reply(
            "EM-066",
            record=operation.number,
            buttons=(back_button(ctx.texts, operation.id),),
            hint=ctx.texts["EM-020"],
        )
        return
    await records.unconfirm_unit(ctx.conn, operation.id)
    await ctx.close_focus()
    await _ask_right(ctx, operation, noted)


@screen("unitok")
async def _confirm(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """ "Correcto": the unit step is done, if the unit is still what the message showed."""
    operation_id, _, shown = arg.partition("_")
    if (operation := await workable(ctx, operation_id)) is None or await waits(ctx, operation, GUIDE):
        return
    noted = await records.get_unit(ctx.conn, operation.id)
    if noted is None:
        await card(ctx, seams, operation.id)
        return
    if mark(await _shown(ctx, noted)) != shown:  # someone noted other data since
        await _ask_right(ctx, operation, noted)
        return
    await records.confirm_unit(ctx.conn, By(ctx.person, ctx.now), operation)
    await card(ctx, seams, operation.id)
