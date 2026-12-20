"""The weighbridge ticket: its cargo weight, its check and the seals that differ (R-E21).

The ticket's weight is for the packing list only; the guide keeps its own.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from decimal import Decimal
from typing import Any

from invoicebot.channels.base import InboundMessage
from invoicebot.kernel.amounts import plain
from invoicebot.kernel.registry import ModuleContext
from invoicebot.modules.exports import checks, documents, records, ticket, unit
from invoicebot.modules.exports.audit import By
from invoicebot.modules.exports.screens import (
    FILED,
    Seams,
    Upload,
    back_button,
    button,
    mark,
    screen,
    step,
)
from invoicebot.modules.exports.screens_files import ask_file
from invoicebot.modules.exports.screens_issue import waits
from invoicebot.modules.exports.screens_packing import seals_taken
from invoicebot.modules.exports.screens_place import workable
from invoicebot.modules.exports.screens_unit import GUIDE, note

#: Seals the person is asked about when the ticket says otherwise; a third one is only stored.
_ASKED = ("seal_customs", "seal_line")
_SHOWN = ("container", *_ASKED, "seal_extra")
#: A thousands separator inside a number, so the tare compares with or without it.
_THOUSANDS = re.compile(r"(?<=[0-9])[,.](?=[0-9]{3}(?![0-9]))")


@screen("ticket")
async def _ticket(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """ "Subir ticket"."""
    if (operation := await workable(ctx, arg)) is not None:
        await ask_file(ctx, operation, "ticket")


async def _check(ctx: ModuleContext, operation: records.Operation, text: str) -> list[checks.Check]:
    noted = await records.get_unit(ctx.conn, operation.id)
    expected = {name: value for name in _SHOWN if (value := getattr(noted, name, None))}
    found = checks.compare(text, expected)
    if noted is not None and noted.tare_kg is not None:
        tare = f"{noted.tare_kg:.0f}"
        found += checks.compare(_THOUSANDS.sub("", text), {"tare_kg": tare})
    return found


def _line(ctx: ModuleContext, check: Mapping[str, str]) -> str:
    name = "Tara" if check["field"] == "tare_kg" else unit.label(check["field"])
    unread = f" ({ctx.texts['EM-523']})" if check["mark"] == "?" else ""
    return f"{check['mark']} {name}: {check['value']}{unread}"


async def _show(ctx: ModuleContext, operation: records.Operation, rows: Sequence[Mapping[str, str]]) -> None:
    """Ask about the next seal that differs; with none left, EM-041."""
    differing = next((row for row in rows if row.get("found")), None)
    if differing is not None:
        await ctx.set_focus("seal_differs", {"operation": operation.id, "checks": list(rows)})
        asked = f"{operation.id}_{_seal_mark(differing)}"
        answers = (
            button("sealticket", ctx.texts["EM-131"], asked),
            button("sealnoted", ctx.texts["EM-132"], asked),
            back_button(ctx.texts, operation.id),
        )
        values = {"found": differing["found"], "expected": differing["value"]}
        await ctx.reply("EM-042", record=operation.number, buttons=answers, **values)
        return
    await ctx.close_focus()
    weight = (await documents.get(ctx.conn, operation.id)).ticket_kg or Decimal(0)
    buttons = (
        button("packing", ctx.texts["EM-130"], operation.id),
        button("reticket", ctx.texts["EM-124"], operation.id),
        back_button(ctx.texts, operation.id),
    )
    values = {"weight": plain(weight), "checks": "\n".join(_line(ctx, row) for row in rows)}
    await ctx.reply("EM-041", record=operation.number, buttons=buttons, **values)


def _seal_mark(row: Mapping[str, str]) -> str:
    return mark(f"{row['field']}={row['found']}")


def _rows(found: Sequence[checks.Check]) -> list[dict[str, str]]:
    rows = []
    for check in found:
        row = {"field": check.field, "value": check.expected, "mark": check.mark}
        if check.field in _ASKED and check.mark == "✗" and check.found is not None:
            row["found"] = str(unit.read(check.field, check.found) or check.found)
        rows.append(row)
    return rows


async def _save_weight(ctx: ModuleContext, operation: records.Operation, weight: Decimal | None) -> None:
    """Another weight than a made list was spread from: its lines and the BL approval no longer stand."""
    held = await documents.get(ctx.conn, operation.id)
    changes: dict[str, object] = {"ticket_kg": weight, "ticket_at": ctx.now}
    if held.packing_sheet_id is not None and weight != held.ticket_kg:
        changes |= {**documents.LIST_UNDONE, **documents.BL_UNAPPROVED, "packing_stale": True}
    await documents.save(ctx.conn, By(ctx.person, ctx.now), operation, changes)


async def _note_seals(
    ctx: ModuleContext, seams: Seams, operation: records.Operation, seals: Mapping[str, unit.Value]
) -> bool:
    """Note the seals, in a made list's Sheet too; False when not written (EM-064) or a guide waits."""
    if await waits(ctx, operation, GUIDE) or not await seals_taken(ctx, seams, operation, seals):
        return False
    await note(ctx, operation, seals)
    return True


async def _filed(ctx: ModuleContext, _seams: Seams, operation: records.Operation, upload: Upload) -> None:
    """A new ticket replaces what an earlier one said."""
    text = upload.read.text
    weight = ticket.net_weight(text)
    await _save_weight(ctx, operation, weight)
    rows = _rows(await _check(ctx, operation, text))
    if weight is not None:
        await _show(ctx, operation, rows)
        return
    await ctx.set_focus("ticket_weight", {"operation": operation.id, "checks": rows})
    await ctx.reply(
        "EM-040",
        record=operation.number,
        buttons=(back_button(ctx.texts, operation.id),),
    )


FILED["ticket"] = _filed


async def _focused(ctx: ModuleContext) -> tuple[records.Operation, dict[str, Any]] | None:
    state = ctx.focus.state if ctx.focus is not None else {}
    if (operation := await workable(ctx, str(state.get("operation", "")))) is None:
        await ctx.close_focus()
        return None
    return operation, dict(state)


@screen("reticket")
async def _correct(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """ "Corregir": the weight, then the seals."""
    if (operation := await workable(ctx, arg)) is None:
        return
    await ctx.set_focus("ticket_weight", {"operation": operation.id, "then": "seals"})
    await ctx.reply(
        "EM-040",
        record=operation.number,
        buttons=(back_button(ctx.texts, operation.id),),
    )


@step("ticket_weight")
async def _weight(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, text: str) -> None:
    if (found := await _focused(ctx)) is None:
        return
    operation, state = found
    if (weight := ticket.typed_weight(text)) is None:
        await ctx.reply(
            "EM-040",
            record=operation.number,
            buttons=(back_button(ctx.texts, operation.id),),
        )
        return
    await _save_weight(ctx, operation, weight)
    if state.get("then") == "seals":
        await ctx.set_focus("ticket_seals", {"operation": operation.id})
        await ctx.reply(
            "EM-022",
            record=operation.number,
            buttons=(back_button(ctx.texts, operation.id),),
        )
        return
    await _show(ctx, operation, state.get("checks", []))


@step("ticket_seals")
async def _seals(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, text: str) -> None:
    if (found := await _focused(ctx)) is None:
        return
    operation, _state = found
    if not (seals := unit.read_seals(text)):
        await ctx.reply(
            "EM-066",
            record=operation.number,
            buttons=(back_button(ctx.texts, operation.id),),
            hint=ctx.texts["EM-022"],
        )
        return
    if not await _note_seals(ctx, seams, operation, seals):
        return
    rows = [{"field": name, "value": str(value), "mark": "✓"} for name, value in seals.items()]
    await _show(ctx, operation, rows)


async def _answer_seal(ctx: ModuleContext, seams: Seams, arg: str, *, from_ticket: bool) -> None:
    operation_id, _, shown = arg.partition("_")
    if (operation := await workable(ctx, operation_id)) is None:
        return
    focus = ctx.focus
    if focus is None or focus.step != "seal_differs" or focus.state.get("operation") != operation.id:
        return  # answered before, or the question is gone
    rows = [dict(row) for row in focus.state["checks"]]
    differing = next((row for row in rows if row.get("found")), None)
    if differing is None or _seal_mark(differing) != shown:
        return  # a second tap, or the ticket was replaced
    found = differing.pop("found")
    differing["mark"] = "✓"
    if from_ticket:
        differing["value"] = found
        if not await _note_seals(ctx, seams, operation, {differing["field"]: found}):
            return
    await _show(ctx, operation, rows)


@screen("sealticket")
async def _take_ticket(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    await _answer_seal(ctx, seams, arg, from_ticket=True)


@screen("sealnoted")
async def _keep_noted(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    await _answer_seal(ctx, seams, arg, from_ticket=False)
