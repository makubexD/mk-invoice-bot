"""Gastos asks which container a gasto belongs to (R-W6, E-D460).

The question is Gastos' own, so a person with Gastos only answers it. It shows container numbers,
never amounts. Its buttons name the gasto and the container, so no focus is needed.
"""

from __future__ import annotations

from invoicebot.channels.base import InboundMessage
from invoicebot.kernel.button_ids import number_in
from invoicebot.kernel.registry import ModuleContext
from invoicebot.kernel.store import By
from invoicebot.modules.expenses import api, containers
from invoicebot.modules.expenses.records import Expense
from invoicebot.modules.expenses.screens import Seams, button, screen
from invoicebot.modules.expenses.screens_proof import stale
from invoicebot.modules.expenses.texts_es import PIECES

#: The modules without which there is nothing to ask.
_NEEDED = ("results", "sales")
_OFFERED = 8
#: How many a press accepts: the eight listed and up to eight accepted since; older ones are the owner's (E-D726).
_ANSWERED = 2 * _OFFERED
_NONE = 0


async def _offered(
    ctx: ModuleContext, seams: Seams, category_id: int, *, limit: int | None = _OFFERED
) -> list[tuple[int, str]]:
    """The newest ``limit`` containers (None: all) for a gasto of that category; empty when nothing is asked."""
    if seams.containers is None or not all(ctx.module_on(name) for name in _NEEDED):
        return []
    picked = seams.settings.container_categories
    if picked is None:
        picked = tuple(await containers.default_categories(ctx.conn))
    if category_id not in picked:
        return []
    return list(await seams.containers(ctx.conn))[:limit]


async def ask(ctx: ModuleContext, seams: Seams, expense: Expense) -> None:
    """GA-041: one more question after a gasto of a container category."""
    found = await _offered(ctx, seams, expense.category_id)
    if not found:
        return
    rows = [button("box", number, f"{expense.id}-{quote_id}") for quote_id, number in found]
    rows.append(button("box", ctx.texts[PIECES["no_container"]], f"{expense.id}-{_NONE}"))
    await ctx.reply("GA-041", buttons=tuple(rows), record=expense.number)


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
    offered = dict(await _offered(ctx, seams, expense.category_id, limit=_ANSWERED))
    if not offered or await containers.answered(ctx.conn, expense.number):
        await stale(ctx, seams, msg)
        return
    if quote_id == _NONE:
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
