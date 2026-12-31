"""The payment proof asked for once an expense is opened from a capture (R-G69)."""

from __future__ import annotations

from typing import Any

from psycopg import AsyncConnection

from invoicebot.kernel.registry import TaskContext
from invoicebot.modules.expenses import changes, expenses, mail_proof_offer, screens
from invoicebot.modules.expenses.texts_es import PIECES

Conn = AsyncConnection[Any]

OFFER = "GA-664"
PROOF_KIND = "payment_proof"


async def offer(task: TaskContext, conn: Conn, expense_id: int, person: str, *, defer: bool = False) -> None:
    """Send ``person`` GA-664 with "Enviar constancia" when the expense expects its payment proof (R-G69).

    Nothing is sent for an expense that expects none: one paid in cash, or one whose proof was filed
    or dropped since the opening. With ``defer``, an expense that came from a mail waits for the mail to be
    looked at first: the offer is held and ``mail_proof`` sends it when the thread holds no proof (R-G79).
    """
    expense = await expenses.get(conn, expense_id)
    if expense is None:
        return
    expected = changes.waiting(await expenses.documents(conn, expense_id))
    if not any(document.kind == PROOF_KIND for document in expected):
        return
    if defer and await mail_proof_offer.has_thread(conn, expense_id):
        await mail_proof_offer.defer_offer(conn, expense_id, person)
        return
    send_proof = screens.button("capproof", task.texts[PIECES["capture_send_proof"]], str(expense_id))
    await task.notify(conn, person, OFFER, buttons=(send_proof,), number=expense.number)
