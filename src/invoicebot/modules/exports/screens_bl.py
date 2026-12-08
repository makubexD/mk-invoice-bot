"""The bill of lading draft: taking it and showing how it compares (R-E27)."""

from __future__ import annotations

from collections.abc import Sequence

from invoicebot.channels.base import InboundMessage
from invoicebot.kernel.registry import ModuleContext
from invoicebot.modules.exports import bl, checks, documents, records, unit
from invoicebot.modules.exports.screens import FILED, Seams, Upload, button, screen
from invoicebot.modules.exports.screens_files import ask_file
from invoicebot.modules.exports.screens_invoice import agreed_proforma
from invoicebot.modules.exports.screens_place import workable

_CODES = ("container", "seal_customs", "seal_line", "seal_extra")
_LABELS = {
    "consignee": "Consignatario",
    "loading_port": "Puerto de embarque",
    "destination_port": "Puerto de destino",
    "pallets": "Pallets",
    "cases": "Cajas",
    "weight": "Peso de carga (kg)",
    "tare": "Tara (kg)",
}
#: What differs is listed first, then what could not be read.
_ORDER = {"✗": 0, "?": 1, "✓": 2}
#: The lines that are not right which the message names; the rest are counted.
_SHOWN_LINES = 9


@screen("bl")
async def _bl(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """ "Subir BL"."""
    if (operation := await workable(ctx, arg)) is not None:
        await ask_file(ctx, operation, "bl_draft")


async def _wanted(ctx: ModuleContext, seams: Seams, operation: records.Operation) -> bl.Wanted:
    """The operation's, the proforma's and the ticket's facts, as they are now."""
    proforma = await agreed_proforma(ctx, operation)
    noted = await records.get_unit(ctx.conn, operation.id)
    return bl.Wanted(
        consignee=proforma.name,
        loading_port=seams.settings.current.loading_port,
        destination_port=operation.destination_port,
        codes={name: value for name in _CODES if (value := getattr(noted, name, None))},
        lines=tuple(bl.Line(line.text, line.quantity) for line in proforma.lines),
        pallets=None if noted is None else noted.pallets,
        weight_kg=(await documents.get(ctx.conn, operation.id)).ticket_kg,
        tare_kg=None if noted is None else noted.tare_kg,
    )


def _label(field: str) -> str:
    if field.startswith("line_"):
        return f"Línea {field.removeprefix('line_')}"
    return _LABELS.get(field) or unit.label(field)


def _row(ctx: ModuleContext, check: checks.Check) -> str:
    unread = f" ({ctx.texts['EM-523']})" if check.mark == "?" else ""
    other = "" if check.found is None else f" (el BL dice {check.found})"
    return f"{check.mark} {_label(check.field)}: {check.expected}{unread}{other}"


def _report(ctx: ModuleContext, found: Sequence[checks.Check]) -> str:
    """Each fact with its mark; the lines that are right are only counted."""
    lines = [check for check in found if check.field.startswith("line_")]
    wrong = sorted((c for c in lines if c.mark != "✓"), key=lambda c: _ORDER[c.mark])
    facts = [check for check in found if check not in lines]
    shown = sorted([*facts, *wrong[:_SHOWN_LINES]], key=lambda c: _ORDER[c.mark])
    rows = [_row(ctx, check) for check in shown]
    if len(wrong) > _SHOWN_LINES:
        rows.append(ctx.texts["EM-528"].format(n=len(wrong) - _SHOWN_LINES))
    if lines and not wrong:
        rows.append(f"✓ Líneas: {len(lines)}")
    return "\n".join(rows)


async def _filed(ctx: ModuleContext, seams: Seams, operation: records.Operation, upload: Upload) -> None:
    """EM-055 when something was read and nothing differs, else EM-056."""
    found = bl.compare(upload.read.text, await _wanted(ctx, seams, operation))
    marks = {check.mark for check in found}
    message = "EM-055" if "✓" in marks and "✗" not in marks else "EM-056"
    await ctx.close_focus()
    back = (button("open", ctx.texts["EM-117"], operation.id),)
    await ctx.reply(message, record=operation.number, buttons=back, checks=_report(ctx, found))


FILED["bl_draft"] = _filed
