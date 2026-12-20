"""The answer to Gastos' question of which container a gasto belongs to (R-W6, E-D460)."""

from __future__ import annotations

from invoicebot.channels.base import InboundMessage
from invoicebot.kernel.button_ids import number_in
from invoicebot.kernel.registry import ModuleContext
from invoicebot.kernel.store import By
from invoicebot.modules.expenses import api, container_question, containers
from invoicebot.modules.expenses.screens import Seams, screen
from invoicebot.modules.expenses.screens_proof import stale


@screen("box")
async def _answered(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    left, _, right = arg.partition("-")
    expense_id, quote_id = number_in(left), number_in(right)
    expense = None
    if expense_id is not None and quote_id is not None:
        expense = await api.get_expense(ctx.conn, ctx.areas, person=ctx.person, expense_id=expense_id)
    if expense is None or quote_id is None:
        await stale(ctx, seams, msg)
        return
    # More than the eight listed: newer ones may have arrived since the question was asked.
    offered = dict(
        await container_question.offered(ctx, seams, expense.category_id, limit=container_question.ANSWERED)
    )
    if not offered or await containers.answered(ctx.conn, expense.number):
        await stale(ctx, seams, msg)
        return
    if quote_id == container_question.NONE:
        await containers.say_none(ctx.conn, expense.number, actor=ctx.person, now=ctx.now)
        await ctx.reply("GA-043", record=expense.number)
        return
    number = offered.get(quote_id)
    goods = await seams.goods(ctx.conn) if seams.goods is not None else ()
    if number is None or not await containers.link(
        ctx.conn, expense.id, quote_id, number, By(ctx.person, ctx.now), skip=goods
    ):
        await stale(ctx, seams, msg)
        return
    await ctx.reply("GA-042", record=expense.number, number=number)
