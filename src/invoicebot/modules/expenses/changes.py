"""Changes to an open expense in the database (R-G11 to R-G14, R-G25).

Payments, documents, the invoice, the category and cancelling.

Drive and the book sheet are other modules' work; every function here audits in the caller's transaction and
raises ``ValueError`` before any write when the expense is cancelled.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import replace
from datetime import datetime
from decimal import Decimal
from typing import Any

from psycopg import AsyncConnection
from psycopg.rows import class_row

from invoicebot.modules.expenses import expenses, names
from invoicebot.modules.expenses.audit import audit_change
from invoicebot.modules.expenses.records import (
    Document,
    Expense,
    InvoiceFile,
    NewDocument,
    NewPayment,
    Payment,
)

Conn = AsyncConnection[Any]

_EXPECTABLE = ("guia", "other", "payment_proof")
_MISSING_LABELS = {"guia": "guía", "quote": "cotización", "payment_proof": "constancia de pago"}
# Only a row no append has chosen a sheet row for may change its stored concept (Steps 15 and 16 do the rest).
_REWRITABLE_ROWS = "expense_id = %s AND state = 'pending' AND sheet_row IS NULL"


class ExpenseMoved(ValueError):
    """The expense changed while the person was answering and no longer takes the change."""


async def _open(conn: Conn, expense_id: int) -> Expense:
    """Return the expense, locked until commit so what a change checked still holds when it writes.

    Raises:
        ExpenseMoved: it is cancelled.
        ValueError: it does not exist.
    """
    await expenses.lock_for_naming(conn, expense_id)
    expense = await expenses.get(conn, expense_id)
    if expense is None:
        raise ValueError(f"no expense {expense_id}")
    if expense.state == "cancelled":
        raise ExpenseMoved(f"expense {expense.number} is cancelled")
    return expense


async def _rewrite_pending_concepts(conn: Conn, expense: Expense, concept: str) -> None:
    await conn.execute(
        f"UPDATE expenses_book_rows SET concept = %s WHERE {_REWRITABLE_ROWS}",  # noqa: S608  # nosec B608  # fixed text above
        (concept, expense.id),
    )


async def renumber(conn: Conn, expense: Expense, year: int, month: int, nn: int, folder_name: str) -> Expense:
    """Give the expense the number ``nn`` of ``year``-``month`` and its folder the new name (R-G8).

    The mail list shows the number it was linked under and the audit history is keyed by it, so both
    follow; the rows not yet on the sheet take the new label. The caller writes the audit row.
    """
    number = names.number_text(year, month, nn)
    await conn.execute(
        "UPDATE expenses_expenses SET number = %s, year = %s, month = %s, nn = %s, folder_name = %s "
        "WHERE id = %s",
        (number, year, month, nn, folder_name, expense.id),
    )
    await conn.execute(
        "UPDATE inbox_mail SET expense_number = %s WHERE expense_id = %s", (number, expense.id)
    )
    # The history is looked up by the current number (declined candidates, asked questions): it follows.
    await conn.execute(
        "UPDATE k_audit SET subject = %s WHERE module = 'expenses' AND subject = %s",
        (f"expense:{number}", f"expense:{expense.number}"),
    )
    moved = replace(expense, number=number, year=year, month=month, nn=nn, folder_name=folder_name)
    concept = names.concept(folder_name, moved.invoice_state, moved.invoice_doc, moved.tip)
    await _rewrite_pending_concepts(conn, moved, concept)
    return moved


async def add_payment(
    conn: Conn, expense_id: int, payment: NewPayment, *, actor: str, now: datetime
) -> Payment:
    """Add a payment with its proof and pending book row (R-G11)."""
    expense = await _open(conn, expense_id)
    return await expenses.record_payment(conn, expense, payment, actor=actor, now=now)


def waiting(documents: Iterable[Document]) -> list[Document]:
    """Return the documents still expected, the invoice aside, in the order given (R-G13)."""
    return [d for d in documents if d.kind != "invoice" and d.expected and d.file_id is None]


async def expect_document(
    conn: Conn, expense_id: int, kind: str, label: str | None, *, actor: str, now: datetime
) -> bool:
    """Expect a ``guia``, an ``other`` or a ``payment_proof`` document; False when it is already expected.

    A person adds a guía or a named document (R-G13); a captured payment's proof is expected by the
    opening (R-G69).

    Names are compared without regard to capitals.
    """
    expense = await _open(conn, expense_id)
    if kind not in _EXPECTABLE:
        raise ValueError(f"a {kind} document cannot be expected this way")
    name = (label or "").casefold()
    for document in waiting(await expenses.documents(conn, expense_id)):
        if document.kind == kind and (document.label or "").casefold() == name:
            return False
    await expenses.insert_document(
        conn, NewDocument(expense.id, kind, expected=True, label=label), actor=actor, now=now
    )
    await audit_change(conn, now, actor, "document_expected", expense.number, {"kind": kind, "label": label})
    return True


async def drop_expected(conn: Conn, expense_id: int, document_id: int, *, actor: str, now: datetime) -> bool:
    """Stop expecting a document that has no file; False when nothing matched (R-G13)."""
    expense = await _open(conn, expense_id)
    # The row goes: a row with no file is what expecting means, so one left behind would still be waited for.
    cur = await conn.execute(
        "DELETE FROM expenses_documents WHERE id = %s AND expense_id = %s AND kind <> 'invoice' "
        "AND expected AND file_id IS NULL RETURNING kind, label",
        (document_id, expense.id),
    )
    row = await cur.fetchone()
    if row is None:
        return False
    detail = {"kind": row[0], "label": row[1]}
    await audit_change(conn, now, actor, "document_no_longer_expected", expense.number, detail)
    return True


async def _oldest_expected(conn: Conn, expense_id: int, kind: str, label: str | None) -> int | None:
    """Return the id of the oldest expected, unfiled document of the kind (and label, for ``other``)."""
    cur = await conn.execute(
        "SELECT id FROM expenses_documents WHERE expense_id = %s AND kind = %s AND expected "
        "AND file_id IS NULL AND (kind <> 'other' OR lower(label) IS NOT DISTINCT FROM lower(%s::text)) "
        "ORDER BY id LIMIT 1",
        (expense_id, kind, label),
    )
    row = await cur.fetchone()
    return int(row[0]) if row else None


async def _fill_document(conn: Conn, document_id: int, file_id: str, file_name: str) -> Document:
    async with conn.cursor(row_factory=class_row(Document)) as cur:
        await cur.execute(
            "UPDATE expenses_documents SET file_id = %s, file_name = %s WHERE id = %s RETURNING *",
            (file_id, file_name, document_id),
        )
        row = await cur.fetchone()
    if row is None:
        raise RuntimeError("UPDATE ... RETURNING gave no row")
    return row


async def _file(conn: Conn, new: NewDocument, *, actor: str, now: datetime) -> Document:
    """Fill the oldest expected document that fits ``new``, else add ``new`` as a filed document."""
    waiting = await _oldest_expected(conn, new.expense_id, new.kind, new.label)
    if waiting is not None and new.file_id is not None and new.file_name is not None:
        return await _fill_document(conn, waiting, new.file_id, new.file_name)
    return await expenses.insert_document(conn, new, actor=actor, now=now)


async def file_document(conn: Conn, new: NewDocument, *, actor: str, now: datetime) -> Document:
    """File a guía, quote, proof or other document; ``new.expected`` is ignored (R-G13)."""
    expense = await _open(conn, new.expense_id)
    if new.kind == "invoice":
        raise ValueError("an invoice is filed with file_invoice")
    document = await _file(conn, replace(new, expected=False), actor=actor, now=now)
    detail = {"kind": new.kind, "label": new.label, "file_name": new.file_name}
    await audit_change(conn, now, actor, "document_filed", expense.number, detail)
    return document


def normal_number(doc: str) -> str:
    """A receipt number with everything but letters and digits removed, upper-cased.

    ``GNMRPTKA 0001``, ``GNMRPTKA0001`` and ``GNMRPTKA-0001`` are one number: a photo's reading, a PDF's and
    a hand-typed row may spell the separators differently (R-G78, R-G81).
    """
    return re.sub(r"[^A-Za-z0-9]", "", doc).upper()


async def lock_number(conn: Conn, party_id: int, doc: str) -> None:
    """Hold this vendor's number until the transaction ends, so two saves of it cannot both pass the check.

    Whoever takes it second waits for the first to commit, and then finds the number taken (R-G78, R-G81).
    """
    await conn.execute(
        "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
        (f"expenses:number:{party_id}:{normal_number(doc)}",),
    )


async def number_taken(conn: Conn, party_id: int, doc: str) -> bool:
    """Whether this vendor's number is already on an expense that stands (a cancelled one frees it).

    Case and separators do not count: a photo's reading may differ from the PDF's (R-G78, R-G81).
    """
    cur = await conn.execute(
        "SELECT 1 FROM expenses_expenses WHERE party_id = %s AND state <> 'cancelled'"
        " AND upper(regexp_replace(invoice_doc, '[^A-Za-z0-9]', '', 'g')) = %s LIMIT 1",
        (party_id, normal_number(doc)),
    )
    return await cur.fetchone() is not None


async def file_invoice(
    conn: Conn, expense_id: int, invoice: InvoiceFile, *, actor: str, now: datetime
) -> None:
    """File the invoice: its fields, its document and the concept of the rows not yet on the sheet (R-G14)."""
    expense = await _open(conn, expense_id)
    await conn.execute(
        "UPDATE expenses_expenses SET invoice_state = 'filed', invoice_kind = %s, invoice_doc = %s, "
        "invoice_total = %s, invoice_currency = %s, invoice_file_id = %s WHERE id = %s",
        (invoice.kind, invoice.doc, invoice.total, invoice.currency, invoice.file_id, expense.id),
    )
    document = NewDocument(expense.id, "invoice", False, None, invoice.file_id, invoice.file_name)
    await _file(conn, document, actor=actor, now=now)
    concept = names.concept(expense.folder_name, "filed", invoice.doc, expense.tip)
    await _rewrite_pending_concepts(conn, expense, concept)
    detail = {
        "doc": invoice.doc,
        "kind": invoice.kind,
        "total": str(invoice.total),
        "currency": invoice.currency,
    }
    await audit_change(conn, now, actor, "invoice_filed", expense.number, detail)


async def set_tip(conn: Conn, expense_id: int, tip: Decimal, *, actor: str, now: datetime) -> Expense:
    """Record as its tip what the expense has paid above its invoice, and return it so (R-G66, R-G59).

    The rows not yet on the sheet take the concept with the tip.

    Raises:
        ExpenseMoved: it is cancelled, or ``tip`` is not what it has paid above its invoice now: it has
            a tip already, or a payment was saved meanwhile.
    """
    expense = await _open(conn, expense_id)
    if await paid_over(conn, expense) != tip:
        raise ExpenseMoved(f"expense {expense.number} is not paid {tip} above its invoice")
    await expenses.insert_tip(conn, expense.id, tip)
    tipped = replace(expense, tip=tip)
    concept = names.concept(tipped.folder_name, tipped.invoice_state, tipped.invoice_doc, tip)
    await _rewrite_pending_concepts(conn, tipped, concept)
    await audit_change(conn, now, actor, "tip_set", expense.number, {"fields": {"tip": str(tip)}})
    return tipped


async def mark_no_invoice(conn: Conn, expense_id: int, *, actor: str, now: datetime) -> None:
    """Say no invoice will come; refused once an invoice is filed (R-G14)."""
    expense = await _open(conn, expense_id)
    if expense.invoice_state == "filed":
        raise ExpenseMoved(f"expense {expense.number} already has its invoice")
    await conn.execute(
        "UPDATE expenses_expenses SET invoice_state = 'not_applicable' WHERE id = %s", (expense.id,)
    )
    await conn.execute(
        "UPDATE expenses_documents SET expected = false WHERE expense_id = %s AND kind = 'invoice' "
        "AND file_id IS NULL",
        (expense.id,),
    )
    concept = names.concept(expense.folder_name, "not_applicable", None, expense.tip)
    await _rewrite_pending_concepts(conn, expense, concept)
    await audit_change(conn, now, actor, "marked_no_invoice", expense.number, {})


async def change_category(
    conn: Conn, expense_id: int, category_id: int, *, actor: str, now: datetime
) -> None:
    """Move the expense to another category."""
    expense = await _open(conn, expense_id)
    await conn.execute(
        "UPDATE expenses_expenses SET category_id = %s WHERE id = %s", (category_id, expense.id)
    )
    detail = {"old": {"category_id": expense.category_id}, "fields": {"category_id": category_id}}
    await audit_change(conn, now, actor, "category_changed", expense.number, detail)


async def cancel(conn: Conn, expense_id: int, *, actor: str, now: datetime) -> None:
    """Cancel an expense that has no payment; its number and folder name stay used (R-G8, R-G12)."""
    expense = await _open(conn, expense_id)
    if await expenses.payments(conn, expense.id):
        raise ExpenseMoved(f"expense {expense.number} has a payment")
    await conn.execute(
        "UPDATE expenses_expenses SET state = 'cancelled', cancelled_at = %s WHERE id = %s", (now, expense.id)
    )
    await audit_change(conn, now, actor, "cancelled", expense.number, {})


class JoinRefused(ValueError):
    """Two expenses cannot be joined; ``reason`` says why, one of ``JOIN_REASONS`` (R-G74)."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


JOIN_REASONS = (
    "cancelled",
    "different_vendor",
    "adopted",
    "tip",
    "linked",
    "both_invoiced",
    "different_currency",
)
# Which expense survives a join: the one that has the invoice, then the one waiting for it (E-D870).
_SURVIVOR_RANK = {"filed": 0, "missing": 1, "not_applicable": 2}
# Rows that tie an expense to something the join does not move (R-G74, E-D870).
_LINKED_SQL = (
    "SELECT EXISTS (SELECT 1 FROM expenses_containers WHERE expense_id = %(id)s) "
    "OR EXISTS (SELECT 1 FROM purchases_requests WHERE expense_id = %(id)s) "
    "OR EXISTS (SELECT 1 FROM expenses_captured WHERE expense_id = %(id)s AND state = 'opened')"
)


async def _join_expense(conn: Conn, expense_id: int) -> Expense:
    await expenses.lock_for_naming(conn, expense_id)
    expense = await expenses.get(conn, expense_id)
    if expense is None:
        raise ValueError(f"no expense {expense_id}")
    if expense.state == "cancelled":
        if await expenses.joined_into(conn, expense_id) is not None:
            raise ExpenseMoved(f"expense {expense.number} was already joined")
        raise JoinRefused("cancelled")
    return expense


async def _payment_currencies(conn: Conn, expense_id: int) -> set[str]:
    return {payment.currency for payment in await expenses.payments(conn, expense_id)}


async def join_plan(conn: Conn, first_id: int, second_id: int) -> tuple[Expense, Expense]:
    """Lock two expenses and return ``(survivor, closed)``, or refuse the join (R-G74, E-D870).

    The survivor is the one with the invoice, else the one waiting for it, else the one not needing it,
    else the first (the card the person pressed).

    Raises:
        ExpenseMoved: one was already joined into another.
        JoinRefused: a rule of R-G74 forbids this join.
    """
    ids = sorted((first_id, second_id))
    found = {i: await _join_expense(conn, i) for i in ids}
    first, second = found[first_id], found[second_id]
    if first.party_id != second.party_id:
        raise JoinRefused("different_vendor")
    if first.adopted or second.adopted:
        raise JoinRefused("adopted")
    kept, closed = sorted((first, second), key=lambda e: _SURVIVOR_RANK.get(e.invoice_state, 3))
    if closed.tip is not None:
        raise JoinRefused("tip")
    cur = await conn.execute(_LINKED_SQL, {"id": closed.id})
    if (await cur.fetchone() or (False,))[0]:
        raise JoinRefused("linked")
    if first.invoice_state == "filed" and second.invoice_state == "filed":
        raise JoinRefused("both_invoiced")
    paid = await _payment_currencies(conn, first.id) | await _payment_currencies(conn, second.id)
    if len(paid) > 1:  # two filed invoices, the only way their currencies differ, are refused above
        raise JoinRefused("different_currency")
    return kept, closed


async def join(conn: Conn, first_id: int, second_id: int, *, actor: str, now: datetime) -> Expense:
    """Join two expenses of one order into the one that stays, and return it (R-G74).

    The closed one's payments, documents (its invoice placeholder aside) and book rows pass to the survivor;
    rows not yet on the sheet take the survivor's concept now, the sheet's own rows are rewritten after the
    commit by the usual sync (R-G16). The closed one is cancelled as ``cancel`` does and recorded as joined.
    Drive files stay where they are (R-G10). All of it is one transaction.

    Raises:
        ExpenseMoved: one was already joined into another.
        JoinRefused: a rule of R-G74 forbids this join.
    """
    async with conn.transaction():
        kept, closed = await join_plan(conn, first_id, second_id)
        concept = names.concept(kept.folder_name, kept.invoice_state, kept.invoice_doc, kept.tip)
        await _rewrite_pending_concepts(conn, closed, concept)
        for table, where in (
            ("expenses_book_rows", ""),
            ("expenses_payments", ""),
            ("expenses_documents", " AND kind <> 'invoice'"),
        ):
            await conn.execute(
                f"UPDATE {table} SET expense_id = %s WHERE expense_id = %s{where}",  # noqa: S608  # nosec B608  # fixed text above
                (kept.id, closed.id),
            )
        await conn.execute(
            "UPDATE expenses_expenses SET state = 'cancelled', cancelled_at = %s WHERE id = %s",
            (now, closed.id),
        )
        await expenses.record_join(conn, closed.id, kept.id)
        for expense, other in ((kept, closed), (closed, kept)):
            await audit_change(conn, now, actor, "expenses_joined", expense.number, {"with": other.number})
    return kept


async def set_folder(conn: Conn, expense_id: int, folder_id: str, *, suffixed: bool) -> None:
    """Record the Drive folder of an expense; Drive's own doing, so no audit row."""
    await conn.execute(
        "UPDATE expenses_expenses SET folder_id = %s, folder_suffixed = %s WHERE id = %s",
        (folder_id, suffixed, expense_id),
    )


async def clear_folder_suffix(conn: Conn, expense_id: int) -> None:
    """Record that the expense's folder has its plain name again; Drive's own doing, so no audit row."""
    await conn.execute("UPDATE expenses_expenses SET folder_suffixed = false WHERE id = %s", (expense_id,))


async def set_document_file(conn: Conn, document_id: int, file_id: str, file_name: str) -> None:
    """Record the Drive file of a document and its name there; Drive's own doing, so no audit row."""
    await conn.execute(
        "UPDATE expenses_documents SET file_id = %s, file_name = %s WHERE id = %s",
        (file_id, file_name, document_id),
    )


def lacking(expense: Expense, documents: Iterable[Document]) -> tuple[str, ...]:
    """Return what an expense still lacks: ``factura``, then each expected document not filed (R-G13)."""
    if expense.state == "cancelled":
        return ()
    found = ["factura"] if expense.invoice_state == "missing" else []
    for document in waiting(documents):
        found.append((document.label or "") if document.kind == "other" else _MISSING_LABELS[document.kind])
    return tuple(found)


async def missing(conn: Conn, expense_id: int) -> tuple[str, ...]:
    """Return what the expense still lacks (R-G13)."""
    expense = await expenses.get(conn, expense_id)
    if expense is None:
        return ()
    return lacking(expense, await expenses.documents(conn, expense_id))


async def paid(conn: Conn, expense_id: int) -> dict[str, Decimal]:
    """Return what the expense has paid per currency; a refund counts as a negative payment (R-G14)."""
    cur = await conn.execute(
        "SELECT currency, SUM(CASE direction WHEN 'in' THEN -amount ELSE amount END) "
        "FROM expenses_payments WHERE expense_id = %s GROUP BY currency",
        (expense_id,),
    )
    return dict(await cur.fetchall())


async def paid_over(conn: Conn, expense: Expense) -> Decimal | None:
    """Return what the expense has paid above its invoice's total, in the invoice's currency (R-G66).

    None when it is not paid above it, and when it is cancelled, has a tip or has no invoice total.
    """
    if expense.state == "cancelled" or expense.tip is not None:
        return None
    if expense.invoice_total is None or expense.invoice_currency is None:
        return None
    in_currency = (await paid(conn, expense.id)).get(expense.invoice_currency, Decimal(0))
    over = in_currency - expense.invoice_total
    return over if over > 0 else None
