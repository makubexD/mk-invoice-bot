"""Take the company's new receipts from capture into Gastos (R-G57, R-G61, R-G68).

Each call forgets the receipts whose capture invoice is gone, removes the PDF copies no open receipt
needs, and saves every receipt capture delivered since the first call: ``known`` when Gastos already has
its document, ``dropped`` when a person said no receipt of its vendor is an expense (R-G68), else
``waiting`` with Gastos's own copy of the PDF and the currency that PDF names.
"""

from __future__ import annotations

import asyncio
from typing import Any

from psycopg import AsyncConnection

from invoicebot.kernel import capture_lookup
from invoicebot.kernel.capture_lookup import CompanyQuery, CompanyReceipt
from invoicebot.kernel.registry import TaskContext
from invoicebot.modules.expenses import candidates, capture_pick, capture_store, drive, names
from invoicebot.modules.expenses.capture_store import Captured
from invoicebot.modules.expenses.records import ExpensesEnv

Conn = AsyncConnection[Any]

#: A receipt in one of these states made no expense, so it goes when its capture invoice does.
_FORGOTTEN_WITH_ITS_INVOICE = frozenset({"waiting", "asked", "ready", "known", "dropped"})
#: Forgetting a receipt in one of these states brings no later copy of its document back (R-G57, R-G68).
_RELEASES_NOTHING = frozenset({"known", "dropped"})


async def take(env: ExpensesEnv, task: TaskContext) -> None:
    """Forget the receipts capture no longer has, then take the ones delivered since the first call.

    A receipt forgotten and sent again is new. Safe to call again after a failure: a copy kept for a
    receipt whose row was not saved is removed by the next call, which takes the receipt again.
    """
    async with task.transaction() as conn:
        since = await capture_store.since(conn)
        await _forget_gone(conn)
        await _refresh_photo_rows(env, conn)
        open_ids = [row.invoice_id for row in await capture_store.open_rows(conn)]
    await asyncio.to_thread(drive.sweep_captured, env.data_dir, open_ids)
    async with task.transaction() as conn:
        query = CompanyQuery(env.company_ruc, since, env.data_dir, skip=await capture_store.ids(conn))
        receipts = await capture_lookup.company_receipts(conn, query)
    for receipt in receipts:
        await _take_one(env, task, receipt)


async def _forget_gone(conn: Conn) -> None:
    """Delete the rows that made no expense and whose capture invoice was deleted.

    A later receipt of the same document was ``known`` only because of the deleted one, so it is
    released to be taken again. Not after a ``dropped`` one: a person said that document is no expense,
    and forgetting the invoice does not bring the question back (R-G68).
    """
    taken = await capture_store.ids(conn)
    still_there = await capture_lookup.existing(conn, taken)
    for invoice_id in taken:
        if invoice_id in still_there:
            continue
        # Locked, so a tap that is opening this receipt right now is seen as ``opened`` and kept.
        row = await capture_store.get(conn, invoice_id, lock=True)
        if row is None or row.state not in _FORGOTTEN_WITH_ITS_INVOICE:
            continue
        await capture_store.delete(conn, invoice_id)
        if row.state not in _RELEASES_NOTHING:
            await capture_store.release_document(conn, row.ruc, row.kind, row.doc)


async def _refresh_photo_rows(env: ExpensesEnv, conn: Conn) -> None:
    """Forget a photo-only receipt whose capture invoice was voided, or now holds its PDF (D260).

    A voided invoice's receipt is gone; one that reached ``DONE`` is taken again by this same call as an
    ordinary receipt, with its PDF. Any other state leaves the row as it is. Only a row with no expense yet.
    """
    # shortcut: an asked or ready row whose invoice got its PDF is forgotten and taken again, so its question
    # is asked once more; carrying the answer over would need the PDF's path here.
    # A dropped row whose invoice got its PDF is taken again the same way.
    for row in await capture_store.open_rows(conn):
        if row.state == "opened" or not await asyncio.to_thread(
            drive.photo_only, env.data_dir, row.invoice_id
        ):
            continue
        now = await capture_lookup.state_of(conn, row.invoice_id, env.data_dir)
        if now is None or now.gone or (now.done and now.has_pdf):
            locked = await capture_store.get(conn, row.invoice_id, lock=True)
            if locked is not None and locked.state in _FORGOTTEN_WITH_ITS_INVOICE:
                await capture_store.delete(conn, row.invoice_id)
                if locked.state not in _RELEASES_NOTHING:
                    await capture_store.release_document(conn, row.ruc, row.kind, row.doc)


async def _take_one(env: ExpensesEnv, task: TaskContext, receipt: CompanyReceipt) -> None:
    """Save ``receipt`` as ``known`` when Gastos has its document, else ``waiting`` with its copy.

    A receipt of a vendor none of whose receipts is an expense is saved ``dropped``, with no copy and
    its PDF not read (R-G68).
    """
    async with task.transaction() as conn:
        if await _has_document(env, conn, receipt):
            await capture_store.save(conn, _row(receipt, "known", receipt.currency))
            return
        if await capture_store.vendor_dropped(conn, receipt.issuer_ruc):
            await capture_store.save(conn, _row(receipt, "dropped", receipt.currency))
            return
    # The disk and the PDF reader are slow, so no transaction is open while they work.
    currency = await _keep_and_read_currency(env, task, receipt)
    async with task.transaction() as conn:
        # An admin may have named the vendor while the PDF was read; the next call sweeps the copy.
        dropped = await capture_store.vendor_dropped(conn, receipt.issuer_ruc)
        await capture_store.save(conn, _row(receipt, "dropped" if dropped else "waiting", currency))


async def _has_document(env: ExpensesEnv, conn: Conn, receipt: CompanyReceipt) -> bool:
    """Say whether an older receipt brought this document, or Gastos has it on an expense or a row."""
    if await capture_store.same_document(conn, receipt.issuer_ruc, receipt.kind, receipt.doc):
        return True
    ceiling = capture_pick.ceiling(receipt.total, env.settings.tip_limit_percent)
    return await capture_store.in_gastos(
        conn, receipt.issuer_ruc, receipt.doc, receipt.currency, receipt.total, ceiling
    )


async def _keep_and_read_currency(env: ExpensesEnv, task: TaskContext, receipt: CompanyReceipt) -> str | None:
    """Keep Gastos's copy of the receipt's PDF, or its photo when it has none (D260); return its currency.

    The currency is capture's, else the PDF's own; a photo names none.
    """
    source = receipt.pdf_path or receipt.photo_path
    kept = source is not None and await asyncio.to_thread(
        drive.keep_captured, env.data_dir, receipt.invoice_id, source, photo=receipt.pdf_path is None
    )
    if receipt.currency is not None or not kept:
        return receipt.currency
    data = await asyncio.to_thread(drive.read_captured, env.data_dir, receipt.invoice_id)
    if data is None:
        return None
    company = candidates.company_on(env.company_ruc, task.now(), env.tz)
    return await candidates.pdf_currency(
        env.reader, data, receipt.issuer_ruc, receipt.doc, receipt.total, company
    )


def _row(receipt: CompanyReceipt, state: str, currency: str | None) -> Captured:
    return Captured(
        invoice_id=receipt.invoice_id,
        state=state,
        sender=receipt.sender,
        ruc=receipt.issuer_ruc,
        issuer_name=names.clean_issuer_name(receipt.issuer_name),
        kind=receipt.kind,
        doc=receipt.doc,
        total=receipt.total,
        currency=currency,
        issued_on=receipt.issued_on,
    )
