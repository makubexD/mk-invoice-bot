"""Opens an expense with its per-month number and rows, and reads it back (R-G8, R-G11, R-G25)."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from psycopg import AsyncConnection
from psycopg.rows import class_row

from invoicebot.modules.expenses import names
from invoicebot.modules.expenses.audit import audit_change
from invoicebot.modules.expenses.records import (
    BookRow,
    Document,
    Expense,
    NewExpense,
    NewPayment,
    Payment,
)

Conn = AsyncConnection[Any]

_PROOF_KIND = "payment_proof"


def _returned[T](row: T | None) -> T:
    """Return the row of an INSERT ... RETURNING, which always gives one."""
    if row is None:
        raise RuntimeError("INSERT ... RETURNING gave no row")
    return row


async def _next_nn(conn: Conn, new: NewExpense) -> int:
    """Lock the month and return its next number, above every number in use (R-G8)."""
    await conn.execute(
        "INSERT INTO expenses_months (year, month) VALUES (%s, %s) ON CONFLICT DO NOTHING",
        (new.year, new.month),
    )
    cur = await conn.execute(
        "SELECT last_nn, "
        "(SELECT COALESCE(MAX(nn), 0) FROM expenses_expenses WHERE year = %s AND month = %s) "
        "FROM expenses_months WHERE year = %s AND month = %s FOR UPDATE",
        (new.year, new.month, new.year, new.month),
    )
    row = _returned(await cur.fetchone())
    nn = max(int(row[0]), int(row[1]), max(new.folder_nns, default=0)) + 1
    await conn.execute(
        "UPDATE expenses_months SET last_nn = %s WHERE year = %s AND month = %s", (nn, new.year, new.month)
    )
    return nn


async def _insert_expense(conn: Conn, new: NewExpense, nn: int, actor: str, now: datetime) -> Expense:
    folder = names.folder_name(nn, new.short_name)
    async with conn.cursor(row_factory=class_row(Expense)) as cur:
        await cur.execute(
            "INSERT INTO expenses_expenses (number, year, month, nn, party_id, category_id, folder_name, "
            "invoice_state, created_by, created_at) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING *",
            (
                names.number_text(new.year, new.month, nn),
                new.year,
                new.month,
                nn,
                new.party_id,
                new.category_id,
                folder,
                "missing" if new.invoice_expected else "not_applicable",
                actor,
                now,
            ),
        )
        return _returned(await cur.fetchone())


async def _insert_document(
    conn: Conn, expense: Expense, kind: str, *, expected: bool, file_name: str | None, now: datetime
) -> int:
    cur = await conn.execute(
        "INSERT INTO expenses_documents (expense_id, kind, expected, file_name, created_by, created_at) "
        "VALUES (%s, %s, %s, %s, %s, %s) RETURNING id",
        (expense.id, kind, expected, file_name, expense.created_by, now),
    )
    return int(_returned(await cur.fetchone())[0])


async def _insert_payment(conn: Conn, expense: Expense, payment: NewPayment, now: datetime) -> int:
    proof_id = None
    if payment.proof_ext is not None:
        proof_id = await _insert_document(
            conn,
            expense,
            _PROOF_KIND,
            expected=False,
            file_name=names.proof_file_name(1, payment.proof_ext),
            now=now,
        )
    cur = await conn.execute(
        "INSERT INTO expenses_payments (expense_id, account_code, paid_on, amount, currency, "
        "proof_document_id, created_by, created_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s) RETURNING id",
        (
            expense.id,
            payment.account.code,
            payment.paid_on,
            payment.amount,
            payment.currency,
            proof_id,
            expense.created_by,
            now,
        ),
    )
    return int(_returned(await cur.fetchone())[0])


async def _insert_book_row(conn: Conn, expense: Expense, payment: NewPayment, payment_id: int) -> None:
    state: names.InvoiceState = "missing" if expense.invoice_state == "missing" else "not_applicable"
    amounts = (payment.amount, None) if payment.currency == "PEN" else (None, payment.amount)
    await conn.execute(
        "INSERT INTO expenses_book_rows (origin, idem_key, sheet_code, row_date, date_text, concept, "
        "out_pen, out_usd, state, expense_id, payment_id) "
        "VALUES ('bot', %s, %s, %s, %s, %s, %s, %s, 'pending', %s, %s)",
        (
            f"pay:{payment_id}",
            payment.account.sheet_code,
            payment.paid_on,
            names.date_text(payment.paid_on),
            names.concept(expense.folder_name, state, None),
            *amounts,
            expense.id,
            payment_id,
        ),
    )


async def open_expense(conn: Conn, new: NewExpense, *, actor: str, now: datetime) -> Expense:
    """Open an expense with the next number of its month, in the caller's transaction (R-G8, R-G11, R-G25).

    A second opener of the same month waits for the first one's commit. With a payment, the payment,
    its proof document and its pending book row are written too; without one, none of them (R-G4).
    """
    nn = await _next_nn(conn, new)
    expense = await _insert_expense(conn, new, nn, actor, now)
    if new.invoice_expected:
        await _insert_document(conn, expense, "invoice", expected=True, file_name=None, now=now)
    fields = {
        "number": expense.number,
        "party_id": expense.party_id,
        "category_id": expense.category_id,
        "invoice_state": expense.invoice_state,
    }
    await audit_change(conn, now, actor, "expense_opened", expense.number, {"fields": fields})
    if new.payment is not None:
        payment_id = await _insert_payment(conn, expense, new.payment, now)
        await _insert_book_row(conn, expense, new.payment, payment_id)
        detail = {
            "amount": str(new.payment.amount),
            "currency": new.payment.currency,
            "paid_on": new.payment.paid_on.isoformat(),
            "account": new.payment.account.code,
        }
        await audit_change(conn, now, actor, "payment_added", expense.number, detail)
    return expense


async def get(conn: Conn, expense_id: int) -> Expense | None:
    """Return the expense with this id."""
    async with conn.cursor(row_factory=class_row(Expense)) as cur:
        await cur.execute("SELECT * FROM expenses_expenses WHERE id = %s", (expense_id,))
        return await cur.fetchone()


async def by_number(conn: Conn, year: int, month: int, nn: int) -> Expense | None:
    """Return the expense of this month with this number."""
    async with conn.cursor(row_factory=class_row(Expense)) as cur:
        await cur.execute(
            "SELECT * FROM expenses_expenses WHERE year = %s AND month = %s AND nn = %s", (year, month, nn)
        )
        return await cur.fetchone()


async def payments(conn: Conn, expense_id: int) -> list[Payment]:
    """Return an expense's payments, oldest first."""
    async with conn.cursor(row_factory=class_row(Payment)) as cur:
        await cur.execute("SELECT * FROM expenses_payments WHERE expense_id = %s ORDER BY id", (expense_id,))
        return await cur.fetchall()


async def documents(conn: Conn, expense_id: int) -> list[Document]:
    """Return an expense's documents, oldest first."""
    async with conn.cursor(row_factory=class_row(Document)) as cur:
        await cur.execute("SELECT * FROM expenses_documents WHERE expense_id = %s ORDER BY id", (expense_id,))
        return await cur.fetchall()


async def book_rows(conn: Conn, expense_id: int) -> list[BookRow]:
    """Return an expense's book rows, oldest first."""
    async with conn.cursor(row_factory=class_row(BookRow)) as cur:
        await cur.execute("SELECT * FROM expenses_book_rows WHERE expense_id = %s ORDER BY id", (expense_id,))
        return await cur.fetchall()
