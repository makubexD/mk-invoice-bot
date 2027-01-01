"""Opens an expense with its per-month number and rows, and reads it back (R-G8, R-G11, R-G25)."""

from __future__ import annotations

import dataclasses
from collections.abc import Collection, Sequence
from datetime import datetime
from decimal import Decimal
from typing import Any

from psycopg import AsyncConnection
from psycopg.rows import class_row

from invoicebot.modules.expenses import names
from invoicebot.modules.expenses.audit import audit_change
from invoicebot.modules.expenses.records import (
    AdoptedExpense,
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


class RowChanged(Exception):
    """A book row is no longer a pending row with no expense (R-G71)."""


class NumberTaken(Exception):
    """The number of a hand folder is already an expense of the month (R-G71, GA-677)."""


class AlreadyFiled(Exception):
    """An adopted expense has a filed document, so it can no longer be undone (R-G71)."""


def _returned[T](row: T | None) -> T:
    """Return the row of an INSERT ... RETURNING, which always gives one."""
    if row is None:
        raise RuntimeError("INSERT ... RETURNING gave no row")
    return row


async def next_nn(conn: Conn, year: int, month: int, folder_nns: Collection[int]) -> int:
    """Lock the month and return its next number, above every number in use (R-G8)."""
    await conn.execute(
        "INSERT INTO expenses_months (year, month) VALUES (%s, %s) ON CONFLICT DO NOTHING",
        (year, month),
    )
    cur = await conn.execute(
        "SELECT last_nn, "
        "(SELECT COALESCE(MAX(nn), 0) FROM expenses_expenses WHERE year = %s AND month = %s AND nn < %s) "
        "FROM expenses_months WHERE year = %s AND month = %s FOR UPDATE",
        (year, month, names.RETIRED_FROM, year, month),
    )
    row = _returned(await cur.fetchone())
    live_folders = (n for n in folder_nns if n < names.RETIRED_FROM)
    nn = max(int(row[0]), int(row[1]), max(live_folders, default=0)) + 1
    await conn.execute(
        "UPDATE expenses_months SET last_nn = %s WHERE year = %s AND month = %s", (nn, year, month)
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


async def joined_into(conn: Conn, expense_id: int) -> int | None:
    """The id of the expense this one was joined into, or None (R-G74)."""
    cur = await conn.execute("SELECT kept_id FROM expenses_joins WHERE closed_id = %s", (expense_id,))
    row = await cur.fetchone()
    return None if row is None else int(row[0])


async def record_join(conn: Conn, closed_id: int, kept_id: int) -> None:
    """Remember that ``closed_id`` was joined into ``kept_id``; a second record fails (R-G74)."""
    await conn.execute(
        "INSERT INTO expenses_joins (closed_id, kept_id) VALUES (%s, %s)", (closed_id, kept_id)
    )


async def lock_for_naming(conn: Conn, expense_id: int) -> None:
    """Hold the expense until commit: two files at once never take one name (R-G10), and no change
    writes over another it did not see (R-G8, R-G14)."""
    await conn.execute("SELECT 1 FROM expenses_expenses WHERE id = %s FOR UPDATE", (expense_id,))


async def record_payment(
    conn: Conn, expense: Expense, new: NewPayment, *, actor: str, now: datetime, book_row: bool = True
) -> Payment:
    """Write a payment, its proof document, its pending book row and its audit row (R-G11, R-G25).

    ``book_row`` is false for a payment whose row is already on the sheet, typed by the owner (R-G71).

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
    if book_row:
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
    nn = await next_nn(conn, new.year, new.month, new.folder_nns)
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


async def _adopt_checks(conn: Conn, rows: Sequence[BookRow], new: AdoptedExpense) -> None:
    """Lock the rows and the number first, so a refusal writes nothing (R-G71)."""
    cur = await conn.execute(
        "SELECT id FROM expenses_book_rows WHERE id = ANY(%s) AND expense_id IS NULL AND state = 'present' "
        "ORDER BY id FOR UPDATE",
        ([row.id for row in rows],),
    )
    if len(await cur.fetchall()) != len(rows):
        raise RowChanged
    if new.nn is not None and await by_number(conn, new.year, new.month, new.nn) is not None:
        raise NumberTaken


async def adopt_hand_rows(
    conn: Conn, rows: Sequence[BookRow], new: AdoptedExpense, *, actor: str, now: datetime
) -> Expense:
    """Open one expense that owns hand-typed book rows: a payment per row, and no new row (R-G71, E-D868).

    The owner rows keep their id, so a bank line linked to one stays linked. A row that is no longer free
    raises ``RowChanged`` and a taken folder number ``NumberTaken``; both leave nothing written.
    """
    async with conn.transaction():
        await _adopt_checks(conn, rows, new)
        nn = new.nn
        if nn is None:
            nn = await next_nn(conn, new.year, new.month, new.folder_nns)
        opened = NewExpense(
            new.year, new.month, new.folder_nns, new.party_id, new.short_name, new.category_id,
            new.invoice_expected, None,
        )  # fmt: skip
        expense = await _insert_expense(conn, opened, nn, actor, now)
        folder = new.folder_name or expense.folder_name
        await conn.execute(
            "UPDATE expenses_expenses SET adopted = true, folder_name = %s, folder_id = %s WHERE id = %s",
            (folder, new.folder_id, expense.id),
        )
        expense = dataclasses.replace(expense, adopted=True, folder_name=folder, folder_id=new.folder_id)
        if new.invoice_expected:
            await insert_document(
                conn, NewDocument(expense.id, "invoice", expected=True), actor=actor, now=now
            )
        for row in rows:
            currency = "PEN" if row.out_pen is not None else "USD"
            amount = row.out_pen if row.out_pen is not None else row.out_usd
            if amount is None or row.row_date is None:  # the caller took adoptable rows only
                raise RowChanged
            payment = NewPayment(amount, currency, row.row_date, new.account, None)
            await record_payment(conn, expense, payment, actor=actor, now=now, book_row=False)
            await conn.execute(
                "UPDATE expenses_book_rows SET expense_id = %s WHERE id = %s", (expense.id, row.id)
            )
        await audit_change(
            conn, now, actor, "expense_adopted", expense.number, {"rows": [row.id for row in rows]}
        )
    return expense


async def unadopt_hand_rows(conn: Conn, expense_id: int, *, actor: str, now: datetime) -> None:
    """Undo an adoption that has no filed document: the expense goes and its rows are free again (R-G71)."""
    async with conn.transaction():
        cur = await conn.execute(
            "SELECT number FROM expenses_expenses WHERE id = %s AND adopted FOR UPDATE", (expense_id,)
        )
        found = await cur.fetchone()
        if found is None:
            raise RowChanged
        cur = await conn.execute(
            "SELECT 1 FROM expenses_documents WHERE expense_id = %s AND file_id IS NOT NULL", (expense_id,)
        )
        if await cur.fetchone() is not None:
            raise AlreadyFiled
        await conn.execute(
            "UPDATE expenses_book_rows SET expense_id = NULL WHERE expense_id = %s", (expense_id,)
        )
        await conn.execute("DELETE FROM expenses_payments WHERE expense_id = %s", (expense_id,))
        await conn.execute("DELETE FROM expenses_documents WHERE expense_id = %s", (expense_id,))
        await conn.execute("DELETE FROM expenses_tips WHERE expense_id = %s", (expense_id,))
        await conn.execute("DELETE FROM expenses_expenses WHERE id = %s", (expense_id,))
        await audit_change(conn, now, actor, "expense_unadopted", str(found[0]), {})


async def is_adopted(conn: Conn, expense_id: int) -> bool:
    """Say whether the expense adopted hand-typed rows (E-D868)."""
    cur = await conn.execute("SELECT adopted FROM expenses_expenses WHERE id = %s", (expense_id,))
    row = await cur.fetchone()
    return bool(row and row[0])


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


async def rows_by_id(conn: Conn, ids: Sequence[int]) -> list[BookRow]:
    """Return the book rows with these ids, oldest first."""
    async with conn.cursor(row_factory=class_row(BookRow)) as cur:
        await cur.execute("SELECT * FROM expenses_book_rows WHERE id = ANY(%s) ORDER BY id", (list(ids),))
        return await cur.fetchall()


async def hand_search(conn: Conn, text: str) -> list[BookRow]:
    """Return the present, unlinked owner rows whose concept holds ``text``, newest first (R-G70).

    The caller keeps the ones ``hand_rows.adoptable`` accepts with a document allowed.
    """
    like = "%" + text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
    async with conn.cursor(row_factory=class_row(BookRow)) as cur:
        await cur.execute(
            "SELECT * FROM expenses_book_rows WHERE origin IN ('owner', 'backfill') AND kind = 'expense' "
            "AND expense_id IS NULL AND state = 'present' AND row_date IS NOT NULL "
            "AND concept ILIKE %s ORDER BY row_date DESC, id DESC",
            (like,),
        )
        return await cur.fetchall()


async def hand_candidates(conn: Conn) -> list[BookRow]:
    """Return the present, unlinked owner rows whose concept may carry the pending mark, newest first (R-G70).

    The caller keeps the ones ``hand_rows.adoptable`` accepts; SQL only narrows by the word.
    """
    async with conn.cursor(row_factory=class_row(BookRow)) as cur:
        await cur.execute(
            "SELECT * FROM expenses_book_rows WHERE origin IN ('owner', 'backfill') AND kind = 'expense' "
            "AND expense_id IS NULL AND state = 'present' AND row_date IS NOT NULL "
            "AND (concept ILIKE '%%pendiente%%' OR concept ILIKE '%%pending%%') "
            "ORDER BY row_date DESC, id DESC"
        )
        return await cur.fetchall()
