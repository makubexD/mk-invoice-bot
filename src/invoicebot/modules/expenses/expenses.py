"""Opens an expense with its per-month number and rows, and reads it back (R-G8, R-G11, R-G25)."""

from __future__ import annotations

import dataclasses
from datetime import datetime
from decimal import Decimal
from typing import Any

from psycopg import AsyncConnection
from psycopg.rows import class_row

from invoicebot.modules.expenses import names
from invoicebot.modules.expenses.audit import audit_change
from invoicebot.modules.expenses.records import (
    BookRow,
    Document,
    Expense,
    NewDocument,
    NewExpense,
    NewPayment,
    Payment,
)

Conn = AsyncConnection[Any]

_PROOF_KIND = "payment_proof"
#: What a read into ``Expense`` selects from ``expenses_expenses e``: its columns and its tip (R-G59, E-D844).
EXPENSE_COLUMNS = "e.*, (SELECT t.tip FROM expenses_tips t WHERE t.expense_id = e.id) AS tip"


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
    folder = names.folder_name(nn, new.short_name, new.folder_label)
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
        expense = _returned(await cur.fetchone())
    tip = new.payment.tip if new.payment is not None else None
    if tip is None:
        return expense
    await insert_tip(conn, expense.id, tip)
    return dataclasses.replace(expense, tip=tip)


async def insert_tip(conn: Conn, expense_id: int, tip: Decimal) -> None:
    """Store the confirmed tip of an expense that has none (R-G59, E-D844)."""
    await conn.execute("INSERT INTO expenses_tips (expense_id, tip) VALUES (%s, %s)", (expense_id, tip))


async def insert_document(conn: Conn, new: NewDocument, *, actor: str, now: datetime) -> Document:
    """Insert one document row and return it."""
    async with conn.cursor(row_factory=class_row(Document)) as cur:
        await cur.execute(
            "INSERT INTO expenses_documents (expense_id, kind, expected, label, file_id, file_name, "
            "created_by, created_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s) RETURNING *",
            (new.expense_id, new.kind, new.expected, new.label, new.file_id, new.file_name, actor, now),
        )
        return _returned(await cur.fetchone())


#: The book's money columns, in the sheet's order.
_MONEY_COLUMNS = ("in_pen", "out_pen", "in_usd", "out_usd")


async def _insert_book_row(conn: Conn, expense: Expense, payment: Payment, sheet_code: str) -> None:
    column = f"{payment.direction}_{payment.currency.lower()}"
    amounts = [payment.amount if name == column else None for name in _MONEY_COLUMNS]
    await conn.execute(
        "INSERT INTO expenses_book_rows (origin, idem_key, sheet_code, row_date, date_text, concept, "
        "in_pen, out_pen, in_usd, out_usd, state, expense_id, payment_id) "
        "VALUES ('bot', %s, %s, %s, %s, %s, %s, %s, %s, %s, 'pending', %s, %s)",
        (
            f"pay:{payment.id}",
            sheet_code,
            payment.paid_on,
            names.date_text(payment.paid_on),
            names.concept(expense.folder_name, expense.invoice_state, expense.invoice_doc, expense.tip),
            *amounts,
            expense.id,
            payment.id,
        ),
    )


async def lock_for_naming(conn: Conn, expense_id: int) -> None:
    """Hold the expense until commit: two files at once never take one name (R-G10), and no change
    writes over another it did not see (R-G8, R-G14)."""
    await conn.execute("SELECT 1 FROM expenses_expenses WHERE id = %s FOR UPDATE", (expense_id,))


async def record_payment(
    conn: Conn, expense: Expense, new: NewPayment, *, actor: str, now: datetime
) -> Payment:
    """Write a payment, its proof document, its pending book row and its audit row (R-G11, R-G25).

    The proof is named after its place among the expense's proofs of its direction, filed or not,
    ``Pago_02.jpg``; a refund's is ``Devolucion_01.jpg`` (R-Q16).
    """
    if new.currency != new.account.currency:
        raise ValueError(f"a {new.currency} payment cannot go on account {new.account.code}")
    if not new.account.active:
        raise ValueError(f"account {new.account.code} is not active")
    proof_id = None
    if new.proof_ext is not None:
        await lock_for_naming(conn, expense.id)
        cur = await conn.execute(
            "SELECT COUNT(*) FROM expenses_documents WHERE expense_id = %s AND kind = %s "
            "AND starts_with(file_name, %s)",
            (expense.id, _PROOF_KIND, names.PROOF_PREFIXES[new.direction]),
        )
        place = int(_returned(await cur.fetchone())[0]) + 1
        file_name = names.proof_file_name(place, new.proof_ext, new.direction)
        proof = NewDocument(expense.id, _PROOF_KIND, expected=False, file_name=file_name)
        proof_id = (await insert_document(conn, proof, actor=actor, now=now)).id
    async with conn.cursor(row_factory=class_row(Payment)) as cur:
        await cur.execute(
            "INSERT INTO expenses_payments (expense_id, account_code, paid_on, amount, currency, "
            "proof_document_id, created_by, created_at, direction) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING *",
            (
                expense.id,
                new.account.code,
                new.paid_on,
                new.amount,
                new.currency,
                proof_id,
                actor,
                now,
                new.direction,
            ),
        )
        payment = _returned(await cur.fetchone())
    await _insert_book_row(conn, expense, payment, new.account.sheet_code)
    detail = {
        "amount": str(new.amount),
        "currency": new.currency,
        "paid_on": new.paid_on.isoformat(),
        "account": new.account.code,
    }
    action = "refund_added" if new.direction == "in" else "payment_added"
    await audit_change(conn, now, actor, action, expense.number, detail)
    return payment


async def open_expense(conn: Conn, new: NewExpense, *, actor: str, now: datetime) -> Expense:
    """Open an expense with the next number of its month, in the caller's transaction (R-G8, R-G11, R-G25).

    A second opener of the same month waits for the first one's commit. With a payment, the payment,
    its proof document and its pending book row are written too; without one, none of them (R-G4).
    """
    nn = await _next_nn(conn, new)
    expense = await _insert_expense(conn, new, nn, actor, now)
    if new.invoice_expected:
        await insert_document(conn, NewDocument(expense.id, "invoice", expected=True), actor=actor, now=now)
    fields = {
        "number": expense.number,
        "party_id": expense.party_id,
        "category_id": expense.category_id,
        "invoice_state": expense.invoice_state,
    }
    await audit_change(conn, now, actor, "expense_opened", expense.number, {"fields": fields})
    if new.payment is not None:
        await record_payment(conn, expense, new.payment, actor=actor, now=now)
    return expense


async def get(conn: Conn, expense_id: int) -> Expense | None:
    """Return the expense with this id."""
    async with conn.cursor(row_factory=class_row(Expense)) as cur:
        await cur.execute(
            f"SELECT {EXPENSE_COLUMNS} FROM expenses_expenses e WHERE e.id = %s",  # noqa: S608  # nosec B608  # fixed text above
            (expense_id,),
        )
        return await cur.fetchone()


async def by_number(conn: Conn, year: int, month: int, nn: int) -> Expense | None:
    """Return the expense of this month with this number."""
    async with conn.cursor(row_factory=class_row(Expense)) as cur:
        await cur.execute(
            f"SELECT {EXPENSE_COLUMNS} FROM expenses_expenses e "  # noqa: S608  # nosec B608  # fixed text above
            "WHERE e.year = %s AND e.month = %s AND e.nn = %s",
            (year, month, nn),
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


async def existing_document_ids(conn: Conn, ids: list[int]) -> set[int]:
    """Return which of these ids are document rows."""
    cur = await conn.execute("SELECT id FROM expenses_documents WHERE id = ANY(%s)", (ids,))
    return {row[0] for row in await cur.fetchall()}


async def book_rows(conn: Conn, expense_id: int) -> list[BookRow]:
    """Return an expense's book rows, oldest first."""
    async with conn.cursor(row_factory=class_row(BookRow)) as cur:
        await cur.execute("SELECT * FROM expenses_book_rows WHERE expense_id = %s ORDER BY id", (expense_id,))
        return await cur.fetchall()
