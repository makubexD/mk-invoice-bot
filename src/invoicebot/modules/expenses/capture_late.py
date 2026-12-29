"""File the PDF of a receipt opened with only its photo once capture has it (D260, R-G57).

A receipt SUNAT confirmed that no source gave a PDF for opens its expense with the photo in the PDF's
place. When its capture invoice later finishes with a PDF (the sender uploaded it, a retry, a mail or
Perunio found it) the PDF is filed on that same expense: never a second expense or book row.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from psycopg import AsyncConnection

from invoicebot.kernel import capture_lookup
from invoicebot.kernel.registry import TaskContext
from invoicebot.modules.expenses import after, api, capture_rest, capture_store, drive, expenses, rights
from invoicebot.modules.expenses.records import ExpensesEnv

Conn = AsyncConnection[Any]


async def waiting(task: TaskContext) -> list[int]:
    """Return the receipts opened with a photo whose expense still awaits its PDF."""
    async with task.transaction() as conn:
        return await capture_store.photo_backed(conn)


async def attach(env: ExpensesEnv, task: TaskContext, invoice_id: int) -> None:
    """File capture's PDF of ``invoice_id`` as the invoice of its expense, when capture has one now.

    Nothing happens while the capture invoice is not ``DONE`` with a kept PDF, or when another path
    filed an invoice on the expense meanwhile.
    """
    async with env.lock:
        opened = await _file(env, task, invoice_id)
    if opened is not None:
        # shortcut: a failure of this rewrite (not unreachable storage) is not retried: the book row
        # keeps its pending mark until another change to the expense rewrites it.
        expense_id, person = opened
        await after.after_message(env, expense_id, person=person, rewrite=True)(task)


async def _file(env: ExpensesEnv, task: TaskContext, invoice_id: int) -> tuple[int, str] | None:
    """File the PDF in one transaction; return the expense and who it was opened for, None when not filed.

    The XML the reader uploaded goes with it. Its photo does not when the expense carries Gastos's copy
    of it: the capture task takes the reader's out of the tray (E-D882).
    """
    async with task.transaction() as conn:
        row = await capture_store.get(conn, invoice_id, lock=True)
        if row is None or row.state != "done" or row.expense_id is None:
            return None
        now = await capture_lookup.state_of(conn, invoice_id, env.data_dir)
        if now is None or not now.done or not now.has_pdf:
            return None
        data = await asyncio.to_thread(_read, capture_lookup.kept_pdf(env.data_dir, invoice_id))
        expense = await expenses.get(conn, row.expense_id)
        if data is None or expense is None or not drive.lacks_invoice(expense):
            return None
        person = row.person or task.owner
        try:
            await api.file_document(
                conn,
                rights.OWNER_AREAS,
                env,
                person=person,
                expense_id=expense.id,
                kind="invoice",
                label=None,
                data=data,
                ext="pdf",
                mime="application/pdf",
                invoice=(row.kind, row.doc, row.total, row.currency),
                now=task.now(),
                # The reader's Drive file is moved; ``data`` is saved only when it cannot be (E-D882).
                move_from=await capture_lookup.drive_pdf(conn, invoice_id),
            )
        except api.InvoiceAlreadyFiled:
            return None
        receipt = capture_rest.Receipt(invoice_id, row.doc, person)
        await capture_rest.file_rest(env, conn, receipt, expense.id, task.now())
        return expense.id, person


def _read(path: Path | None) -> bytes | None:
    """Return the file's bytes, or None when there is none or capture purged it meanwhile."""
    try:
        return None if path is None else path.read_bytes()
    except FileNotFoundError:
        return None
