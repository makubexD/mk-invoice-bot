"""Correcting a payment: who may, and its book row once the change is committed (R-Q44)."""

from __future__ import annotations

from invoicebot.kernel.registry import ModuleContext, TaskContext
from invoicebot.kernel.storage import StorageRefused, StorageUnavailable
from invoicebot.modules.expenses import api as expenses_api
from invoicebot.modules.sales import drafts, evidence, payments, records, rights
from invoicebot.modules.sales.screens import Seams, files_of


async def receipt_for(
    ctx: ModuleContext, receipt_id: int, quote_id: int, *, lock: bool = False
) -> payments.Receipt | None:
    """The receipt, when this person may correct it from the quotation ``quote_id``.

    Only its registrar and the admin may, they must see every quotation it pays, and none of
    those may be cancelled: what a cancelled one received stays as it is (R-Q47).
    """
    receipt = await payments.get_receipt(ctx.conn, receipt_id, lock=lock)
    if receipt is None or quote_id not in receipt.shares:
        return None
    if "admin" not in ctx.areas and receipt.created_by != ctx.person:
        return None
    visible = await rights.creators(ctx.conn, ctx.person, ctx.areas, ctx.now)
    for shared in receipt.shares:
        quote = await records.get_quote(ctx.conn, shared)
        if quote is None or quote.state == "cancelled" or not rights.allowed(visible, quote.created_by):
            return None
    return receipt


def answer_after_commit(
    ctx: ModuleContext, seams: Seams, old: payments.Receipt, new: payments.NewReceipt
) -> None:
    """Correct the book row and file the new evidence: VE-076, or VE-077 when the row was left."""
    book = seams.settings.current.book
    person, areas, now = ctx.person, ctx.areas, ctx.now
    row = drafts.book_line(ctx.texts, new.income)
    number = new.shares[0].quote.number

    async def job(task: TaskContext) -> None:
        outcome = "not_found"
        # shortcut: nothing retries an unreachable sheet; VE-077 asks for the row to be checked,
        # and correcting the payment again writes it.
        if book is not None and old.book_row_id is not None:
            try:
                outcome = await expenses_api.correct_income(
                    task.transaction,
                    areas,
                    seams.sheets,
                    book,
                    old.book_row_id,
                    new.income,
                    person=person,
                    now=now,
                )
            except (StorageUnavailable, StorageRefused):
                outcome = "not_written"
        files = files_of(task, seams)
        for share in new.shares:
            try:
                await evidence.file_share(files, seams.data_dir, old.id, share.quote.id)
            except (StorageUnavailable, StorageRefused):
                break  # the periodic task files it
        text_id = "VE-076" if outcome == "corrected" else "VE-077"
        async with task.transaction() as conn:
            await task.notify(conn, person, text_id, record=number, row=row)

    ctx.after_commit(job)
