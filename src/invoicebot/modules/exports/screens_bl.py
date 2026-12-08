"""The bill of lading draft: its comparison, approval and correction (R-E27, R-E28)."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from invoicebot.channels.base import Button, InboundMessage
from invoicebot.kernel.registry import ModuleContext
from invoicebot.modules.exports import bl, checks, documents, records, rights, unit
from invoicebot.modules.exports.audit import By
from invoicebot.modules.exports.screens import FILED, Seams, Upload, button, screen
from invoicebot.modules.exports.screens_card import card
from invoicebot.modules.exports.screens_files import ask_file
from invoicebot.modules.exports.screens_invoice import agreed_proforma
from invoicebot.modules.exports.screens_place import workable
from invoicebot.modules.exports.screens_send import invoice_number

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
#: One compared fact as it is stored.
type Row = dict[str, Any]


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


def _label(field: str, lines: Sequence[bl.Line]) -> str:
    if field.startswith("line_"):
        return f"Cajas {lines[int(field.removeprefix('line_')) - 1].text}"
    return _LABELS.get(field) or unit.label(field)


def _stored(check: checks.Check, lines: Sequence[bl.Line]) -> Row:
    """One compared fact as ``exports_documents.bl_checks`` keeps it."""
    return {
        "label": _label(check.field, lines),
        "expected": check.expected,
        "mark": check.mark,
        "found": check.found,
        "line": check.field.startswith("line_"),
    }


def _row(ctx: ModuleContext, row: Row) -> str:
    unread = f" ({ctx.texts['EM-523']})" if row["mark"] == "?" else ""
    other = "" if row["found"] is None else f" (el BL dice {row['found']})"
    return f"{row['mark']} {row['label']}: {row['expected']}{unread}{other}"


def _report(ctx: ModuleContext, rows: Sequence[Row]) -> str:
    """Each fact with its mark; the lines that are right are only counted."""
    lines = [row for row in rows if row["line"]]
    wrong = sorted((row for row in lines if row["mark"] != "✓"), key=lambda row: _ORDER[row["mark"]])
    facts = [row for row in rows if not row["line"]]
    shown = sorted([*facts, *wrong[:_SHOWN_LINES]], key=lambda row: _ORDER[row["mark"]])
    text = [_row(ctx, row) for row in shown]
    if len(wrong) > _SHOWN_LINES:
        text.append(ctx.texts["EM-528"].format(n=len(wrong) - _SHOWN_LINES))
    if lines and not wrong:
        text.append(f"✓ Líneas: {len(lines)}")
    return "\n".join(text)


def _clean(rows: Sequence[Row]) -> bool:
    """Whether something was read and nothing differs."""
    marks = {row["mark"] for row in rows}
    return "✓" in marks and "✗" not in marks


def resealed(held: dict[str, Any], column: str, old: str, new: str) -> dict[str, Any]:
    """The comparison after a seal changed: the draft that matched the old one now differs."""
    rows = []
    for row in held["rows"]:
        if row["label"] == unit.label(column):
            if row["mark"] == "✓":
                row = row | {"mark": "✗", "found": old}
            elif row["found"] is not None and unit.code(row["found"]) == unit.code(new):
                row = row | {"mark": "✓", "found": None}
            row = row | {"expected": new}
        rows.append(row)
    return held | {"rows": rows, "reseals": held.get("reseals", 0) + 1}


async def _show(ctx: ModuleContext, operation: records.Operation, noted: documents.Documents) -> None:
    """EM-055 or EM-056; only who may approve is offered it, and only while not approved."""
    held = noted.bl_checks or {}
    draft = bl.draft_arg(operation.id, held)
    approves = noted.bl_approved_at is None and rights.allowed(ctx.areas, "approve")
    clean = _clean(held["rows"])
    fix = button("blfix", ctx.texts["EM-141"], draft)
    see = button("files", ctx.texts["EM-140"], operation.id)
    buttons: list[Button] = [see, fix] if clean else [fix, see]
    if approves and clean:
        buttons.insert(0, button("blok", ctx.texts["EM-139"], draft))
    elif approves:
        buttons.insert(1, button("blanyway", ctx.texts["EM-142"], draft))
    message = "EM-055" if clean else "EM-056"
    report = _report(ctx, held["rows"])
    await ctx.reply(message, record=operation.number, buttons=tuple(buttons), checks=report)


async def _filed(ctx: ModuleContext, seams: Seams, operation: records.Operation, upload: Upload) -> None:
    """A new draft is compared, clears an earlier approval and starts the reminder again."""
    wanted = await _wanted(ctx, seams, operation)
    rows = [_stored(check, wanted.lines) for check in bl.compare(upload.read.text, wanted)]
    changes = {
        "bl_checks": {"file": upload.file.id, "rows": rows},
        "bl_approved_at": None,
        "bl_approved_by": None,
        "bl_asked_at": None,
    }
    await documents.save(ctx.conn, By(ctx.person, ctx.now), operation, changes)
    await records.drop_reminder(ctx.conn, operation.id, "bl")
    await ctx.close_focus()
    await _show(ctx, operation, await documents.get(ctx.conn, operation.id))


FILED["bl_draft"] = _filed


@screen("blsee")
async def _see(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """ "Ver comparación"."""
    if (operation := await workable(ctx, arg)) is None:
        return
    noted = await documents.get(ctx.conn, operation.id)
    if noted.bl_checks is None:
        await card(ctx, seams, operation.id)
        return
    await _show(ctx, operation, noted)


async def _current(
    ctx: ModuleContext, seams: Seams, arg: str, *, approving: bool = False
) -> tuple[records.Operation, documents.Documents] | None:
    """The operation of a button still about its newest draft, not yet approved.

    Else None, with the card when the draft was replaced or approved or a seal changed since, or
    when ``approving`` is not this person's to do.
    """
    if (operation := await workable(ctx, arg.partition("_")[0])) is None:
        return None
    noted = await documents.get(ctx.conn, operation.id)
    held = noted.bl_checks
    stale = held is None or arg != bl.draft_arg(operation.id, held) or noted.bl_approved_at is not None
    if stale or (approving and not rights.allowed(ctx.areas, "approve")):
        await card(ctx, seams, operation.id)
        return None
    return operation, noted


async def _approve(ctx: ModuleContext, operation: records.Operation) -> None:
    changes = {"bl_approved_at": ctx.now, "bl_approved_by": ctx.person}
    await documents.save(ctx.conn, By(ctx.person, ctx.now), operation, changes)
    await records.drop_reminder(ctx.conn, operation.id, "bl")


async def _answer(ctx: ModuleContext, operation: records.Operation, noted: documents.Documents) -> None:
    """EM-058: the reply to copy, naming the documents still to be sent with it."""
    done = noted.packing_list_at is not None and noted.invoice_ok_at is not None
    buttons = [button("open", ctx.texts["EM-117"], operation.id)]
    text = ctx.texts["EM-204"]
    if done and noted.unsent:
        doc = invoice_number(await records.files_of(ctx.conn, operation.id))
        text = ctx.texts["EM-205"].format(doc=doc)
        buttons.insert(0, button("sent", ctx.texts["EM-137"], operation.id))
    await ctx.reply("EM-058", record=operation.number, buttons=tuple(buttons), text=text)


@screen("blok")
async def _ok(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """ "Conforme", on a comparison with nothing that differs."""
    if (found := await _current(ctx, seams, arg, approving=True)) is None:
        return
    operation, noted = found
    if not _clean((noted.bl_checks or {})["rows"]):
        await _show(ctx, operation, noted)
        return
    await _approve(ctx, operation)
    await _answer(ctx, operation, noted)


@screen("blanyway")
async def _anyway(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """ "Aprobar igual": asked once more (EM-057)."""
    if (found := await _current(ctx, seams, arg, approving=True)) is None:
        return
    operation, _ = found
    buttons = (
        button("blsure", ctx.texts["EM-142"], arg),
        button("open", ctx.texts["EM-117"], operation.id),
    )
    await ctx.reply("EM-057", record=operation.number, buttons=buttons)


@screen("blsure")
async def _sure(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """The second "Aprobar igual"."""
    if (found := await _current(ctx, seams, arg, approving=True)) is None:
        return
    operation, noted = found
    await _approve(ctx, operation)
    await _answer(ctx, operation, noted)


@screen("blapproved")
async def _outside(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """ "Ya lo aprobé": approved outside the bot, so there is no reply to copy."""
    if (found := await _current(ctx, seams, arg, approving=True)) is None:
        return
    operation, _ = found
    await _approve(ctx, operation)
    await card(ctx, seams, operation.id)


@screen("blfix")
async def _fix(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """ "Pedir corrección": the text to copy, built from what differs."""
    if (found := await _current(ctx, seams, arg)) is None:
        return
    operation, noted = found
    rows = (noted.bl_checks or {})["rows"]
    changes = "; ".join(f"{row['label']}: {row['expected']}" for row in rows if row["mark"] == "✗")
    # With nothing marked different, the person writes what to correct where the dots are.
    text = ctx.texts["EM-206"].format(changes=changes or "…")
    buttons = (
        button("blasked", ctx.texts["EM-143"], arg),
        button("open", ctx.texts["EM-117"], operation.id),
    )
    await ctx.reply("EM-053", record=operation.number, buttons=buttons, text=text, files="")


@screen("blasked")
async def _asked(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """ "Ya la pedí": noted; the reminder goes on until the BL is approved."""
    if (found := await _current(ctx, seams, arg)) is None:
        return
    operation, _ = found
    await documents.save(ctx.conn, By(ctx.person, ctx.now), operation, {"bl_asked_at": ctx.now})
    await card(ctx, seams, operation.id)
