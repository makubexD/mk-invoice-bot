""" "Factura": the data to type in SOL, the check of the issued invoice and "Está bien" (R-E24).

The line labels are copied into SOL, so they are not editable texts.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from invoicebot.channels.base import Button, InboundMessage
from invoicebot.kernel.amounts import money, plain
from invoicebot.kernel.registry import ModuleContext
from invoicebot.modules.catalog import api as catalog_api
from invoicebot.modules.exports import checks, documents, invoice, records, rights
from invoicebot.modules.exports.audit import By
from invoicebot.modules.exports.screens import FILED, Seams, Upload, button, screen, step
from invoicebot.modules.exports.screens_card import card
from invoicebot.modules.exports.screens_place import workable
from invoicebot.modules.sales import api as sales_api

#: The lines EM-047 holds; the rest follow in a message without buttons.
_SHOWN_LINES = 9
_LINES_PER_MESSAGE = 20


@dataclass(frozen=True, slots=True)
class _Proforma:
    """The agreed version and its customer, as the invoice must repeat them."""

    version: int
    currency: str
    total: Decimal
    lines: list[sales_api.SaleLine]
    name: str
    tax_id: str | None
    address: str | None

    def wanted(self) -> invoice.Wanted:
        lines = tuple(
            invoice.Line(
                line.quantity,
                None if line.price is None else sales_api.line_amount(line.quantity, line.price),
            )
            for line in self.lines
        )
        return invoice.Wanted(self.tax_id, self.currency, self.total, lines)


async def _proforma(ctx: ModuleContext, operation: records.Operation) -> _Proforma:
    sale = await sales_api.sale(ctx.conn, operation.quote_id)
    customer = await catalog_api.get_customer(ctx.conn, ctx.areas, operation.customer_id)
    if sale is None or customer is None:
        raise RuntimeError("an operation without its quotation or customer")
    version = sale.agreed_version or sale.current_version
    versions = await sales_api.sale_versions(ctx.conn, sale.id)
    return _Proforma(
        version=version,
        currency=sale.currency,
        total=next(v.total for v in versions if v.version == version),
        lines=await sales_api.sale_lines(ctx.conn, sale.id, version),
        name=customer.legal_name or customer.short_name,
        tax_id=customer.tax_id or customer.ruc,
        address=customer.address,
    )


def _described(proforma: _Proforma, position: int) -> str:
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
    proforma = await _proforma(ctx, operation)
    settings = seams.settings.current
    lines = [_described(proforma, position) for position in range(len(proforma.lines))]
    cases = plain(sum((line.quantity for line in proforma.lines), Decimal(0)))
    text = [
        f"Cliente: {proforma.name}",
        f"Identificación: {proforma.tax_id or '—'}",
        f"Dirección: {proforma.address or '—'}",
        f"Moneda: {proforma.currency}",
        *lines[:_SHOWN_LINES],
        f"Total: {money(proforma.total, proforma.currency)} · IGV 0.00",
        f"Observación: {cases} CAJAS -- {settings.incoterm} {settings.loading_port}",
        f"Forma de pago: {settings.payment_terms}",
    ]
    upload = (button("kind", ctx.texts["EM-133"], f"{operation.id}_invoice"),)
    await ctx.reply("EM-047", record=operation.number, buttons=upload, invoice="\n".join(text))
    for start in range(_SHOWN_LINES, len(lines), _LINES_PER_MESSAGE):
        rest = "\n".join(lines[start : start + _LINES_PER_MESSAGE])
        await ctx.reply("EM-534", record=operation.number, lines=rest)


def _report(ctx: ModuleContext, proforma: _Proforma, result: invoice.Result) -> str:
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
        await ctx.reply("EM-065", record=operation.number)
        return
    await _accepted(ctx, operation, doc)


async def _accepted(ctx: ModuleContext, operation: records.Operation, doc: str) -> None:
    await ctx.close_focus()
    version = (await _proforma(ctx, operation)).version
    back = (button("open", ctx.texts["EM-117"], operation.id),)
    await ctx.reply("EM-048", record=operation.number, buttons=back, doc=doc, version=version)


async def _filed(ctx: ModuleContext, _seams: Seams, operation: records.Operation, upload: Upload) -> None:
    """A new invoice replaces what an earlier one was found to be."""
    proforma = await _proforma(ctx, operation)
    result = invoice.check(upload.read, proforma.wanted())
    doc = invoice.number_read(upload.read)
    await records.set_read(ctx.conn, upload.file.id, doc, invoice.total_read(upload.read))
    if result.ok:
        await _accept(ctx, operation, upload.file.id, doc)
        return
    changes = {"invoice_ok_at": None, "invoice_ok_by": None}
    await documents.save(ctx.conn, By(ctx.person, ctx.now), operation, changes)
    buttons: tuple[Button, ...] = (
        button("kind", ctx.texts["EM-165"], f"{operation.id}_credit_note"),
        button("kind", ctx.texts["EM-135"], f"{operation.id}_invoice"),
    )
    if rights.allowed(ctx.areas, "accept"):
        stands = button("invoiceok", ctx.texts["EM-136"], f"{operation.id}_{upload.file.id}")
        buttons = (*buttons, stands)
    values = {"doc": doc or ctx.texts["EM-164"], "checks": _report(ctx, proforma, result)}
    await ctx.reply("EM-049", record=operation.number, buttons=buttons, **values)


FILED["invoice"] = _filed


@screen("invoiceok")
async def _stands(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """ "Está bien", the admin's, for the newest invoice only (R-E2, R-E24)."""
    operation_id, _, file_id = arg.partition("_")
    if (operation := await workable(ctx, operation_id)) is None:
        return
    filed = [f for f in await records.files_of(ctx.conn, operation.id) if f.kind == "invoice"]
    noted = await documents.get(ctx.conn, operation.id)
    newest = filed[-1] if filed else None
    current = newest is not None and str(newest.id) == file_id and noted.invoice_ok_at is None
    if newest is None or not current or not rights.allowed(ctx.areas, "accept"):
        await card(ctx, seams, operation.id)
        return
    await _accept(ctx, operation, newest.id, newest.doc)


@step("invoice_doc")
async def _typed_doc(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, text: str) -> None:
    state = ctx.focus.state if ctx.focus is not None else {}
    if (operation := await workable(ctx, str(state.get("operation", "")))) is None:
        await ctx.close_focus()
        return
    if checks.DOC_NUMBER.fullmatch(doc := text.upper()) is None:
        await ctx.reply("EM-066", record=operation.number, hint=ctx.texts["EM-065"])
        return
    await records.set_read(ctx.conn, int(state["file"]), doc, None)
    await _accepted(ctx, operation, doc)
