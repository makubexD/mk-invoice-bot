"""Filing the attachments of a partner mail in the operation's ``5_Correos`` (R-PD11).

Names and bytes come from a stranger: only PDFs and images whose bytes agree with their type and fit
the size limit are saved, under the operation's own folder. A Drive or mailbox failure leaves the row
for the next run, and ``reuse_same`` makes a retry save nothing twice.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Final

from psycopg import AsyncConnection

from invoicebot.kernel import numbers, sale_folder
from invoicebot.kernel.files import MediaFile, agrees
from invoicebot.kernel.mail import CompanyMail
from invoicebot.kernel.registry import TaskContext
from invoicebot.kernel.storage import Folders, StorageUnavailable
from invoicebot.modules.catalog import api as catalog_api
from invoicebot.modules.partner import store

logger = logging.getLogger(__name__)

#: The catalog view a periodic task reads customers with, as sales and exports mail do.
_ADMIN: Final = frozenset({"admin"})
#: The extension kept for each declared type; its bytes must agree (R-PD11).
_EXTENSIONS: Final[Mapping[str, str]] = {
    "application/pdf": "pdf",
    "image/jpeg": "jpg",
    "image/png": "png",
}
#: The MIME type each kept extension is stored as.
_MIMES: Final[Mapping[str, str]] = {"pdf": "application/pdf", "jpg": "image/jpeg", "png": "image/png"}
#: The word a mailed file is named with, as exports mail uses.
_WORD: Final = "correo"

Conn = AsyncConnection[Any]


@dataclass(frozen=True)
class Filed:
    """The Drive names a mail saved and the names of the files left out (R-PD11)."""

    saved: tuple[str, ...]
    left_out: tuple[str, ...]


@dataclass(frozen=True)
class FilesSeams:
    """Drive and the company mailbox, for filing a partner mail's attachments (R-PD11)."""

    folders: Folders
    company_mail: CompanyMail
    operations_folder_id: str


async def _customer_short_name(conn: Conn, customer_id: int) -> str:
    """The customer's short name through the catalog api, or "" when it cannot be read."""
    try:
        customer = await catalog_api.get_customer(conn, _ADMIN, customer_id)
    except catalog_api.CatalogDenied:
        return ""
    return "" if customer is None else customer.short_name


async def _operation_for(task: TaskContext, operation_id: int) -> tuple[store.Operation, str] | None:
    """The operation and its customer's short name, read in one short transaction (R-PD11)."""
    async with task.transaction() as conn:
        operation = await store.get_operation(conn, operation_id)
        if operation is None:
            return None
        return operation, await _customer_short_name(conn, operation.customer_id)


def _folder_name(operation: store.Operation, customer: str) -> str:
    """The operation's folder name: ``<OP number>_<customer>``, or the number alone without a name."""
    return numbers.folder_name(operation.number, customer) if customer else operation.number


def _extension(file: MediaFile) -> str | None:
    """The saved extension of a kept file, or None for another type, too big, or bytes that disagree."""
    ext = _EXTENSIONS.get(file.mime)
    if ext is None or len(file.data) > sale_folder.MAX_BYTES or not agrees(file.data, ext):
        return None
    return ext


async def _file_all(
    folders: Folders,
    root_id: str,
    operation: store.Operation,
    folder_id: str,
    customer: str,
    attachments: tuple[MediaFile, ...],
) -> Filed:
    """Save each kept attachment in ``5_Correos``; list every other one as left out (R-PD11)."""
    saved: list[str] = []
    left_out: list[str] = []
    for file in attachments:
        ext = _extension(file)
        if ext is None:
            left_out.append(file.name)
            continue
        filing = sale_folder.Filing(
            number=operation.number,
            folder_id=folder_id,
            customer=customer,
            subfolder=sale_folder.MAIL,
            word=_WORD,
            ext=ext,
            mime=_MIMES[ext],
        )
        _, name = await sale_folder.save(folders, root_id, filing, file.data, reuse_same=True)
        saved.append(name)
    return Filed(tuple(saved), tuple(left_out))


async def file_mail_attachments(
    task: TaskContext,
    folders: Folders,
    company_mail: CompanyMail,
    operations_folder_id: str,
    row: store.Mail,
) -> Filed | None:
    """Save a filed mail's PDFs and images in the operation's ``5_Correos`` (R-PD11).

    Returns the saved and left-out file names, or None when the row has no operation, the message is gone,
    or Drive or the mailbox cannot be reached; the row is then left for the next run.
    """
    if row.operation_id is None:
        return None
    loaded = await _operation_for(task, row.operation_id)
    if loaded is None:
        return None
    operation, customer = loaded
    try:
        folder_id = operation.folder_id or await folders.ensure_folder(
            operations_folder_id, _folder_name(operation, customer)
        )
        if await company_mail.read(row.message_id) is None:
            return None
        attachments = await company_mail.attachments(row.message_id)
        filed = await _file_all(folders, operations_folder_id, operation, folder_id, customer, attachments)
    except StorageUnavailable as err:
        logger.warning("partner mail %s: attachments not filed: %s", row.message_id, type(err).__name__)
        return None
    if folder_id != operation.folder_id:
        async with task.transaction() as conn:
            await store.set_folder(conn, operation.id, folder_id)
    return filed
