""" "Hacer guía": what is still missing, the data to type in SOL and the check of its PDF (R-E15, R-E17).

The guide lists no products. Its line labels are copied into SOL, so they are not editable texts.
"""

from __future__ import annotations

import unicodedata
from decimal import Decimal

from invoicebot.channels.base import Button, InboundMessage
from invoicebot.kernel.amounts import plain
from invoicebot.kernel.registry import ModuleContext
from invoicebot.modules.catalog import api as catalog_api
from invoicebot.modules.exports import checks, issue_data, records, unit
from invoicebot.modules.exports.audit import By
from invoicebot.modules.exports.screens import (
    FILED,
    GATHER,
    Seams,
    Upload,
    back_button,
    button,
    screen,
    step,
)
from invoicebot.modules.exports.screens_card import card
from invoicebot.modules.exports.screens_files import show_files
from invoicebot.modules.exports.screens_issue import issue_button, waits
from invoicebot.modules.exports.screens_packing import seals_taken
from invoicebot.modules.exports.screens_place import refuse_origin, workable
from invoicebot.modules.exports.screens_unit import GUIDE, facts, note
from invoicebot.modules.sales import api as sales_api

_SEALS = ("seal_customs", "seal_line")
#: What the guide cannot be made without, in the order it is asked.
_NEEDED = (
    *("dam", "container", "carrier_name", "carrier_ruc", "mtc", "driver_name", "driver_dni"),
    *("driver_licence", "plate_tractor", "tuc_tractor", "plate_trailer", "tuc_trailer"),
    *_SEALS,
    *("terminal_name", "terminal_ruc"),
)
#: What the guide's PDF is checked for (R-E17).
_CHECKED = ("dam", "container", "plate_tractor", "plate_trailer", "driver_licence", *_SEALS, "seal_extra")
_PALLETS_MAX = 99
_QUESTIONS = {"seals": "EM-022", "pallets": "EM-023"}
_GROSS_MAX = 100_000


async def _ask(ctx: ModuleContext, operation: records.Operation, wanted: str) -> None:
    """Ask for the seals, the pallets or one unit fact."""
    await ctx.set_focus("ask", {"operation": operation.id, "field": wanted})
    back = (back_button(ctx.texts, operation.id),)
    if wanted in _QUESTIONS:
        await ctx.reply(_QUESTIONS[wanted], record=operation.number, buttons=back)
        return
    await ctx.reply("EM-021", record=operation.number, buttons=back, field=unit.label(wanted))


async def _blocked(ctx: ModuleContext, seams: Seams, operation: records.Operation) -> bool:
    """Answer EM-009 while the loading branch cannot be the guide's origin (R-E6)."""
    if operation.load_mode != "branch" or operation.branch_id is None:
        return False
    branch = await catalog_api.get_branch(ctx.conn, ctx.areas, operation.branch_id)
    if branch is None:
        raise RuntimeError("an operation without its loading branch")
    return await refuse_origin(ctx, seams, operation, branch)


async def _carry_on(ctx: ModuleContext, seams: Seams, operation: records.Operation) -> None:
    """Ask the first fact still missing, one at a time; when none is, show the guide's data."""
    if await _blocked(ctx, seams, operation):
        await ctx.close_focus()
        return
    noted = await records.get_unit(ctx.conn, operation.id)
    known = await facts(ctx, noted)
    missing = next((name for name in _NEEDED if known[name] is None), None)
    if missing in _SEALS:
        await _ask(ctx, operation, "seals")
    elif missing is not None:
        await _ask(ctx, operation, missing)
    elif noted is None or noted.pallets is None:
        await _ask(ctx, operation, "pallets")
    else:
        await ctx.close_focus()
        await _data(ctx, seams, operation, noted, known)


async def _cases(ctx: ModuleContext, operation: records.Operation) -> Decimal:
    """The cases of the agreed proforma."""
    sale = await sales_api.sale(ctx.conn, operation.quote_id)
    if sale is None:
        raise RuntimeError("an operation without its quotation")
    version = sale.agreed_version or sale.current_version
    lines = await sales_api.sale_lines(ctx.conn, sale.id, version)
    return sum((line.quantity for line in lines), Decimal(0))


async def _data(
    ctx: ModuleContext,
    seams: Seams,
    operation: records.Operation,
    noted: records.Unit,
    known: dict[str, object],
) -> None:
    """EM-024: everything SOL asks, in one message that can be copied."""
    if operation.branch_id is None:
        await card(ctx, seams, operation.id)
        return
    branch = await catalog_api.get_branch(ctx.conn, ctx.areas, operation.branch_id)
    if branch is None:
        raise RuntimeError("an operation without its loading branch")
    gross = noted.gross_kg or Decimal(seams.settings.current.guide_gross_kg)
    seals = f"aduana {noted.seal_customs} · línea {noted.seal_line}"
    if noted.seal_extra:
        seals += f" · {noted.seal_extra}"
    lines = [
        f"Origen: {branch.name}, {branch.address or '—'} (anexo {branch.anexo_code or '—'})",
        f"Destino: {noted.terminal_name}, RUC {noted.terminal_ruc}",
        *([noted.terminal_address] if noted.terminal_address else []),
        f"Motivo: Exportación · DAM {noted.dam}",
        f"Contenedor: {noted.container}",
        f"Precintos: {seals}",
        f"Peso bruto: {plain(gross)} kg",
        f"Pallets: {noted.pallets} · Cajas: {plain(await _cases(ctx, operation))}",
        f"Transportista: {noted.carrier_name}, RUC {noted.carrier_ruc}, MTC {known['mtc']}",
        f"Placa: {noted.plate_tractor} (TUC {known['tuc_tractor']})",
        f"Carreta: {noted.plate_trailer} (TUC {known['tuc_trailer']})",
        f"Conductor: {noted.driver_name}, DNI {noted.driver_dni}, licencia {noted.driver_licence}",
    ]
    buttons = (
        button("kind", ctx.texts["EM-155"], f"{operation.id}_guide"),
        button("gross", ctx.texts["EM-126"], operation.id),
        button("sol", ctx.texts["EM-127"], operation.id),
        *await issue_button(ctx, seams, operation, "guide"),
    )
    await ctx.reply("EM-024", record=operation.number, buttons=buttons, guide="\n".join(lines))


async def _issue_facts(
    ctx: ModuleContext, seams: Seams, operation: records.Operation
) -> issue_data.GuideFacts:
    """What the guide sends: what EM-024 shows, gathered the same way (R-E42)."""
    noted = await records.get_unit(ctx.conn, operation.id)
    known = await facts(ctx, noted)
    branch = (
        await catalog_api.get_branch(ctx.conn, ctx.areas, operation.branch_id)
        if operation.branch_id is not None
        else None
    )
    kept = {
        name: None if known[name] is None else str(known[name])
        for name in ("mtc", "tuc_tractor", "tuc_trailer")
    }
    return issue_data.GuideFacts(
        unit=noted,
        mtc=kept["mtc"],
        tuc_tractor=kept["tuc_tractor"],
        tuc_trailer=kept["tuc_trailer"],
        origin_address=branch.address if branch else None,
        origin_annex=branch.anexo_code if branch else None,
        gross_kg=(noted.gross_kg if noted else None) or Decimal(seams.settings.current.guide_gross_kg),
        cases=await _cases(ctx, operation),
    )


GATHER["guide"] = _issue_facts


@screen("guide")
async def _guide(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    if (operation := await workable(ctx, arg)) is None:
        return
    if operation.load_mode != "branch":  # "Va al puerto" has no guide
        await card(ctx, seams, operation.id)
        return
    await _carry_on(ctx, seams, operation)


def _answered(field: str, text: str) -> dict[str, unit.Value]:
    """The typed ``text`` as the facts ``field`` asked for; empty when it is not them."""
    if field == "seals":
        seals = unit.read_seals(text)
        return seals if all(key in seals for key in _SEALS) else {}
    read = {field: unit.read(field, " ".join(text.split()))}
    return {} if None in read.values() or not text else read


async def _focused(ctx: ModuleContext) -> records.Operation | None:
    """The open operation the typed answer is for; else the step ends."""
    state = ctx.focus.state if ctx.focus is not None else {}
    if (operation := await workable(ctx, str(state.get("operation", "")))) is None:
        await ctx.close_focus()
    return operation


def _count(text: str, largest: int) -> int | None:
    text = unicodedata.normalize("NFKC", text)
    number = int(text) if text.isascii() and text.isdigit() and len(text) <= 6 else 0
    return number if 0 < number <= largest else None


@step("ask")
async def _answer(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, text: str) -> None:
    if (operation := await _focused(ctx)) is None or ctx.focus is None or await waits(ctx, operation, GUIDE):
        return
    field = str(ctx.focus.state.get("field"))
    if field == "pallets":
        if (pallets := _count(text, _PALLETS_MAX)) is None:
            await ctx.reply(
                "EM-066",
                record=operation.number,
                buttons=(back_button(ctx.texts, operation.id),),
                hint=ctx.texts["EM-023"],
            )
            return
        await records.save_unit(ctx.conn, By(ctx.person, ctx.now), operation, {"pallets": pallets})
    elif read := _answered(field, text):
        if not await seals_taken(ctx, seams, operation, read):
            return
        await note(ctx, operation, read)
    else:
        asked = ctx.texts["EM-022"]
        if field not in _QUESTIONS:
            asked = ctx.texts["EM-021"].format(field=unit.label(field))
        await ctx.reply(
            "EM-066",
            record=operation.number,
            buttons=(back_button(ctx.texts, operation.id),),
            hint=asked,
        )
        return
    await _carry_on(ctx, seams, operation)


@screen("gross")
async def _ask_gross(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """ "Cambiar peso", for this guide only."""
    if (operation := await workable(ctx, arg)) is None or await waits(ctx, operation, GUIDE):
        return
    await ctx.set_focus("gross", {"operation": operation.id})
    await ctx.reply(
        "EM-036",
        record=operation.number,
        buttons=(back_button(ctx.texts, operation.id),),
    )


@step("gross")
async def _gross(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, text: str) -> None:
    if (operation := await _focused(ctx)) is None or await waits(ctx, operation, GUIDE):
        return
    if (kg := _count(text, _GROSS_MAX)) is None:
        await ctx.reply(
            "EM-066",
            record=operation.number,
            buttons=(back_button(ctx.texts, operation.id),),
            hint=ctx.texts["EM-036"],
        )
        return
    await records.save_unit(ctx.conn, By(ctx.person, ctx.now), operation, {"gross_kg": kg})
    await _carry_on(ctx, seams, operation)


def _line(ctx: ModuleContext, check: checks.Check) -> str:
    unread = f" ({ctx.texts['EM-523']})" if check.mark == "?" else ""
    return f"{check.mark} {unit.label(check.field)}: {check.expected}{unread}"


async def _filed(ctx: ModuleContext, seams: Seams, operation: records.Operation, upload: Upload) -> None:
    """The check of an uploaded guide: done, or the differences and what to do with them."""
    if operation.load_mode == "port":
        await show_files(ctx, operation)
        return
    if await _blocked(ctx, seams, operation):  # the file is kept, the step stays open
        return
    text = upload.read.text
    noted = await records.get_unit(ctx.conn, operation.id)
    expected = {name: value for name in _CHECKED if (value := getattr(noted, name, None))}
    checked = checks.compare(text, expected)
    doc = checks.guide_number(text)
    wrong = [check for check in checked if check.mark == "✗" and check.found is not None]
    if not wrong:
        await _done(ctx, operation, doc, "\n".join(_line(ctx, check) for check in checked))
        return
    found = {c.field: str(unit.read(c.field, c.found or "") or c.found) for c in wrong}
    lines = [
        _line(ctx, checks.Check(c.field, found[c.field], "✓") if c.field in found else c) for c in checked
    ]
    state = {"operation": operation.id, "found": found, "doc": doc, "checks": "\n".join(lines)}
    await ctx.set_focus("checked", state)
    answers: tuple[Button, ...] = (
        button("redo", ctx.texts["EM-157"], operation.id),
        button("stands", ctx.texts["EM-158"], operation.id),
    )
    for check in wrong:
        values = {"field": unit.label(check.field), "found": found[check.field], "expected": check.expected}
        buttons = answers if check is wrong[-1] else ()
        await ctx.reply("EM-026", record=operation.number, buttons=buttons, **values)


FILED["guide"] = _filed


async def _saved(ctx: ModuleContext, operation: records.Operation, doc: str, lines: str) -> None:
    await records.save_unit(ctx.conn, By(ctx.person, ctx.now), operation, {"guide_doc": doc})
    await ctx.close_focus()
    back = (button("open", ctx.texts["EM-117"], operation.id),)
    await ctx.reply("EM-025", record=operation.number, buttons=back, doc=doc, checks=lines)


async def _done(ctx: ModuleContext, operation: records.Operation, doc: str | None, lines: str) -> None:
    """The step is done at once; a number that was not read is asked after."""
    await records.finish_guide(ctx.conn, By(ctx.person, ctx.now), operation)
    if doc is not None:
        await _saved(ctx, operation, doc, lines)
        return
    await ctx.set_focus("doc", {"operation": operation.id, "checks": lines})
    await ctx.reply(
        "EM-065",
        record=operation.number,
        buttons=(back_button(ctx.texts, operation.id),),
    )


@step("doc")
async def _typed_doc(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, text: str) -> None:
    if (operation := await _focused(ctx)) is None or ctx.focus is None or await waits(ctx, operation, GUIDE):
        return
    if (doc := checks.doc_number(text)) is None:
        await ctx.reply(
            "EM-066",
            record=operation.number,
            buttons=(back_button(ctx.texts, operation.id),),
            hint=ctx.texts["EM-065"],
        )
        return
    await _saved(ctx, operation, doc, str(ctx.focus.state.get("checks", "")))


@screen("stands")
async def _stands(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """ "Vale la guía": the operation takes what the guide says."""
    if (operation := await workable(ctx, arg)) is None or await _blocked(ctx, seams, operation):
        return
    if await waits(ctx, operation, GUIDE):
        return
    focus = ctx.focus
    if focus is None or focus.step != "checked" or focus.state.get("operation") != operation.id:
        await card(ctx, seams, operation.id)  # answered before, or the question is gone
        return
    found = dict(focus.state["found"])
    if not await seals_taken(ctx, seams, operation, found):
        return
    await records.save_unit(ctx.conn, By(ctx.person, ctx.now), operation, found)
    await _done(ctx, operation, focus.state.get("doc"), str(focus.state["checks"]))


@screen("redo")
async def _redo(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """ "Haré otra": the step stays open."""
    if (operation := await workable(ctx, arg)) is not None:
        await ctx.close_focus()
        await card(ctx, seams, operation.id)


@screen("sol")
async def _sol(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """ "Ya la hice en SOL": done, with no file; not while a guide attempt waits (R-E46)."""
    if (operation := await workable(ctx, arg)) is None or await waits(ctx, operation, GUIDE):
        return
    if await _blocked(ctx, seams, operation):
        return
    await records.finish_guide(ctx.conn, By(ctx.person, ctx.now), operation)
    await ctx.close_focus()
    await card(ctx, seams, operation.id)
