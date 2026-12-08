"""The storage ports a module is given for files and spreadsheets (R-G2); standard library only.

The Google implementations live outside the modules, so a module never imports Google code.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Protocol

#: One spreadsheet cell: a number, text, or empty.
type Cell = str | Decimal | None


class StorageUnavailable(Exception):
    """A Google call failed in a way a retry may fix."""


class StorageRefused(StorageUnavailable):
    """A failure no retry fixes, such as a 403 or a 404.

    A subclass, so a caller that only answers a person treats both alike; a job that retries catches it first.
    """


@dataclass(frozen=True)
class DriveItem:
    """One entry of a Drive folder; ``md5`` is an uploaded file's content checksum, None for the rest."""

    id: str
    name: str
    is_folder: bool
    md5: str | None = None


@dataclass(frozen=True)
class FileFacts:
    """What the signed-in account may do with one folder or file (R-A20).

    ``owned`` is false for a file of a shared drive, which has no owner. ``writable`` means a file can be
    added to a folder, or any other file edited.
    """

    name: str
    is_folder: bool
    owned: bool
    writable: bool


class Folders(Protocol):
    """Drive folders and files. Every failure a retry may fix raises ``StorageUnavailable``."""

    async def child(self, parent_id: str, name: str) -> DriveItem | None:
        """Return the non-trashed entry of ``parent_id`` called exactly ``name``; never create it."""
        ...

    async def children(self, parent_id: str) -> list[DriveItem]:
        """Return every non-trashed entry of ``parent_id``."""
        ...

    async def ensure_folder(self, parent_id: str, name: str) -> str:
        """Return the id of the folder ``name`` in ``parent_id``, creating it when missing."""
        ...

    async def put_file(self, folder_id: str, name: str, data: bytes, mime: str) -> str:
        """Create the file ``name`` in ``folder_id`` and return its id."""
        ...

    async def look(self, file_id: str) -> FileFacts | None:
        """Return the facts of the folder or file, or None when it is in the bin; never write (R-A20)."""
        ...

    async def folder_name(self, folder_id: str) -> str | None:
        """Return the name of the folder, or None when the id is no folder or it is in the bin (R-A20)."""
        ...


class SheetValues(Protocol):
    """Spreadsheet cells. Every failure a retry may fix raises ``StorageUnavailable``."""

    async def tabs(self, spreadsheet_id: str) -> list[str]:
        """Return the title of every tab, in the spreadsheet's order (R-A20)."""
        ...

    async def is_empty(self, spreadsheet_id: str, tab: str) -> bool:
        """Return whether no cell of the whole tab holds a value or a formula; never write (R-A20)."""
        ...

    async def read(
        self,
        spreadsheet_id: str,
        tab: str,
        first_row: int,
        last_row: int | None,
        first_col: str,
        last_col: str,
    ) -> list[list[Cell]]:
        """Return one list per row from ``first_row``, each padded with ``None`` to the column count.

        Numbers come back as ``Decimal``, text as ``str``. ``last_row=None`` reads to the tab's last
        row that holds a value.
        """
        ...

    async def write(
        self, spreadsheet_id: str, tab: str, row: int, first_col: str, values: Sequence[Cell]
    ) -> None:
        """Write ``values`` raw from ``first_col``: a ``str`` stays text, a ``Decimal`` is a number."""
        ...

    async def replace_tab(self, spreadsheet_id: str, tab: str, rows: Sequence[Sequence[Cell]]) -> None:
        """Make ``rows``, from A1, all the tab holds: every other cell is left empty."""
        ...

    async def hide_row(self, spreadsheet_id: str, tab: str, row: int) -> None:
        """Hide the row numbered ``row``; its values stay."""
        ...
