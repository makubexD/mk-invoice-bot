"""Filing a supplier's invoice, by whatever way it came: into the expense and on the purchase (R-Q67)."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from invoicebot.kernel.files import InvoiceLine
from invoicebot.kernel.registry import ModuleContext
from invoicebot.modules.expenses import api as expenses_api
from invoicebot.modules.purchases import payments, records
from invoicebot.modules.purchases.audit import By


@dataclass(frozen=True, slots=True)
class Found:
    """An invoice ready to file: its number and total, and the file that is the document."""

    doc: str
    total: Decimal
    currency: str
    data: bytes
    mime: str
    ext: str
    lines: tuple[InvoiceLine, ...] = ()


class AlreadyFiled(Exception):
    """The request, or its expense, holds an invoice already."""


class FiledElsewhere(Exception):
    """The supplier's invoice number is already filed on another expense."""


async def file(
    ctx: ModuleContext, env: expenses_api.ExpensesEnv, request: records.Request, found: Found
) -> expenses_api.PaymentShown:
    """File the invoice in the expense, opened with no payment if there is none (R-Q67, E-D159).

    The caller holds the request's lock and, after the commit, runs ``expenses_api.sync`` on the expense.

    Raises:
        AlreadyFiled: the request, or its expense, holds an invoice already.
        FiledElsewhere: the supplier's invoice number is already on another expense.
        ExpenseCancelled: the request's expense is cancelled.
        ExpensesDenied: this person may not open or change the expense.
        StorageUnavailable: Drive could not be read or written; nothing is recorded.
    """
    if await records.invoice_of(ctx.conn, request.id) is not None:
        raise AlreadyFiled(request.number)
    try:
        async with env.lock, ctx.conn.transaction():
            expense_id = request.expense_id
            if expense_id is None:
                expense_id, _ = await payments.open_expense(ctx, env, request)
            else:
                if (await expenses_api.shown(ctx.conn, expense_id)).cancelled:
                    raise payments.ExpenseCancelled(request.number)
                standing = (await expenses_api.standings(ctx.conn, [expense_id]))[expense_id]
                if not standing.invoice_missing:
                    raise AlreadyFiled(request.number)
            await expenses_api.file_document(
                ctx.conn,
                ctx.areas,
                env,
                person=ctx.person,
                expense_id=expense_id,
                kind="invoice",
                label=None,
                data=found.data,
                ext=found.ext,
                mime=found.mime,
                invoice=("factura", found.doc, found.total, found.currency),
                now=ctx.now,
            )
            stored = records.Invoice(found.doc, found.total, found.currency, found.lines)
            await records.set_invoice(ctx.conn, By(ctx.person, ctx.now), request, stored)
            return await expenses_api.shown(ctx.conn, expense_id)
    except expenses_api.InvoiceAlreadyFiled as error:
        if request.expense_id is None:
            raise FiledElsewhere(found.doc) from error
        standing = (await expenses_api.standings(ctx.conn, [request.expense_id]))[request.expense_id]
        if not standing.invoice_missing:
            raise AlreadyFiled(request.number) from error
        raise FiledElsewhere(found.doc) from error
