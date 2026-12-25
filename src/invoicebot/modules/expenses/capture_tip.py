"""The tip offered on an expense paid above its invoice (R-G66)."""

from __future__ import annotations

from typing import Any

from psycopg import AsyncConnection

from invoicebot.kernel.registry import TaskContext
from invoicebot.modules.expenses import changes, expenses, names, screens
from invoicebot.modules.expenses.texts_es import PIECES

Conn = AsyncConnection[Any]

_OFFER = "GA-643"
_CENTS_PER_UNIT = 100


async def offer(task: TaskContext, conn: Conn, expense_id: int, person: str) -> None:
    """Send ``person`` GA-643 with "Es propina" when the expense is paid above its invoice (R-G66).

    Nothing is sent for an expense that is not, or that may not take a tip (``changes.paid_over``).
    The button holds the expense and the amount in cents, so a tap on an old text is told apart.
    """
    expense = await expenses.get(conn, expense_id)
    if expense is None:
        return
    over = await changes.paid_over(conn, expense)
    total, currency = expense.invoice_total, expense.invoice_currency
    # ``paid_over`` gives None without a total or a currency; the type checker is told so.
    if over is None or total is None or currency is None:
        return
    await task.notify(
        conn,
        person,
        _OFFER,
        buttons=(
            screens.button(
                "captip",
                task.texts[PIECES["capture_is_tip"]],
                f"{expense_id}_{int(over * _CENTS_PER_UNIT)}",
            ),
        ),
        number=expense.number,
        kind=expense.invoice_kind,
        doc=expense.invoice_doc,
        paid=names.money(total + over, currency),
        total=names.money(total, currency),
        over=names.money(over, currency),
    )
