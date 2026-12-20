""" "Factura": the data to type in SOL, the check of the issued invoice and its correction (R-E24, R-E25).

The line labels are copied into SOL, so they are not editable texts.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from invoicebot.channels.base import Button, InboundMessage
from invoicebot.kernel import export_amounts
from invoicebot.kernel.amounts import money, plain
from invoicebot.kernel.registry import ModuleContext
from invoicebot.modules.catalog import api as catalog_api
from invoicebot.modules.exports import checks, documents, invoice, issue_data, records, rights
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
from invoicebot.modules.exports.screens_files import FILE_STEP, ask_file
from invoicebot.modules.exports.screens_issue import issue_button, waits
from invoicebot.modules.exports.screens_place import workable
from invoicebot.modules.exports.screens_send import send_button
from invoicebot.modules.sales import api as sales_api

#: The lines EM-047 holds; the rest follow in a message without buttons.
_SHOWN_LINES = 9
_LINES_PER_MESSAGE = 20
_NOTE = "credit_note"


@dataclass(frozen=True, slots=True)
class Proforma:
    """The agreed version and its customer, as the invoice must repeat them."""

    version: int
    currency: str
    total: Decimal
    lines: list[sales_api.SaleLine]
    name: str
    tax_id: str | None
    address: str | None
    country: str | None

    def wanted(self) -> invoice.Wanted:
        lines = tuple(
            invoice.Line(
                line.quantity,
                None if line.price is None else sales_api.line_amount(line.quantity, line.price),
            )
            for line in self.lines
        )
        return invoice.Wanted(self.tax_id, self.currency, self.total, lines)


async def agreed_proforma(ctx: ModuleContext, operation: records.Operation) -> Proforma:
    sale = await sales_api.sale(ctx.conn, operation.quote_id)
    customer = await catalog_api.get_customer(ctx.conn, ctx.areas, operation.customer_id)
    if sale is None or customer is None:
        raise RuntimeError("an operation without its quotation or customer")
    version = sale.agreed_version or sale.current_version
    versions = await sales_api.sale_versions(ctx.conn, sale.id)
    return Proforma(
        version=version,
        currency=sale.currency,
        total=next(v.total for v in versions if v.version == version),
        lines=await sales_api.sale_lines(ctx.conn, sale.id, version),
        name=customer.legal_name or customer.short_name,
        tax_id=customer.tax_id or customer.ruc,
        address=customer.address,
        country=customer.country,
    )


async def _issue_facts(
    ctx: ModuleContext, seams: Seams, operation: records.Operation
) -> issue_data.InvoiceFacts:
    """What the invoice sends: what EM-047 shows, gathered the same way (R-E42)."""
    proforma, settings = await agreed_proforma(ctx, operation), seams.settings.current
    return issue_data.InvoiceFacts(
        customer_name=proforma.name,
        tax_id=proforma.tax_id,
        address=proforma.address,
        country=proforma.country,
        currency=proforma.currency,
        total=proforma.total,
        lines=tuple(
            issue_data.ProformaLine(line.text, line.quantity, line.unit, line.price)
            for line in proforma.lines
        ),
        incoterm=settings.incoterm,
        loading_port=settings.loading_port,
        payment_terms=settings.payment_terms,
    )


GATHER["invoice"] = _issue_facts


def _described(proforma: Proforma, position: int) -> str:
    """One line as SOL asks for it."""
    line = proforma.lines[position]
    parts = [f"{position + 1}. {plain(line.quantity)} {line.unit or ''}".rstrip(), line.text]
    if line.price is not None:
        amount = sales_api.line_amount(line.quantity, line.price)
        parts.append(f"P.U. {money(line.price, proforma.currency)} = {money(amount, proforma.currency)}")
    return " · ".join(parts)


@screen("invoice")
async def _data(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """EM-047: everything SOL asks, in a message that can be copied."""
    if (operation := await workable(ctx, arg)) is None:
        return
    proforma = await agreed_proforma(ctx, operation)
    settings = seams.settings.current
    lines = [_described(proforma, position) for position in range(len(proforma.lines))]
    cases = sum((line.quantity for line in proforma.lines), Decimal(0))
    text = [
        f"Cliente: {proforma.name}",
        f"Identificación: {proforma.tax_id or '—'}",
        f"Dirección: {proforma.address or '—'}",
        f"Moneda: {proforma.currency}",
        *lines[:_SHOWN_LINES],
        f"Total: {money(proforma.total, proforma.currency)} · IGV 0.00",
        f"Observación: {issue_data.observation(cases, settings.incoterm, settings.loading_port)}",
        f"Forma de pago: {settings.payment_terms}",
    ]
    upload = (
        button("kind", ctx.texts["EM-133"], f"{operation.id}_invoice"),
        *await issue_button(ctx, seams, operation, "invoice"),
        back_button(ctx.texts, operation.id),
    )
    await ctx.reply("EM-047", record=operation.number, buttons=upload, invoice="\n".join(text))
    for start in range(_SHOWN_LINES, len(lines), _LINES_PER_MESSAGE):
        rest = "\n".join(lines[start : start + _LINES_PER_MESSAGE])
        await ctx.reply("EM-534", record=operation.number, lines=rest)


def _report(ctx: ModuleContext, proforma: Proforma, result: invoice.Result) -> str:
    """Each fact with its mark and what it should say."""

    def line(mark: checks.Mark, label: str, expected: str) -> str:
        unread = f" ({ctx.texts['EM-523']})" if mark == "?" else ""
        return f"{mark} {label}: {expected}{unread}"

    rows = [
        line(result.tax_id, "Identificación", proforma.tax_id or "—"),
        line(result.currency, "Moneda", proforma.currency),
        line(result.total, "Total", money(proforma.total, proforma.currency)),
    ]
    wrong = [(n, mark) for n, mark in enumerate(result.lines) if mark != "✓"]
    expected = proforma.wanted().lines
    for position, mark in wrong[:_SHOWN_LINES]:
        wanted = expected[position]
        amount = "—" if wanted.amount is None else money(wanted.amount, proforma.currency)
        rows.append(line(mark, f"Línea {position + 1}", f"{plain(wanted.quantity)} = {amount}"))
    if len(wrong) > _SHOWN_LINES:
        rows.append(ctx.texts["EM-528"].format(n=len(wrong) - _SHOWN_LINES))
    if not wrong:
        rows.append(line("✓", "Líneas", str(len(result.lines))))
    if result.count is not None:
        rows.append(line("✗", "Número de líneas", f"{len(result.lines)}, la factura tiene {result.count}"))
    return "\n".join(rows)


async def _accept(ctx: ModuleContext, operation: records.Operation, file_id: int, doc: str | None) -> None:
    """The invoice stands; a number that was not read is asked after (EM-065)."""
    changes = {"invoice_ok_at": ctx.now, "invoice_ok_by": ctx.person}
    await documents.save(ctx.conn, By(ctx.person, ctx.now), operation, changes)
    if doc is None:
        await ctx.set_focus("invoice_doc", {"operation": operation.id, "file": file_id})
        await ctx.reply(
            "EM-065",
            record=operation.number,
            buttons=(back_button(ctx.texts, operation.id),),
        )
        return
    await _accepted(ctx, operation, doc)


async def _accepted(ctx: ModuleContext, operation: records.Operation, doc: str) -> None:
    await ctx.close_focus()
    version = (await agreed_proforma(ctx, operation)).version
    back = (button("open", ctx.texts["EM-117"], operation.id),)
    await ctx.reply("EM-048", record=operation.number, buttons=back, doc=doc, version=version)


async def _filed(ctx: ModuleContext, _seams: Seams, operation: records.Operation, upload: Upload) -> None:
    """A new invoice replaces what an earlier one was found to be."""
    proforma = await agreed_proforma(ctx, operation)
    result = invoice.check(upload.read, proforma.wanted())
    doc = invoice.number_read(upload.read)
    await records.set_read(
        ctx.conn, By(ctx.person, ctx.now), upload.file.id, doc, invoice.total_read(upload.read)
    )
    corrects = any(f.kind == _NOTE for f in await _issued(ctx, operation))
    if corrects and "✗" not in (result.tax_id, result.currency):
        await _settle(ctx, operation)  # after a note, only the sum says whether it is right
        return
    if result.ok and not corrects:
        await _accept(ctx, operation, upload.file.id, doc)
        return
    await _unaccept(ctx, operation)
    buttons: tuple[Button, ...] = (
        button("correct", ctx.texts["EM-165"], operation.id),
        button("kind", ctx.texts["EM-135"], f"{operation.id}_invoice"),
    )
    if rights.allowed(ctx.areas, "accept"):
        stands = button("invoiceok", ctx.texts["EM-136"], f"{operation.id}_{upload.file.id}")
        buttons = (*buttons, stands)
    buttons = (*buttons, back_button(ctx.texts, operation.id))
    values = {"doc": doc or ctx.texts["EM-164"], "checks": _report(ctx, proforma, result)}
    await ctx.reply("EM-049", record=operation.number, buttons=buttons, **values)


FILED["invoice"] = _filed

#: The kinds whose attempt blocks the invoice's actions (R-E46).
INVOICING = ("invoice", "credit_note")


@screen("invoiceok")
async def _stands(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """ "Está bien", the admin's, for the newest invoice only (R-E2, R-E24)."""
    operation_id, _, file_id = arg.partition("_")
    if (operation := await workable(ctx, operation_id)) is None or await waits(ctx, operation, INVOICING):
        return
    filed = await _issued(ctx, operation)
    noted = await documents.get(ctx.conn, operation.id)
    newest = filed[-1] if filed else None  # a credit note filed since makes the button stale
    current = newest is not None and str(newest.id) == file_id and noted.invoice_ok_at is None
    if newest is None or not current or not rights.allowed(ctx.areas, "accept"):
        await card(ctx, seams, operation.id)
        return
    await _accept(ctx, operation, newest.id, newest.doc)


async def _issued(ctx: ModuleContext, operation: records.Operation) -> list[records.File]:
    """The invoices and credit notes filed, oldest first."""
    filed = await records.files_of(ctx.conn, operation.id)
    return [f for f in filed if f.kind in ("invoice", _NOTE)]


async def _unaccept(ctx: ModuleContext, operation: records.Operation) -> None:
    changes = {"invoice_ok_at": None, "invoice_ok_by": None}
    await documents.save(ctx.conn, By(ctx.person, ctx.now), operation, changes)


async def _settle(ctx: ModuleContext, operation: records.Operation, *, answered: bool = False) -> None:
    """Ask what is still unread, then "¿Hay factura nueva?" after a note, else say the sum (R-E25)."""
    filed = await _issued(ctx, operation)
    counted = export_amounts.counted(filed)
    for file in counted:
        if file.doc is None or file.total is None:
            field = "doc" if file.doc is None else "total"
            await ctx.set_focus("correction", {"operation": operation.id, "file": file.id, "field": field})
            asked = "EM-065" if field == "doc" else "EM-067"
            kind = ctx.texts["EM-164" if file.kind == "invoice" else "EM-165"]
            await ctx.reply(
                asked,
                record=f"{operation.number} · {kind} {file.doc or ''}".rstrip(),
                buttons=(back_button(ctx.texts, operation.id),),
            )
            return
    await ctx.close_focus()
    if filed and filed[-1].kind == _NOTE and not answered:
        answers = (
            button("newinvoice", ctx.texts["EM-182"], operation.id),
            button("nonew", ctx.texts["EM-183"], operation.id),
            back_button(ctx.texts, operation.id),
        )
        await ctx.reply("EM-051", record=operation.number, buttons=answers)
        return
    await _sum(ctx, operation, counted)


async def invoiced_net(ctx: ModuleContext, operation: records.Operation) -> Decimal | None:
    """What the counted invoices and notes add up to; None with none filed or a total still unread."""
    counted = export_amounts.counted(await _issued(ctx, operation))
    if not counted or any(f.total is None for f in counted):
        return None
    return export_amounts.net_of((f.kind, f.doc or "", f.total or Decimal(0)) for f in counted)


async def recheck_invoice(ctx: ModuleContext, operation: records.Operation) -> None:
    """Another version is in use: say when what was invoiced no longer adds up to it (R-E20, EM-052).

    shortcut: only the totals are compared; the filed document is not read again for its lines.
    """
    net = await invoiced_net(ctx, operation)
    if net is not None and net != (await agreed_proforma(ctx, operation)).total:
        await _sum(ctx, operation, export_amounts.counted(await _issued(ctx, operation)))


async def _sum(ctx: ModuleContext, operation: records.Operation, counted: list[records.File]) -> None:
    """EM-052; the invoice step is done exactly while the sum is the proforma's."""
    proforma = await agreed_proforma(ctx, operation)
    net = export_amounts.net_of((f.kind, f.doc or "", f.total or Decimal(0)) for f in counted)
    if waiting := invoice.waiting_totals(counted, proforma.total):
        await _unaccept(ctx, operation)
        await _ask_admin(ctx, operation, proforma, waiting)
        return
    right = net == proforma.total
    if right:
        changes = {"invoice_ok_at": ctx.now, "invoice_ok_by": ctx.person}
        await documents.save(ctx.conn, By(ctx.person, ctx.now), operation, changes)
    else:
        await _unaccept(ctx, operation)
    buttons = (
        *await send_button(ctx, operation, "correction"),
        button("correct", ctx.texts["EM-113"], operation.id),
        button("open", ctx.texts["EM-117"], operation.id),
    )
    values = {
        "sum": money(net, proforma.currency),
        "total": money(proforma.total, proforma.currency),
        "verdict": ctx.texts["EM-521" if right else "EM-522"],
    }
    await ctx.reply("EM-052", record=operation.number, buttons=buttons, **values)


async def _ask_admin(
    ctx: ModuleContext, operation: records.Operation, proforma: Proforma, waiting: list[records.File]
) -> None:
    """EM-068: the sum matches, but rests on totals the admin has not confirmed (R-E25)."""
    typed = "\n".join(
        f"{ctx.texts['EM-165' if f.kind == _NOTE else 'EM-164']} {f.doc or ''}: "
        f"{money(f.total or Decimal(0), proforma.currency)}"
        for f in waiting
    )
    buttons: tuple[Button, ...] = (button("open", ctx.texts["EM-117"], operation.id),)
    if rights.allowed(ctx.areas, "accept"):
        newest = (await _issued(ctx, operation))[-1].id
        confirm = button("totalsok", ctx.texts["EM-535"], f"{operation.id}_{newest}")
        buttons = (confirm, *buttons)
    total = money(proforma.total, proforma.currency)
    await ctx.reply("EM-068", record=operation.number, buttons=buttons, typed=typed, total=total)


@screen("totals")
async def _totals(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """ "Confirmar importes" on the card: shows what is to be confirmed."""
    if (operation := await workable(ctx, arg)) is None or await waits(ctx, operation, INVOICING):
        return
    proforma = await agreed_proforma(ctx, operation)
    if not (waiting := invoice.waiting_totals(await _issued(ctx, operation), proforma.total)):
        await card(ctx, seams, operation.id)
        return
    await _ask_admin(ctx, operation, proforma, waiting)


@screen("totalsok")
async def _totals_stand(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """The admin's confirmation, while no other file was filed since (R-E2, R-E25)."""
    operation_arg, _, file_arg = arg.partition("_")
    if (operation := await workable(ctx, operation_arg)) is None or await waits(ctx, operation, INVOICING):
        return
    filed = await _issued(ctx, operation)
    pending = (await documents.get(ctx.conn, operation.id)).invoice_ok_at is None
    current = bool(filed) and str(filed[-1].id) == file_arg and pending
    proforma = await agreed_proforma(ctx, operation)
    waiting = invoice.waiting_totals(filed, proforma.total)
    if not current or not waiting or not rights.allowed(ctx.areas, "accept"):
        await card(ctx, seams, operation.id)
        return
    shown = [f.id for f in waiting]
    await records.confirm_totals(ctx.conn, By(ctx.person, ctx.now), operation, shown)
    await _sum(ctx, operation, export_amounts.counted(await _issued(ctx, operation)))


@screen("correct")
async def _correct(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """ "Corregir factura": it is done in SOL, then the credit note is sent."""
    if (operation := await workable(ctx, arg)) is None or await waits(ctx, operation, INVOICING):
        return
    await ctx.set_focus(FILE_STEP, {"operation": operation.id, "kind": _NOTE})
    buttons = (
        *await issue_button(ctx, seams, operation, "credit_note"),
        back_button(ctx.texts, operation.id),
    )
    await ctx.reply("EM-050", record=operation.number, buttons=buttons)


async def _noted_credit(
    ctx: ModuleContext, _seams: Seams, operation: records.Operation, upload: Upload
) -> None:
    """A credit note: the invoice no longer stands until the sum says so."""
    doc, total = invoice.number_read(upload.read), invoice.total_read(upload.read)
    await records.set_read(ctx.conn, By(ctx.person, ctx.now), upload.file.id, doc, total)
    await _unaccept(ctx, operation)
    await _settle(ctx, operation)


FILED[_NOTE] = _noted_credit


@screen("newinvoice")
async def _new_invoice(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, arg: str) -> None:
    if (operation := await workable(ctx, arg)) is not None:
        await ask_file(ctx, operation, "invoice")


@screen("nonew")
async def _no_new_invoice(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, arg: str) -> None:
    if (operation := await workable(ctx, arg)) is not None:
        await _settle(ctx, operation, answered=True)


@step("correction")
async def _typed(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, text: str) -> None:
    """The number or total a document did not give (EM-065, EM-067)."""
    state = ctx.focus.state if ctx.focus is not None else {}
    if (operation := await workable(ctx, str(state.get("operation", "")))) is None:
        await ctx.close_focus()
        return
    counted = export_amounts.counted(await _issued(ctx, operation))  # the list _settle asked from
    asked = next((f for f in counted if str(f.id) == str(state.get("file"))), None)
    if asked is None or (asked.doc if state.get("field") == "doc" else asked.total) is not None:
        await ctx.close_focus()  # that file was replaced, dropped from the sum or read since the question
        await card(ctx, seams, operation.id)
        return
    doc, total = None, None
    if state.get("field") == "doc":
        doc = checks.doc_number(text)
    else:
        total = invoice.typed_total(text)
    if doc is None and total is None:
        hint = ctx.texts["EM-065" if state.get("field") == "doc" else "EM-067"]
        await ctx.reply(
            "EM-066",
            record=operation.number,
            hint=hint,
            buttons=(back_button(ctx.texts, operation.id),),
        )
        return
    unconfirmed = not rights.allowed(ctx.areas, "accept")  # a typed number changes the sum too
    await records.set_read(
        ctx.conn, By(ctx.person, ctx.now), int(state["file"]), doc, total, unconfirmed=unconfirmed
    )
    await _settle(ctx, operation)


@step("invoice_doc")
async def _typed_doc(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, text: str) -> None:
    state = ctx.focus.state if ctx.focus is not None else {}
    if (operation := await workable(ctx, str(state.get("operation", "")))) is None:
        await ctx.close_focus()
        return
    filed = await _issued(ctx, operation)
    noted = await documents.get(ctx.conn, operation.id)
    if not filed or str(filed[-1].id) != str(state["file"]) or noted.invoice_ok_at is None:
        await ctx.close_focus()  # that invoice was replaced since the question
        await card(ctx, seams, operation.id)
        return
    if (doc := checks.doc_number(text)) is None:
        await ctx.reply(
            "EM-066",
            record=operation.number,
            hint=ctx.texts["EM-065"],
            buttons=(back_button(ctx.texts, operation.id),),
        )
        return
    unconfirmed = not rights.allowed(ctx.areas, "accept")  # like a typed total (question 46)
    await records.set_read(
        ctx.conn, By(ctx.person, ctx.now), int(state["file"]), doc, None, unconfirmed=unconfirmed
    )
    if unconfirmed:
        await _unaccept(ctx, operation)  # even when _settle asks about an earlier file first
        await _settle(ctx, operation)  # the admin confirms it, and the invoice step waits until then
        return
    await _accepted(ctx, operation, doc)
