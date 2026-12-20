"""Saving a tax file in Drive and recording it, all Drive work outside the transaction (R-TX6)."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Collection
from dataclasses import dataclass

from invoicebot.kernel.files import kind_of
from invoicebot.kernel.registry import TaskContext
from invoicebot.kernel.storage import Folders
from invoicebot.modules.tax import records

#: The extensions a tax file may be, by content, and the Drive MIME type each is stored as (R-TX6).
_MIME_OF: dict[str, str] = {"pdf": "application/pdf", "jpg": "image/jpeg", "png": "image/png"}
#: The name each kind starts with: ``Guia_11-2026.pdf`` or ``Constancia_11-2026.pdf``, ``Devolucion_...``.
_STEM_OF: dict[str, str] = {"guide": "Guia", "proof": "Constancia", "refund": "Devolucion"}
_YEAR_FOLDER = "Impuestos {year}"


@dataclass(frozen=True)
class Uploaded:
    """A tax file already put in Drive, before it is recorded."""

    kind: str
    drive_id: str
    name: str


def _stem(kind: str, year: int, month: int) -> str:
    """The name without extension of the month's file of ``kind``."""
    return f"{_STEM_OF[kind]}_{month:02d}-{year}"


def _free_name(taken: set[str], stem: str, ext: str) -> str:
    """The first unused name for the file: the plain one, then ``_2``, ``_3`` and so on (R-TX6)."""
    base = f"{stem}.{ext}"
    if base not in taken:
        return base
    number = 2
    while f"{stem}_{number}.{ext}" in taken:
        number += 1
    return f"{stem}_{number}.{ext}"


def _check_kind(kind: str, refund_id: int | None) -> None:
    """Refuse a kind that does not match whether the file belongs to a refund."""
    if kind == "refund" and refund_id is None:
        raise ValueError("a refund file needs its refund")
    if kind != "refund" and refund_id is not None:
        raise ValueError("only a refund file joins a refund")


async def upload(
    folders: Folders,
    folder_id: str,
    year: int,
    month: int,
    kind: str,
    data: bytes,
) -> Uploaded:
    """Put ``data`` as the month's ``kind`` file in Drive and return it (R-TX6, R-TX8).

    Raises:
        ValueError: ``data`` is not a PDF, JPG or PNG.
        StorageUnavailable: Drive failed.
    """
    ext = kind_of(data)
    if ext not in _MIME_OF:
        raise ValueError(f"not a PDF, JPG or PNG: {ext!r}")
    year_folder = await folders.ensure_folder(folder_id, _YEAR_FOLDER.format(year=year))
    taken = {item.name for item in await folders.children(year_folder) if not item.is_folder}
    name = _free_name(taken, _stem(kind, year, month), ext)
    drive_id = await folders.put_file(year_folder, name, data, _MIME_OF[ext])
    return Uploaded(kind, drive_id, name)


async def find_same(  # noqa: PLR0913 - the same file coordinates as upload, plus the ids already used
    folders: Folders,
    folder_id: str,
    year: int,
    month: int,
    kind: str,
    data: bytes,
    taken_ids: Collection[str],
) -> Uploaded | None:
    """Return the month's ``kind`` file in Drive that has these very bytes, or None (R-TX6).

    It is the file an earlier, unrecorded attempt left there, so filing again makes no ``_2`` copy.
    ``taken_ids`` are the files already used by this attempt.

    Raises:
        StorageUnavailable: Drive failed.
    """
    year_folder = await folders.ensure_folder(folder_id, _YEAR_FOLDER.format(year=year))
    checksum = hashlib.md5(data, usedforsecurity=False).hexdigest()  # as Drive reports
    name = re.compile(rf"{re.escape(_stem(kind, year, month))}(_\d+)?\.{kind_of(data)}")
    for item in await folders.children(year_folder):
        if item.md5 == checksum and item.id not in taken_ids and name.fullmatch(item.name):
            return Uploaded(kind, item.id, item.name)
    return None


async def record(
    conn: records.Conn,
    uploaded: Uploaded,
    person: str,
    *,
    year: int,
    month: int,
    refund_id: int | None = None,
) -> None:
    """Record ``uploaded`` for the month or ``refund_id``.

    Raises:
        ValueError: ``uploaded.kind`` does not match ``refund_id``.
    """
    _check_kind(uploaded.kind, refund_id)
    if refund_id is not None:
        await records.add_file(
            conn, uploaded.kind, uploaded.drive_id, uploaded.name, person, refund_id=refund_id
        )
    else:
        mid = await records.month_id(conn, year, month)
        await records.add_file(conn, uploaded.kind, uploaded.drive_id, uploaded.name, person, month_id=mid)


async def save(  # noqa: PLR0913 - the plan fixes this signature (R-TX6)
    task: TaskContext,
    folders: Folders,
    folder_id: str,
    year: int,
    month: int,
    kind: str,
    data: bytes,
    person: str,
    *,
    refund_id: int | None = None,
) -> str:
    """Save ``data`` as the month's ``kind`` file in Drive and record it; return its name (R-TX6, R-TX8).

    The Drive calls run before the transaction that records the file, so a Drive failure stores nothing.
    A refund file belongs to ``refund_id`` instead of the month.

    Raises:
        ValueError: ``data`` is not a PDF, JPG or PNG, or the kind does not match ``refund_id``.
        StorageUnavailable: Drive failed; nothing is recorded.
    """
    _check_kind(kind, refund_id)
    uploaded = await upload(folders, folder_id, year, month, kind, data)
    async with task.transaction() as conn:
        await record(conn, uploaded, person, year=year, month=month, refund_id=refund_id)
    return uploaded.name
