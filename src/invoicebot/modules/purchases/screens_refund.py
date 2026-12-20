""" "Llegó devolución": money the supplier returned (R-Q70).

The account and the proof are asked as when paying (``screens_pay``); this module says what differs.
"""

from __future__ import annotations

from decimal import Decimal

from invoicebot.channels.base import InboundMessage
from invoicebot.kernel.amounts import money
from invoicebot.kernel.registry import ModuleContext
from invoicebot.modules.expenses import api as expenses_api
from invoicebot.modules.purchases import money as purchase_money
from invoicebot.modules.purchases import payments, records, screens_pay
from invoicebot.modules.purchases.screens import Seams, back_row, button, screen, supplier_name

_KIND = "refund"


async def _returnable(ctx: ModuleContext, request: records.Request) -> Decimal:
    """What may still come back, whatever the request's state: a cancelled one is returned too."""
    if request.expense_id is None:
        return Decimal(0)
    paid, refunded, _noted = await records.moved(ctx.conn, request.id)
    return purchase_money.returnable(paid, refunded)


async def _ask_amount(ctx: ModuleContext, request: records.Request) -> None:
    await ctx.reply(
        "CP-068",
        record=await screens_pay.record_of(ctx, request),
        buttons=(back_row(ctx),),
        supplier=await supplier_name(ctx, request.supplier_id),
        currency=request.currency,
    )


async def _save(
    ctx: ModuleContext, seams: Seams, _msg: InboundMessage, request: records.Request, paid: payments.Paid
) -> None:
    if (said := await screens_pay.written(ctx, seams, request, paid, payments.refund)) is None:
        return
    buttons = (
        expenses_api.open_expense(said.expense_id, ctx.texts["CP-141"]),
        button("card", ctx.texts["CP-149"], request.id),
    )
    await ctx.reply(
        "CP-070",
        record=await screens_pay.record_of(ctx, request),
        buttons=buttons,
        amount=money(paid.amount, request.currency),
        account=paid.account.name,
        row=said.row,
    )


screens_pay.FLOWS[_KIND] = screens_pay.MoneyFlow(
    limit=_returnable, ask_amount=_ask_amount, account_text="CP-069", save=_save, capped=True
)


@screen("refund")
async def _start(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    """From CP-046 or the card; nothing is saved before the proof."""
    await screens_pay.start(ctx, seams, msg, arg, _KIND)
