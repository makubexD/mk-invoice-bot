"""Saving a tax file in Drive and recording it, all Drive work outside the transaction (R-TX6)."""

from __future__ import annotations

from invoicebot.kernel.files import kind_of
from invoicebot.kernel.registry import TaskContext
from invoicebot.kernel.storage import Folders
from invoicebot.modules.tax import records

#: The extensions a tax file may be, by content, and the Drive MIME type each is stored as (R-TX6).
_MIME_OF: dict[str, str] = {"pdf": "application/pdf", "jpg": "image/jpeg", "png": "image/png"}
#: The name each kind starts with: ``Guia_11-2026.pdf`` or ``Constancia_11-2026.pdf``, ``Devolucion_...``.
_STEM_OF: dict[str, str] = {"guide": "Guia", "proof": "Constancia", "refund": "Devolucion"}
_YEAR_FOLDER = "Impuestos {year}"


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
    if kind == "refund" and refund_id is None:
        raise ValueError("a refund file needs its refund")
    if kind != "refund" and refund_id is not None:
        raise ValueError("only a refund file joins a refund")
    ext = kind_of(data)
    if ext not in _MIME_OF:
        raise ValueError(f"not a PDF, JPG or PNG: {ext!r}")
    year_folder = await folders.ensure_folder(folder_id, _YEAR_FOLDER.format(year=year))
    taken = {item.name for item in await folders.children(year_folder) if not item.is_folder}
    name = _free_name(taken, _stem(kind, year, month), ext)
    drive_id = await folders.put_file(year_folder, name, data, _MIME_OF[ext])
    async with task.transaction() as conn:
        if refund_id is not None:
            await records.add_file(conn, kind, drive_id, name, person, refund_id=refund_id)
        else:
            mid = await records.month_id(conn, year, month)
            await records.add_file(conn, kind, drive_id, name, person, month_id=mid)
    return name
