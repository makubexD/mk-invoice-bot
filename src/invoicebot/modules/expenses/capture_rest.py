"""File what an expense does not hold yet of a captured receipt besides its PDF: the photos and the XML.

They go with the invoice wherever it is filed (E-D882): at the opening, when the receipt joins an expense
that waits for its invoice (R-G63, R-G20) and when the PDF arrives late (D260). Only the list of Drive
files the reader uploaded (``kernel/capture_lookup``) and Gastos's own copy of the photo are read.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import PurePath
from typing import Any

from psycopg import AsyncConnection

from invoicebot.kernel import capture_lookup
from invoicebot.kernel.capture_lookup import CapturedDriveFile
from invoicebot.kernel.storage import SignInNeeded, StorageRefused
from invoicebot.modules.expenses import api, capture_store, drive, expenses, names, rights
from invoicebot.modules.expenses.records import Document, ExpensesEnv

Conn = AsyncConnection[Any]

logger = logging.getLogger(__name__)

#: The reader names every photo it uploads ``.jpg`` (``sinks/drive_files.py``).
_READER_PHOTO_EXT = "jpg"
_XML_EXT = "xml"


@dataclass(frozen=True)
class Receipt:
    """The captured receipt whose files are filed: capture's invoice, its number, who it is filed for."""

    invoice_id: int
    doc: str
    person: str


@dataclass(frozen=True)
class _Extra:
    """A file of the receipt that goes with its invoice: a photo or the XML (E-D882).

    ``source`` is the reader's Drive file, to move; ``data`` is Gastos's own copy, to upload when there is
    no such file or it cannot be moved. One of the two is always there.
    """

    label: str | None
    name: str
    ext: str
    source: CapturedDriveFile | None
    data: bytes | None = None


async def reader_files(env: ExpensesEnv, conn: Conn, invoice_id: int) -> list[CapturedDriveFile]:
    """Return the Drive files the reader uploaded for the receipt that Gastos may move (E-D882)."""
    files = await capture_lookup.drive_files(conn, invoice_id)
    return [file for file in files if drive.may_move(env.settings, file)]


def first_of(files: Sequence[CapturedDriveFile], kind: str) -> CapturedDriveFile | None:
    """Return the first of ``files`` of that kind, or None."""
    return next((file for file in files if file.kind == kind), None)


async def file_rest(env: ExpensesEnv, conn: Conn, receipt: Receipt, expense_id: int, now: datetime) -> None:
    """File the receipt's photos and XML on the expense, each once (E-D882, D260).

    Called after the receipt's PDF is filed, in the same transaction. The reader's Drive file moves into
    the expense's folder, a photo as ``Foto_<document>.jpg``, the XML under its own name; a photo keeps
    the label that says it stands in for a missing PDF. A file that is gone, or that Drive refuses to
    move, is left out and nothing is raised: raised, it would undo the invoice filed in the same
    transaction on every run. A failure a retry may fix is raised, as is a sign-in the account needs.

    The reader's first photo is not filed on an expense that carries Gastos's copy of it (D260): the
    receipt is marked, when Gastos holds its row, and the capture task takes that photo out of the tray.
    The caller holds ``env.lock``.
    """
    files = await reader_files(env, conn, receipt.invoice_id)
    documents = await expenses.documents(conn, expense_id)
    if _has_own_photo(documents, files) and _first_photo(files) is not None:
        await capture_store.mark_move(conn, receipt.invoice_id)
    refused = []
    for extra in await _extras(env, receipt, files, documents):
        try:
            await api.file_document(
                conn,
                rights.OWNER_AREAS,
                env,
                person=receipt.person,
                expense_id=expense_id,
                kind="other",
                label=extra.label,
                data=extra.data,
                ext=extra.ext,
                mime=drive.mime_of(extra.ext),
                invoice=None,
                now=now,
                move_from=extra.source,
                file_name=extra.name,
            )
        except api.NoFileToSave:
            logger.debug("receipt %s: %s is gone from Drive, not filed", receipt.invoice_id, extra.name)
        except SignInNeeded:
            raise
        except StorageRefused:
            refused.append(extra.name)
    if refused:
        logger.warning("receipt %s: Drive refused its files %s; not filed", receipt.invoice_id, refused)


def _first_photo(files: Sequence[CapturedDriveFile]) -> CapturedDriveFile | None:
    """Return the reader's file of the receipt's first photo, or None."""
    return next(
        (file for file in files if file.kind == capture_lookup.PHOTO_KIND and file.position == 0), None
    )


def _has_own_photo(documents: Sequence[Document], files: Sequence[CapturedDriveFile]) -> bool:
    """Say whether the expense carries a photo that is none of the reader's ``files`` (D260).

    That photo was uploaded from Gastos's copy, which is the receipt's first photo.
    """
    reader = {file.file_id for file in files}
    return any(
        d.label == names.PHOTO_LABEL and d.file_id is not None and d.file_id not in reader for d in documents
    )


async def _extras(
    env: ExpensesEnv, receipt: Receipt, files: Sequence[CapturedDriveFile], documents: Sequence[Document]
) -> list[_Extra]:
    """Return the receipt's photos and XML that the expense does not hold yet, photos first (E-D882).

    A photo is named after its place among the receipt's photos, so a repeated run asks for the same
    name. Gastos's copy of the photo, which only a receipt with no PDF has (D260), backs the first one,
    and only while the expense carries no photo: it is never uploaded twice. Nor is the reader's first
    photo filed beside that copy.
    """
    copy = None
    if not any(document.label == names.PHOTO_LABEL for document in documents):
        copy = await asyncio.to_thread(drive.read_captured_photo, env.data_dir, receipt.invoice_id)
    photos = {file.position: file for file in files if file.kind == capture_lookup.PHOTO_KIND}
    if _has_own_photo(documents, files):
        photos.pop(0, None)
    extras = []
    for position in sorted({0, *photos} if copy is not None else photos):
        data, ext = copy if copy is not None and position == 0 else (None, _READER_PHOTO_EXT)
        name = names.photo_file_name(receipt.doc, position + 1, ext)
        extras.append(_Extra(names.PHOTO_LABEL, name, ext, photos.get(position), data))
    xml = first_of(files, capture_lookup.XML_KIND)
    if xml is not None:
        # Labelled by its own name, as a file that came by mail is.
        extras.append(_Extra(names.clean_label(PurePath(xml.name).stem) or None, xml.name, _XML_EXT, xml))
    held = {document.file_id for document in documents}
    return [extra for extra in extras if extra.source is None or extra.source.file_id not in held]
