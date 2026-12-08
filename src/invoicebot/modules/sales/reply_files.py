"""The files a customer's reply brought (R-Q38): recorded with the reply, filed in ``2_Pagos`` after.

Their names and bytes are a stranger's: the name is cleaned and the content decides what is kept.
"""

from __future__ import annotations

import logging
from pathlib import PurePosixPath
from typing import Any, Final

from psycopg import AsyncConnection
from psycopg.types.json import Jsonb

from invoicebot.kernel import numbers
from invoicebot.kernel.mail import CompanyMail
from invoicebot.kernel.registry import TaskContext
from invoicebot.kernel.storage import StorageRefused, StorageUnavailable
from invoicebot.modules.catalog import api as catalog_api
from invoicebot.modules.expenses import api as expenses_api
from invoicebot.modules.sales import drive, ids, records
from invoicebot.modules.sales.evidence import PAYMENTS_FOLDER

logger = logging.getLogger(__name__)

#: The most files of one reply that are kept.
MAX_FILES: Final = 5
_NAME_MAX: Final = 80
_SUFFIXES: Final = frozenset({".pdf", ".jpg", ".jpeg", ".png"})
_SIGNATURES: Final = ((b"%PDF-", "pdf"), (b"\xff\xd8\xff", "jpg"), (b"\x89PNG\r\n\x1a\n", "png"))

_WAITING_SQL = """
    SELECT id, quote_id, message_id, attachments FROM sales_events
    WHERE kind = 'reply' AND EXISTS (
        SELECT 1 FROM jsonb_array_elements(attachments) AS file WHERE file->>'file_id' IS NULL
    )
    ORDER BY id
"""
_SET_SQL = "UPDATE sales_events SET attachments = %s WHERE id = %s"

#: ``part`` is the file's place among the message's files; ``file_id`` is None until it is in Drive.
type File = dict[str, Any]


def kind_of(data: bytes) -> str | None:
    """The extension of a PDF or a photo, told by its first bytes; None for anything else."""
    return next((ext for start, ext in _SIGNATURES if data.startswith(start)), None)


def clean_name(name: str) -> str:
    """A file name with no path in it, short enough to show."""
    path = PurePosixPath(name.replace("\\", "/"))
    stem = path.stem.lstrip(". ")[:_NAME_MAX] or "adjunto"
    return f"{stem}{path.suffix[:6]}"


def listed(names: tuple[str, ...]) -> list[File]:
    """What a reply records of its files: those named as a PDF or a photo."""
    found = [
        {"part": part, "name": clean_name(name), "file_id": None}
        for part, name in enumerate(names)
        if PurePosixPath(name).suffix.lower() in _SUFFIXES
    ]
    return found[:MAX_FILES]


async def file_waiting(task: TaskContext, files: drive.Files, mail: CompanyMail) -> None:
    """Save every reply file not yet in Drive; one that fails is told once and tried again."""
    async with task.transaction() as conn:
        waiting = await (await conn.execute(_WAITING_SQL)).fetchall()
    for event_id, quote_id, message_id, attachments in waiting:
        try:
            await _file(files, mail, (event_id, quote_id, message_id), attachments)
        except (StorageUnavailable, StorageRefused) as err:
            logger.warning("sales reply %d: files not saved: %s", event_id, type(err).__name__)
            async with task.transaction() as conn:
                await _tell(task, conn, event_id, quote_id, attachments)


async def _file(
    files: drive.Files, mail: CompanyMail, event: tuple[int, int, str], attachments: list[File]
) -> None:
    event_id, quote_id, message_id = event
    async with files.turns.of(quote_id):
        found = await mail.attachments(message_id)
        if not found:
            raise StorageRefused("the mail's files could not be read")
        async with files.transaction() as conn:
            quote = await records.get_quote(conn, quote_id)
            if quote is None:
                return
            customer = await catalog_api.get_customer(conn, frozenset({ids.AREA}), quote.customer_id)
        folder_id = quote.folder_id or await files.folders.ensure_folder(
            files.operations_folder_id,
            numbers.folder_name(quote.number, "" if customer is None else customer.short_name),
        )
        inside = await files.folders.ensure_folder(folder_id, PAYMENTS_FOLDER)
        kept: list[File] = []
        for file in attachments:
            data = found[file["part"]].data if file["part"] < len(found) else b""
            # One that is not what its name says is dropped.
            if file["file_id"] is None:
                if (ext := kind_of(data)) is None:
                    continue
                # The saved name ends as its content says: "IMG.JPG" is a "jpg".
                name = f"{PurePosixPath(file['name']).stem}.{ext}"
                file_id, _ = await expenses_api.save_once(files.folders, inside, name, data, ext)
                file = {**file, "name": name, "file_id": file_id}
            kept.append(file)
        async with files.transaction() as conn:
            await records.set_folder(conn, quote_id, folder_id)
            await conn.execute(_SET_SQL, (Jsonb(kept), event_id))


async def _tell(
    task: TaskContext, conn: AsyncConnection[Any], event_id: int, quote_id: int, attachments: list[File]
) -> None:
    """VE-098 to the creator, once for each file that waits."""
    new = [file for file in attachments if file["file_id"] is None and not file.get("told")]
    quote = await records.get_quote(conn, quote_id)
    if quote is None or not new:
        return
    for file in new:
        await task.notify(conn, quote.created_by, "VE-098", record=quote.number, file=file["name"])
    marked = [{**file, "told": True} for file in attachments]
    await conn.execute(_SET_SQL, (Jsonb(marked), event_id))
