"""The supplier's PDF: from the mail to the request's folder and into its expense (R-Q58, R-Q65)."""

from __future__ import annotations

import logging
from typing import Any

from psycopg import AsyncConnection

from invoicebot.kernel import numbers
from invoicebot.kernel.registry import TaskContext, TaskDegraded
from invoicebot.kernel.shown import file_name
from invoicebot.kernel.storage import SignInNeeded, StorageRefused, StorageUnavailable
from invoicebot.modules.catalog import api as catalog_api
from invoicebot.modules.expenses import api as expenses_api
from invoicebot.modules.purchases import ids, records
from invoicebot.modules.purchases.audit import By
from invoicebot.modules.purchases.screens import Seams

logger = logging.getLogger(__name__)

_SUPPLIER_FOLDER = "Proveedores"
_PDF_MIME = "application/pdf"
_PDF_START = b"%PDF-"
_AREAS = frozenset({ids.AREA})
#: Filing the quotation is the system's own write, made with the owner's rights (E-D381).
_OWNER_AREAS = frozenset({"admin"})
#: A person can replace the file on Drive, so it is read no further than this.
_MAX_BYTES = 20 * 1024 * 1024


async def save(task: TaskContext, seams: Seams, version_id: int, *, tell: bool = True) -> bool:
    """Save one version's PDF once; a file that is no PDF is given up and said.

    A mailbox or Drive that cannot be reached leaves it for :func:`save_waiting`, said when
    ``tell``; one Drive refuses (a folder deleted or closed) is given up, quietly. Return False when
    something is left waiting for storage.
    """
    saved = True
    async with seams.filing:
        async with task.transaction() as conn:
            waiting = await records.waiting_file(conn, version_id)
        if waiting is None:
            return True
        try:
            await _file(task, seams, waiting)
        except StorageUnavailable as err:
            if _is_final(err):
                # Drive refuses the folder or the file: no retry fixes it, so it is not tried for ever.
                logger.warning("a supplier's PDF was given up", extra={"error_type": type(err).__name__})
                async with task.transaction() as conn:
                    await records.drop_file(conn, waiting.version_id)
            else:
                saved = False
                logger.warning("a supplier's PDF was not saved", extra={"error_type": type(err).__name__})
                if tell:
                    async with task.transaction() as conn:
                        await _say(task, conn, waiting, "CP-196")
    return await file_in_expenses(task, seams) and saved


def _is_final(err: StorageUnavailable) -> bool:
    """True for a refusal no retry fixes; a sign-in the owner must give leaves the file waiting."""
    return isinstance(err, StorageRefused) and not isinstance(err, SignInNeeded)


async def file_in_expenses(task: TaskContext, seams: Seams) -> bool:
    """File each final quotation its expense does not hold yet, once (R-Q65).

    Whichever comes last, the saved PDF or the expense, calls this. What Drive does not take now
    waits for the module's task. Return False when Drive left one waiting.
    """
    if seams.expenses.held is None:
        return True
    complete = True
    env = expenses_api.env_from(seams.expenses, task.timezone)
    async with seams.filing:
        async with task.transaction() as conn:
            pending = await records.unfiled_quotes(conn)
        for quote in pending:
            try:
                await _file_in_expense(task, seams, env, quote)
            except StorageUnavailable as err:
                complete = False
                logger.warning("a quotation was not filed", extra={"error_type": type(err).__name__})
    return complete


async def _file_in_expense(
    task: TaskContext, seams: Seams, env: expenses_api.ExpensesEnv, quote: records.UnfiledQuote
) -> None:
    async with task.transaction() as conn:
        if (await expenses_api.shown(conn, quote.expense_id)).cancelled:
            await records.set_quote_filed(conn, quote.version_id)
            return
    try:
        data = await seams.folders.read_file(quote.file_id, _MAX_BYTES)
    except SignInNeeded:
        raise  # nothing is wrong with the file: the next try reads it
    except StorageRefused as err:
        # Deleted or closed on Drive: no retry brings it back.
        logger.warning("a quotation cannot be filed", extra={"error_type": type(err).__name__})
        async with task.transaction() as conn:
            await records.set_quote_filed(conn, quote.version_id)
        return
    async with env.lock, task.transaction() as conn:
        if (await expenses_api.shown(conn, quote.expense_id)).cancelled:
            return
        if len(data) <= _MAX_BYTES and data.startswith(_PDF_START):
            await expenses_api.file_document(
                conn,
                _OWNER_AREAS,
                env,
                person=task.owner,
                expense_id=quote.expense_id,
                kind="quote",
                label=None,
                data=data,
                ext="pdf",
                mime=_PDF_MIME,
                invoice=None,
                now=task.now(),
            )
        await records.set_quote_filed(conn, quote.version_id)


async def save_waiting(seams: Seams, task: TaskContext) -> None:
    """The module's task: try again every PDF not saved or not filed yet, without saying it again.

    Raises:
        TaskDegraded: Drive or the mailbox left something waiting, after the rest was tried.
    """
    async with task.transaction() as conn:
        pending = await records.waiting_files(conn)
    complete = True
    for version_id in pending:
        complete = await save(task, seams, version_id, tell=False) and complete
    if not await file_in_expenses(task, seams) or not complete:
        raise TaskDegraded("a PDF or a quotation is waiting for storage")


async def _file(task: TaskContext, seams: Seams, waiting: records.WaitingFile) -> None:
    try:
        files = await seams.mailbox.attachments(waiting.message_id)
    except SignInNeeded:
        raise
    except StorageRefused as err:
        # A mailbox problem the owner may fix (a scope, say) is not Drive refusing the folder: keep waiting.
        raise StorageUnavailable("the mailbox refused the attachments") from err
    data = files[waiting.place].data if waiting.place < len(files) else b""
    if not data.startswith(_PDF_START):
        async with task.transaction() as conn:
            await records.drop_file(conn, waiting.version_id)
            await _say(task, conn, waiting, "CP-197")
        return
    async with task.transaction() as conn:
        request = await records.get_request(conn, waiting.request_id)
        if request is None:
            return
        supplier = await catalog_api.get_supplier(conn, _AREAS, request.supplier_id)
    short = "" if supplier is None else supplier.short_name
    folder = await _request_folder(task, seams, request, short)
    folder = await seams.folders.ensure_folder(folder, numbers.QUOTE_FOLDER)
    folder = await seams.folders.ensure_folder(folder, _SUPPLIER_FOLDER)
    stem = numbers.folder_name(numbers.folder_name(f"{request.number}_compra", short), waiting.reference)
    # shortcut: a crash between the upload and the commit uploads it again under the next name.
    name, copy = f"{stem}.pdf", 1
    while await seams.folders.child(folder, name) is not None:
        copy += 1
        name = f"{stem} ({copy}).pdf"
    file_id = await seams.folders.put_file(folder, name, data, _PDF_MIME)
    async with task.transaction() as conn:
        await records.set_version_file(conn, waiting.version_id, file_id)


async def _request_folder(task: TaskContext, seams: Seams, request: records.Request, supplier: str) -> str:
    """The sale's folder, else the request's own, made now if it was not.

    Raises:
        StorageUnavailable: the sale's folder is not there yet, or Drive cannot be reached.
    """
    if request.folder_id is not None:
        return request.folder_id
    if request.from_sale:
        for item in await seams.folders.children(seams.operations_folder_id):
            if item.name.startswith(f"{request.number}_"):
                return item.id
        raise StorageUnavailable("the sale has no folder yet")
    name = numbers.folder_name(request.number, supplier)
    folder_id = await seams.folders.ensure_folder(seams.operations_folder_id, name)
    async with task.transaction() as conn:
        await records.set_folder(conn, By(request.created_by, task.now()), request, folder_id)
    return folder_id


async def _say(
    task: TaskContext, conn: AsyncConnection[Any], waiting: records.WaitingFile, text_id: str
) -> None:
    await task.notify(
        conn,
        waiting.person,
        text_id,
        record=waiting.number,
        file=f"{file_name(waiting.reference, records.REFERENCE_CHARS)}.pdf",
    )
