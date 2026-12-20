"""Gastos asks which container a gasto belongs to (R-W6, E-D460).

The question is Gastos' own, so a person with Gastos only answers it. It shows container numbers,
never amounts. Its buttons name the gasto and the container, so no focus is needed.
"""

from __future__ import annotations

from invoicebot.kernel.registry import ModuleContext
from invoicebot.modules.expenses import containers
from invoicebot.modules.expenses.records import Expense
from invoicebot.modules.expenses.screens import Seams, button
from invoicebot.modules.expenses.texts_es import PIECES

#: The modules without which there is nothing to ask.
_NEEDED = ("results", "sales")
_OFFERED = 8
#: What a press accepts: the eight listed and eight newer; older ones are the owner's (E-D726).
ANSWERED = 2 * _OFFERED
NONE = 0


async def offered(
    ctx: ModuleContext, seams: Seams, category_id: int, *, limit: int | None = _OFFERED
) -> list[tuple[int, str]]:
    """The newest ``limit`` containers (None: all) for a gasto of that category, or none when not asked."""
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
    found = await offered(ctx, seams, expense.category_id)
    if not found:
        return
    rows = [button("box", number, f"{expense.id}-{quote_id}") for quote_id, number in found]
    rows.append(button("box", ctx.texts[PIECES["no_container"]], f"{expense.id}-{NONE}"))
    rows.append(button("later", ctx.texts[PIECES["later"]]))
    await ctx.reply("GA-041", buttons=tuple(rows), record=expense.number)
