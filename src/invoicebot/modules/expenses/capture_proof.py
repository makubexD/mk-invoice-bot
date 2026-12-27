"""The payment proof asked for once an expense is opened from a capture (R-G69)."""

from __future__ import annotations

from typing import Any

from psycopg import AsyncConnection

from invoicebot.kernel.registry import TaskContext
from invoicebot.modules.expenses import changes, expenses, screens
from invoicebot.modules.expenses.texts_es import PIECES

Conn = AsyncConnection[Any]

_OFFER = "GA-664"
_PROOF_KIND = "payment_proof"


async def offer(task: TaskContext, conn: Conn, expense_id: int, person: str) -> None:
    """Send ``person`` GA-664 with "Enviar constancia" when the expense expects its payment proof (R-G69).

    Nothing is sent for an expense that expects none: one paid in cash, or one whose proof was filed
    or dropped since the opening.
    """
    expense = await expenses.get(conn, expense_id)
    if expense is None:
        return
    expected = changes.waiting(await expenses.documents(conn, expense_id))
    if not any(document.kind == _PROOF_KIND for document in expected):
        return
    send_proof = screens.button("capproof", task.texts[PIECES["capture_send_proof"]], str(expense_id))
    await task.notify(conn, person, _OFFER, buttons=(send_proof,), number=expense.number)
