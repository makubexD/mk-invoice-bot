"""Put a captured receipt's PDF on the expense of its vendor that waits for an invoice (R-G63).

The Drive file the reader uploaded is moved into that expense's folder, not uploaded again (E-D882).
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from dataclasses import replace
from decimal import Decimal

from invoicebot.kernel.registry import TaskContext
from invoicebot.modules.expenses import capture_store, changes, drive, invoices
from invoicebot.modules.expenses.candidates import Candidate
from invoicebot.modules.expenses.capture_store import Captured
from invoicebot.modules.expenses.records import ExpensesEnv


def currency_for(row: Captured, paid: Mapping[str, Decimal]) -> str | None:
    """Return the currency the receipt is filed in: its own, else the only one the expense was paid in.

    ``paid`` is what ``changes.paid`` returns for the expense. None when neither says.
    """
    if row.currency is not None:
        return row.currency
    return next(iter(paid)) if len(paid) == 1 else None


async def attach(
    env: ExpensesEnv, task: TaskContext, invoice_id: int, expense_id: int, *, person: str | None
) -> bool:
    """File the waiting receipt of ``invoice_id`` as the invoice of the expense; True when this call filed it.

    With ``person`` it is their choice and is filed in their name. Without one it is the bot's own and is
    filed only when nothing is in doubt (``invoices.certain``). False, with nothing written, when the
    receipt no longer waits, a person said it is not that expense's, no currency is known for it, Gastos
    has no copy of its PDF, or the filing refuses. The first two are read again inside the filing's
    transaction, so an answer given while it waited for the lock stops it. The filing takes ``env.lock``:
    the caller must not hold it.

    Raises:
        StorageUnavailable: Drive could not save the PDF; nothing is recorded and the receipt still waits.
    """
    async with task.transaction() as conn:
        row = await capture_store.get(conn, invoice_id)
        paid = await changes.paid(conn, expense_id)
    currency = None if row is None or row.state != "waiting" else currency_for(row, paid)
    if row is None or currency is None:
        return False
    data = await asyncio.to_thread(drive.read_captured, env.data_dir, invoice_id)
    if data is None:
        return False
    candidate = Candidate(row.doc, row.kind, row.total, currency, data, capture_id=invoice_id)

    async def only_if(conn: invoices.Conn, expense_id: int, candidate: Candidate) -> bool:
        held = await capture_store.get(conn, invoice_id, lock=True)
        if held is None or held.state != "waiting" or expense_id in held.refused_expenses:
            return False
        return person is not None or await invoices.certain(conn, expense_id, candidate)

    if not await invoices.file_candidate(env, task, expense_id, candidate, only_if=only_if, person=person):
        return False
    async with task.transaction() as conn:
        held = await capture_store.get(conn, invoice_id, lock=True)
        # A row the minute task closed as known in between stays as it is: the invoice is filed either way.
        if held is not None and held.state == "waiting":
            done = replace(held, state="done", expense_id=expense_id, currency=currency)
            await capture_store.save(conn, done)
    return True
