"""The storage ports a module is given for files and spreadsheets (R-G2); standard library only.

The Google implementations live outside the modules, so a module never imports Google code.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Annotated, Protocol

from pydantic import Field

from invoicebot.config.models import SHEETS_TAB_MAX_CHARS, SHEETS_TAB_PATTERN

#: A tab title Sheets accepts, as capture's sheet sink checks it (R-6.2).
SheetTab = Annotated[str, Field(min_length=1, max_length=SHEETS_TAB_MAX_CHARS, pattern=SHEETS_TAB_PATTERN)]

#: The Drive folder of a month's purchases, under ``Facturas/<YYYY>/<MM>/`` (R-G9).
#: Mailed files are filed here, so the catalog load never reads it (R-G20, E-D093).
PURCHASES_FOLDER = "Compras - Pagos"
#: Inside it, where capture's reader files a receipt until Gastos registers it (E-D882).
INBOX_FOLDER = "00_Por registrar"
#: Inside it, where the files of a receipt that is no expense end up (E-D882).
NO_EXPENSE_FOLDER = "00_No es gasto"

#: One spreadsheet cell: a number, text, or empty.
type Cell = str | Decimal | None


class StorageUnavailable(Exception):
    """A Google call failed in a way a retry may fix."""


class StorageRefused(StorageUnavailable):
    """A failure no retry fixes, such as a 403 or a 404.

    A subclass, so a caller that only answers a person treats both alike; a job that retries catches it first.
    """


class SignInNeeded(StorageRefused):
    """The account has to be signed in again: nothing is wrong with what was asked for."""


class FileGone(StorageRefused):
    """The file is not there any more: deleted, or in the bin (E-D882)."""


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

    async def create_spreadsheet(self, folder_id: str, name: str) -> str:
        """Create the empty spreadsheet ``name`` in ``folder_id`` and return its id (R-E37).

        An entry of that name already there is returned, so a retried call makes no second file.
        """
        ...

    async def put_file(self, folder_id: str, name: str, data: bytes, mime: str) -> str:
        """Create the file ``name`` in ``folder_id`` and return its id."""
        ...

    async def replace_file(self, file_id: str, data: bytes, mime: str) -> None:
        """Give the file new content under the same id (R-Q30). Pass only a file the bot created (R-G10)."""
        ...

    async def look(self, file_id: str) -> FileFacts | None:
        """Return the facts of the folder or file, or None when it is in the bin; never write (R-A20)."""
        ...

    async def read_file(self, file_id: str, max_bytes: int) -> bytes:
        """Return the file's bytes, reading no further than one byte past ``max_bytes`` (R-W19).

        A longer result than ``max_bytes`` is how the caller knows the file is over it.
        """
        ...

    async def copy_file(self, file_id: str, folder_id: str, name: str) -> str:
        """Copy the file into ``folder_id`` as ``name`` and return the copy's id (R-Q13).

        A file of that name already there is kept, so a retried call makes no second copy.
        """
        ...

    async def rename_folder(self, folder_id: str, name: str) -> None:
        """Rename a folder (R-Q13). Pass only a folder the bot created (R-G10)."""
        ...

    async def move_file(self, file_id: str, folder_id: str, name: str) -> str:
        """Move the file into ``folder_id`` as ``name`` and return the name it has there (E-D882).

        A file already in ``folder_id`` is left as it is, whatever its name, and that name is returned, so
        a repeated call changes nothing. Pass only a file the bot saved (R-G10).

        Raises:
            FileGone: the file does not exist or is in the bin.
        """
        ...

    async def trash_file(self, file_id: str) -> None:
        """Move the file to the bin, where Drive keeps it for a while (E-D882).

        Pass only a file the bot saved, and only one whose bytes another file still holds (R-G10), or
        the page of a refused tax refund resolution that no record holds (E-D884).
        """
        ...


class SheetValues(Protocol):
    """Spreadsheet cells. Every failure a retry may fix raises ``StorageUnavailable``."""

    async def tabs(self, spreadsheet_id: str) -> list[str]:
        """Return the title of every tab, in the spreadsheet's order (R-A20)."""
        ...

    async def add_tab(self, spreadsheet_id: str, tab: str) -> None:
        """Add an empty tab named ``tab``, which the spreadsheet does not have yet (R-G37)."""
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

    async def insert_row(self, spreadsheet_id: str, tab: str, row: int, values: Sequence[Cell]) -> None:
        """Insert one row at ``row`` and write ``values`` raw from column A, in one request (R-G15).

        The row that was at ``row`` and every row under it move one down. Both happen or neither, and the
        new row takes the format of the row above it. A call whose answer was lost may have been applied:
        the caller reads the row before it calls again.
        """
        ...

    async def replace_tab(self, spreadsheet_id: str, tab: str, rows: Sequence[Sequence[Cell]]) -> None:
        """Make ``rows``, from A1, all the tab holds: every other cell is left empty."""
        ...

    async def hide_row(self, spreadsheet_id: str, tab: str, row: int) -> None:
        """Hide the row numbered ``row``; its values stay."""
        ...

    async def export_tab_pdf(self, spreadsheet_id: str, tab: str) -> bytes:
        """Return the one tab as a PDF; a file over the size cap raises ``StorageRefused`` (R-Q13)."""
        ...

    async def read_named(self, spreadsheet_id: str, name: str) -> list[list[Cell]]:
        """Return the named range's rows, as ``read`` types them (R-Q13).

        Empty cells at the end of a row, and empty rows at the end of the range, are left out.
        """
        ...

    async def write_named(self, spreadsheet_id: str, name: str, rows: Sequence[Sequence[Cell]]) -> None:
        """Make ``rows``, raw from the range's first cell, all the named range holds (R-Q13)."""
        ...
