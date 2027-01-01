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

from invoicebot.modules.bank import api as bank_api
from invoicebot.modules.expenses import expenses
from invoicebot.modules.expenses.audit import audit_change
from invoicebot.modules.expenses.changes import ExpenseMoved
from invoicebot.modules.expenses.mail_auto import AUTO_ACTOR
from invoicebot.modules.expenses.records import BookRow, Expense, ExpensesEnv, NewPayment, Payment
from invoicebot.modules.expenses.settings import account_of

type Conn = AsyncConnection[Any]


class CannotAnnul(ValueError):
    """The expense cannot be annulled as it is; ``reason`` is ``"not_auto"``, ``"bank"`` or ``"account"``.

    ``not_auto``: a person added to it, it was joined, or it was never registered by itself. ``bank``: its
    payment is on a statement line, or its month is closed or matched, so the owner corrects the book by
    hand. ``account``: a payment's account is no longer in use.
    """

    def __init__(self, reason: str, message: str) -> None:
        super().__init__(message)
        self.reason = reason


async def _refusal(conn: Conn, expense: Expense) -> tuple[list[Payment], list[BookRow]]:
    """Return the payments and rows, or raise ``CannotAnnul`` when any of it is not the bot's own."""
    payments = await expenses.payments(conn, expense.id)
    rows = await expenses.book_rows(conn, expense.id)
    if expense.created_by != AUTO_ACTOR or any(payment.created_by != AUTO_ACTOR for payment in payments):
        raise CannotAnnul(
            "not_auto", f"expense {expense.number} was changed by a person or not registered by itself"
        )
    if any(row.origin != "bot" or row.kind != "expense" for row in rows):
        raise CannotAnnul("not_auto", f"expense {expense.number} has a book row the bot did not write")
    cur = await conn.execute(
        "SELECT 1 FROM expenses_joins WHERE kept_id = %s OR closed_id = %s LIMIT 1", (expense.id, expense.id)
    )
    if await cur.fetchone() is not None:
        raise CannotAnnul("not_auto", f"expense {expense.number} was joined with another")
    linked = await bank_api.linked_rows(conn)
    months = await bank_api.closed_months(conn) | await bank_api.matched_months(conn)
    for row in rows:
        day = row.row_date
        account = next((p.account_code for p in payments if p.id == row.payment_id), None)
        if row.id in linked or (day is not None and (account, day.year, day.month) in months):
            raise CannotAnnul("bank", f"expense {expense.number} is in a bank statement")
    return payments, rows


async def annul(
    conn: Conn, env: ExpensesEnv, expense_id: int, *, actor: str, now: datetime, today: date
) -> Expense:
    """Cancel the automatic expense and take its money back out of the book; return it as it was.

    Everything is decided before anything is written, and the writes are one savepoint, so a refusal
    leaves nothing changed.

    Raises:
        ExpenseMoved: it is already cancelled.
        CannotAnnul: a person changed it, it was joined, it is on a statement, or an account is gone.
    """
    await expenses.lock_for_naming(conn, expense_id)
    expense = await expenses.get(conn, expense_id)
    if expense is None or expense.state == "cancelled":
        raise ExpenseMoved(f"expense {expense_id} is cancelled or gone")
    payments, rows = await _refusal(conn, expense)
    by_payment = {row.payment_id: row for row in rows}
    reversed_count = 0
    async with conn.transaction():
        for payment in payments:
            if payment.direction != "out":
                continue
            row = by_payment.get(payment.id)
            if row is not None and await _delete_unplaced(conn, row.id):
                await conn.execute("DELETE FROM expenses_payments WHERE id = %s", (payment.id,))
                continue
            try:
                code, currency = payment.account_code, payment.currency
                account = account_of(env.settings, code, currency)  # type: ignore[arg-type]  # stored values
            except ValueError as err:
                raise CannotAnnul(
                    "account", f"the account of expense {expense.number} is not in use"
                ) from err
            reversal = NewPayment(payment.amount, payment.currency, today, account, None, direction="in")
            await expenses.record_payment(conn, expense, reversal, actor=actor, now=now)
            reversed_count += 1
        await conn.execute(
            "UPDATE expenses_expenses SET state = 'cancelled', cancelled_at = %s WHERE id = %s",
            (now, expense_id),
        )
        detail = {"reversed": reversed_count, "by_registration": True}
        await audit_change(conn, now, actor, "cancelled", expense.number, detail)
    return expense


async def _delete_unplaced(conn: Conn, row_id: int) -> bool:
    """Delete a book row only while it is still pending and has no sheet row; False when it moved on."""
    cur = await conn.execute(
        "DELETE FROM expenses_book_rows"
        " WHERE id = %s AND state = 'pending' AND sheet_row IS NULL RETURNING id",
        (row_id,),
    )
    return await cur.fetchone() is not None
