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
from invoicebot.kernel.files import kind_of
from invoicebot.kernel.log import error_where
from invoicebot.kernel.mail import CompanyMail
from invoicebot.kernel.registry import TaskContext, TaskDegraded
from invoicebot.kernel.shown import file_name
from invoicebot.kernel.storage import SignInNeeded, StorageRefused, StorageUnavailable
from invoicebot.modules.catalog import api as catalog_api
from invoicebot.modules.expenses import api as expenses_api
from invoicebot.modules.sales import drive, ids, records
from invoicebot.modules.sales.evidence import PAYMENTS_FOLDER

logger = logging.getLogger(__name__)

#: The most files of one reply that are kept.
MAX_FILES: Final = 5
_NAME_MAX: Final = 80
_SHOWN_NAME: Final = 60
#: The failed runs after which a reply's files are given up, as Embarques does.
_MAX_ATTEMPTS: Final = 10
_SUFFIXES: Final = frozenset({".pdf", ".jpg", ".jpeg", ".png"})

_WAITING_SQL = """
    SELECT id, quote_id, message_id, attachments FROM sales_events
    WHERE kind = 'reply' AND EXISTS (
        SELECT 1 FROM jsonb_array_elements(attachments) AS file
        WHERE file->>'file_id' IS NULL AND file->>'given_up' IS NULL
            AND coalesce((file->>'retry_at')::timestamptz <= now(), true)
    )
    ORDER BY id
"""
_SET_SQL = "UPDATE sales_events SET attachments = %s WHERE id = %s"
#: A minute longer after each failure, as Embarques waits: ten tries take about 45 minutes.
_RETRY_AT_SQL = "SELECT (now() + %s * interval '1 minute')::text"

#: ``part`` is the file's place among the message's files; ``file_id`` is None until it is in Drive.
type File = dict[str, Any]


def clean_name(name: str) -> str:
    """A file name with no path in it, short enough to show."""
    path = PurePosixPath(name.replace("\\", "/"))
    stem = path.stem.lstrip(". ")[:_NAME_MAX] or "adjunto"
    return f"{stem}{path.suffix[:6]}"


def shown_name(file: File) -> str:
    """A stranger's file name as a chat may show it: cut, its links broken (R-I5)."""
    return file_name(file["name"], _SHOWN_NAME)


def listed(names: tuple[str, ...]) -> list[File]:
    """What a reply records of its files: those named as a PDF or a photo."""
    found = [
        {"part": part, "name": clean_name(name), "file_id": None}
        for part, name in enumerate(names)
        if PurePosixPath(name).suffix.lower() in _SUFFIXES
    ]
    return found[:MAX_FILES]


async def file_waiting(
    task: TaskContext, files: drive.Files, mail: CompanyMail, admins: tuple[str, ...]
) -> None:
    """Save every reply file not yet in Drive; one that fails is told once and tried again.

    A refusal, or ``_MAX_ATTEMPTS`` failures, gives the files up and tells the creator and the
    ``admins``. A lost sign-in counts as no failure, but it does not pass unseen.

    Raises:
        TaskDegraded: a sign-in is lost, or a reply failed in a way that is not storage, after the
            others were tried; the supervisor then alerts the admins when it goes on.
    """
    async with task.transaction() as conn:
        waiting = await (await conn.execute(_WAITING_SQL)).fetchall()
    signed_out = False
    broken = 0
    for event_id, quote_id, message_id, attachments in waiting:
        try:
            await _file(files, mail, (event_id, quote_id, message_id), attachments)
        except (StorageUnavailable, StorageRefused) as err:
            logger.warning("sales reply %d: files not saved: %s", event_id, type(err).__name__)
            tries = max(file.get("tries", 0) for file in attachments)
            final = False
            if isinstance(err, SignInNeeded):
                signed_out = True
            else:
                tries += 1
                final = isinstance(err, StorageRefused) or tries >= _MAX_ATTEMPTS
            async with task.transaction() as conn:
                if final:
                    await _give_up(task, conn, (event_id, quote_id), attachments, admins)
                else:
                    await _tell(task, conn, (event_id, quote_id), attachments, tries)
        except Exception as err:
            # The job runner's boundary: one bad reply must not stop the ones behind it.
            broken += 1
            logger.error(
                "sales reply %d: files not filed: %s at %s", event_id, type(err).__name__, error_where(err)
            )
    if signed_out or broken:
        reasons = ["Drive or the mailbox needs signing in"] * signed_out + [
            f"{broken} reply(ies) cannot be filed"
        ] * bool(broken)
        raise TaskDegraded("; ".join(reasons))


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
        for index, file in enumerate(attachments):
            data = found[file["part"]].data if file["part"] < len(found) else b""
            # One that is not what its name says is dropped.
            if file["file_id"] is None:
                if (ext := kind_of(data)) is None:
                    continue
                # The saved name ends as its content says: "IMG.JPG" is a "jpg".
                name = f"{PurePosixPath(file['name']).stem}.{ext}"
                file_id, _ = await expenses_api.save_once(files.folders, inside, name, data, ext)
                file = {**file, "name": name, "file_id": file_id}
                # Recorded at once: a later file that fails must not report this one as unsaved.
                attachments[index] = file
                async with files.transaction() as conn:
                    await conn.execute(_SET_SQL, (Jsonb(attachments), event_id))
            kept.append(file)
        async with files.transaction() as conn:
            await records.set_folder(conn, quote_id, folder_id)
            await conn.execute(_SET_SQL, (Jsonb(kept), event_id))


async def _tell(
    task: TaskContext,
    conn: AsyncConnection[Any],
    event: tuple[int, int],
    attachments: list[File],
    tries: int,
) -> None:
    """Record the failures so far; VE-098 to the creator, once for each file that waits."""
    event_id, quote_id = event
    quote = await records.get_quote(conn, quote_id)
    if quote is None:
        return
    row = await (await conn.execute(_RETRY_AT_SQL, (tries,))).fetchone()
    retry_at = None if row is None else row[0]
    marked: list[File] = []
    for file in attachments:
        if file["file_id"] is None:
            if not file.get("told"):
                await task.notify(
                    conn,
                    quote.created_by,
                    "VE-098",
                    record=quote.number,
                    file=shown_name(file),
                )
            file = {**file, "told": True, "tries": tries, "retry_at": retry_at}
        marked.append(file)
    await conn.execute(_SET_SQL, (Jsonb(marked), event_id))


async def _give_up(
    task: TaskContext,
    conn: AsyncConnection[Any],
    event: tuple[int, int],
    attachments: list[File],
    admins: tuple[str, ...],
) -> None:
    """VE-190 for each file that waits, to the creator and the admins; none is tried again."""
    event_id, quote_id = event
    quote = await records.get_quote(conn, quote_id)
    if quote is None:
        return
    marked: list[File] = []
    for file in attachments:
        if file["file_id"] is None:
            for person in dict.fromkeys((quote.created_by, *admins)):
                await task.notify(conn, person, "VE-190", record=quote.number, file=shown_name(file))
            file = {**file, "given_up": True}
        marked.append(file)
    await conn.execute(_SET_SQL, (Jsonb(marked), event_id))
