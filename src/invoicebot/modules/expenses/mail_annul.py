"""Annul an expense a receipt from abroad registered by itself, money and all (R-G81).

"Anular" and "Corregir" use it. An ordinary expense with a payment cannot be cancelled (R-G12); this one was
registered with no tap and paid, so taking it back must leave the book honest: a payment whose row the
sheet never got is taken away with its row; a payment already on the sheet is reversed by a refund of the
same amount on the day of the annulment, so the book shows the charge and its reversal. Drive files stay
where they are (R-G10). All of it is one transaction.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

from psycopg import AsyncConnection

from invoicebot.modules.expenses import expenses
from invoicebot.modules.expenses.audit import audit_change
from invoicebot.modules.expenses.changes import ExpenseMoved
from invoicebot.modules.expenses.mail_auto import AUTO_ACTOR
from invoicebot.modules.expenses.records import Expense, ExpensesEnv, NewPayment
from invoicebot.modules.expenses.settings import account_of

type Conn = AsyncConnection[Any]


class CannotAnnul(ValueError):
    """The expense cannot be annulled as it is: it is not an automatic one, or a payment's account is gone."""


async def annul(
    conn: Conn, env: ExpensesEnv, expense_id: int, *, actor: str, now: datetime, today: date
) -> Expense:
    """Cancel the automatic expense and take its money back out of the book; return it as it was.

    Raises:
        ExpenseMoved: it is already cancelled.
        CannotAnnul: it was not registered by itself, or the account of a payment is no longer usable.
    """
    await expenses.lock_for_naming(conn, expense_id)
    expense = await expenses.get(conn, expense_id)
    if expense is None or expense.state == "cancelled":
        raise ExpenseMoved(f"expense {expense_id} is cancelled or gone")
    if expense.created_by != AUTO_ACTOR:
        raise CannotAnnul(f"expense {expense.number} was not registered by itself")
    rows = {row.payment_id: row for row in await expenses.book_rows(conn, expense_id)}
    reversals: list[NewPayment] = []
    for payment in await expenses.payments(conn, expense_id):
        if payment.direction != "out":
            continue
        row = rows.get(payment.id)
        if row is not None and row.state == "pending" and row.sheet_row is None:
            # The sheet never got it: nothing to reverse.
            await conn.execute("DELETE FROM expenses_book_rows WHERE id = %s", (row.id,))
            await conn.execute("DELETE FROM expenses_payments WHERE id = %s", (payment.id,))
            continue
        try:
            account = account_of(env.settings, payment.account_code, payment.currency)  # type: ignore[arg-type]  # a stored code
        except ValueError as err:
            raise CannotAnnul(f"the account of expense {expense.number} is no longer in use") from err
        reversals.append(NewPayment(payment.amount, payment.currency, today, account, None, direction="in"))
    for reversal in reversals:
        await expenses.record_payment(conn, expense, reversal, actor=actor, now=now)
    await conn.execute(
        "UPDATE expenses_expenses SET state = 'cancelled', cancelled_at = %s WHERE id = %s", (now, expense_id)
    )
    detail = {"reversed": len(reversals), "by_registration": True}
    await audit_change(conn, now, actor, "cancelled", expense.number, detail)
    return expense
