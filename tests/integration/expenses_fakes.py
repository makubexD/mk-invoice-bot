"""In-memory fakes of the storage ports (R-G2): a Drive tree and a spreadsheet grid."""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from typing import Any

from invoicebot.channels.base import Attachment, ChannelName
from invoicebot.kernel.files import FileText, MediaFile, MediaRefused, MediaUnavailable
from invoicebot.kernel.storage import (
    Cell,
    DriveItem,
    FileFacts,
    FileGone,
    StorageRefused,
    StorageUnavailable,
)

ALPHABET_SIZE = 26
#: The ``modules.expenses`` section every expenses test uses; its Drive root is ``FakeFolders("root")``.
SETTINGS: dict[str, Any] = {
    "facturas_folder_id": "root",
    "book": {"spreadsheet_id": "book-sheet-id", "tab": "2026"},
    "account": "synthetic-google",
    "mailbox_account": "synthetic-mailbox",
    "accountants_copy": {"spreadsheet_id": "copy-sheet-id", "tab": "2026"},
}


def column_index(letters: str) -> int:
    """Return the zero-based index of a column name: A is 0, Z is 25, AA is 26."""
    index = 0
    for letter in letters.upper():
        index = index * ALPHABET_SIZE + ord(letter) - ord("A") + 1
    return index - 1


@dataclass
class _Failures:
    """Methods that raise ``StorageUnavailable``, or a subclass, for their next calls."""

    pending: dict[str, int] = field(default_factory=dict)

    errors: dict[str, type[StorageUnavailable]] = field(default_factory=dict)

    def arm(self, method: str, times: int, error: type[StorageUnavailable] = StorageUnavailable) -> None:
        """Make the next ``times`` calls of ``method`` fail with ``error``."""
        self.pending[method] = times
        self.errors[method] = error

    def check(self, method: str) -> None:
        """Raise when ``method`` has a failure left, using one up."""
        if self.pending.get(method, 0) > 0:
            self.pending[method] -= 1
            raise self.errors[method](method)


class FakeFolders:
    """A Drive tree of ``DriveItem`` that implements ``Folders``."""

    def __init__(self, root_id: str = "root") -> None:
        self.root_id = root_id
        self.calls: list[tuple[str, tuple[Any, ...]]] = []
        self.trashed: list[str] = []
        self.facts: dict[str, FileFacts | None] = {}
        self._failures = _Failures()
        self._items: dict[str, list[DriveItem]] = {root_id: []}
        self._data: dict[str, bytes] = {}
        self._next = 0

    def fail(self, method: str, times: int = 1, error: type[StorageUnavailable] = StorageUnavailable) -> None:
        """Make the next ``times`` calls of ``method`` raise ``error``."""
        self._failures.arm(method, times, error)

    def _new_id(self) -> str:
        self._next += 1
        return f"id{self._next:010d}"

    def _find(self, parent_id: str, name: str) -> DriveItem | None:
        return next((item for item in self._items.get(parent_id, []) if item.name == name), None)

    def _folder(self, parent_id: str, name: str) -> str:
        existing = self._find(parent_id, name)
        if existing is not None:
            return existing.id
        folder_id = self._new_id()
        self._items[parent_id].append(DriveItem(folder_id, name, is_folder=True))
        self._items[folder_id] = []
        return folder_id

    def add_top_folder(self, folder_id: str) -> None:
        """Seed an empty folder with a chosen id, outside the root."""
        self._items[folder_id] = []

    def mkdir(self, path: str) -> str:
        """Seed the folders of ``path`` (it starts with the root id) and return the last one's id."""
        root, *names = path.split("/")
        assert root == self.root_id, path
        folder_id = root
        for name in names:
            folder_id = self._folder(folder_id, name)
        return folder_id

    def files_in(self, folder_id: str) -> dict[str, bytes]:
        """Return the name and bytes of each file directly in ``folder_id``."""
        return {
            item.name: self._data[item.id] for item in self._items.get(folder_id, []) if not item.is_folder
        }

    async def read_file(self, file_id: str, max_bytes: int) -> bytes:
        """Return the file's bytes, at most one past ``max_bytes``."""
        self.calls.append(("read_file", (file_id, max_bytes)))
        self._failures.check("read_file")
        return self._data[file_id][: max_bytes + 1]

    async def copy_file(self, file_id: str, folder_id: str, name: str) -> str:
        """Copy a file into ``folder_id``; one of that name already there is kept."""
        self.calls.append(("copy_file", (file_id, folder_id, name)))
        self._failures.check("copy_file")
        existing = self._find(folder_id, name)
        if existing is not None:
            return existing.id
        copy_id = self._new_id()
        self._items[folder_id].append(DriveItem(copy_id, name, is_folder=False))
        self._data[copy_id] = self._data.get(file_id, b"")
        return copy_id

    async def rename_folder(self, folder_id: str, name: str) -> None:
        """Give the folder another name, where it is."""
        self.calls.append(("rename_folder", (folder_id, name)))
        self._failures.check("rename_folder")
        for items in self._items.values():
            for index, item in enumerate(items):
                if item.id == folder_id:
                    items[index] = replace(item, name=name)

    async def look(self, file_id: str) -> FileFacts | None:
        """Return the facts of a seeded folder, or of any other id as a file; ``facts`` overrides."""
        self.calls.append(("look", (file_id,)))
        self._failures.check("look")
        if file_id in self.facts:
            return self.facts[file_id]
        items = [item for children in self._items.values() for item in children]
        name = next((item.name for item in items if item.id == file_id), None)
        is_folder = any(item.id == file_id and item.is_folder for item in items) or file_id in self._items
        return FileFacts(name or file_id, is_folder=is_folder, owned=True, writable=True)

    async def child(self, parent_id: str, name: str) -> DriveItem | None:
        """Return the entry called ``name`` in ``parent_id``, or ``None``."""
        self.calls.append(("child", (parent_id, name)))
        self._failures.check("child")
        return self._find(parent_id, name)

    async def children(self, parent_id: str) -> list[DriveItem]:
        """Return every entry of ``parent_id``."""
        self.calls.append(("children", (parent_id,)))
        self._failures.check("children")
        return list(self._items.get(parent_id, []))

    async def ensure_folder(self, parent_id: str, name: str) -> str:
        """Return the id of the folder ``name`` in ``parent_id``, creating it when missing."""
        self.calls.append(("ensure_folder", (parent_id, name)))
        self._failures.check("ensure_folder")
        return self._folder(parent_id, name)

    async def create_spreadsheet(self, folder_id: str, name: str) -> str:
        """Add an empty spreadsheet; an entry of that name already there is returned."""
        self.calls.append(("create_spreadsheet", (folder_id, name)))
        self._failures.check("create_spreadsheet")
        existing = self._find(folder_id, name)
        if existing is not None:
            return existing.id
        file_id = self._new_id()
        self._items[folder_id].append(DriveItem(file_id, name, is_folder=False))
        self._data[file_id] = b""
        return file_id

    async def replace_file(self, file_id: str, data: bytes, mime: str) -> None:
        """Give the file other bytes under the same id."""
        self.calls.append(("replace_file", (file_id, data, mime)))
        self._failures.check("replace_file")
        self._data[file_id] = data

    async def put_file(self, folder_id: str, name: str, data: bytes, mime: str) -> str:
        """Create a file in ``folder_id`` and return its id."""
        self.calls.append(("put_file", (folder_id, name, data, mime)))
        self._failures.check("put_file")
        file_id = self._new_id()
        checksum = hashlib.md5(data, usedforsecurity=False).hexdigest()
        self._items[folder_id].append(DriveItem(file_id, name, is_folder=False, md5=checksum))
        self._data[file_id] = data
        return file_id

    def folder_of(self, file_id: str) -> str | None:
        """Return the id of the folder that holds ``file_id``, or None when no folder does."""
        return next(
            (parent for parent, items in self._items.items() if any(item.id == file_id for item in items)),
            None,
        )

    async def move_file(self, file_id: str, folder_id: str, name: str) -> str:
        """Move a file into ``folder_id`` as ``name``; one already there keeps its name."""
        self.calls.append(("move_file", (file_id, folder_id, name)))
        self._failures.check("move_file")
        source = self.folder_of(file_id)
        if source is None:
            raise FileGone(file_id)
        item = next(item for item in self._items[source] if item.id == file_id)
        if source == folder_id:
            return item.name
        self._items[source].remove(item)
        self._items[folder_id].append(replace(item, name=name))
        return name

    async def trash_file(self, file_id: str) -> None:
        """Remove the file so ``child`` no longer finds it; record its id in ``trashed``."""
        self.calls.append(("trash_file", (file_id,)))
        self._failures.check("trash_file")
        self.trashed.append(file_id)
        for items in self._items.values():
            items[:] = [item for item in items if item.id != file_id]
        self._data.pop(file_id, None)


class FakeSheet:
    """Spreadsheet grids that implement ``SheetValues``; column A is index 0."""

    def __init__(self) -> None:
        self.grid: dict[tuple[str, str], dict[int, list[Cell]]] = {}
        self.writes: list[tuple[str, str, int, str, tuple[Cell, ...]]] = []
        self.inserts: list[tuple[str, str, int, tuple[Cell, ...]]] = []
        self.after_write: Callable[[], None] | None = None
        self.hidden: list[tuple[str, str, int]] = []
        self.named: dict[tuple[str, str], list[list[Cell]]] = {}
        self._failures = _Failures()

    def fail(self, method: str, times: int = 1) -> None:
        """Make the next ``times`` calls of ``method`` raise ``StorageUnavailable``."""
        self._failures.arm(method, times)

    def seed(self, spreadsheet_id: str, tab: str, row: int, values: Sequence[Cell]) -> None:
        """Set ``row`` of the tab to ``values`` from column A."""
        self.grid.setdefault((spreadsheet_id, tab), {})[row] = list(values)

    async def tabs(self, spreadsheet_id: str) -> list[str]:
        """Return the tabs seeded, written or added here."""
        self._failures.check("tabs")
        return [tab for sheet, tab in self.grid if sheet == spreadsheet_id]

    async def add_tab(self, spreadsheet_id: str, tab: str) -> None:
        """Add an empty grid; a title already there is refused, whatever its case, as Sheets does."""
        self._failures.check("add_tab")
        if any(s == spreadsheet_id and t.casefold() == tab.casefold() for s, t in self.grid):
            raise StorageRefused
        self.grid[(spreadsheet_id, tab)] = {}

    async def is_empty(self, spreadsheet_id: str, tab: str) -> bool:
        """Return whether no cell of the tab holds anything."""
        self._failures.check("is_empty")
        rows = self.grid.get((spreadsheet_id, tab), {})
        return all(cell in (None, "") for row in rows.values() for cell in row)

    async def read(
        self,
        spreadsheet_id: str,
        tab: str,
        first_row: int,
        last_row: int | None,
        first_col: str,
        last_col: str,
    ) -> list[list[Cell]]:
        """Return the rows from ``first_row``, each cut to the columns and padded with ``None``."""
        self._failures.check("read")
        rows = self.grid.get((spreadsheet_id, tab), {})
        last = (
            last_row
            if last_row is not None
            else max((r for r, v in rows.items() if any(c is not None for c in v)), default=first_row - 1)
        )
        first, end = column_index(first_col), column_index(last_col) + 1
        out: list[list[Cell]] = []
        for number in range(first_row, last + 1):
            cells = rows.get(number, [])
            window = cells[first:end]
            out.append(window + [None] * (end - first - len(window)))
        return out

    async def write(
        self, spreadsheet_id: str, tab: str, row: int, first_col: str, values: Sequence[Cell]
    ) -> None:
        """Write ``values`` into ``row`` from ``first_col``, leaving the other columns alone."""
        self._failures.check("write")
        cells = self.grid.setdefault((spreadsheet_id, tab), {}).setdefault(row, [])
        first = column_index(first_col)
        cells.extend([None] * (first + len(values) - len(cells)))
        cells[first : first + len(values)] = values
        self.writes.append((spreadsheet_id, tab, row, first_col, tuple(values)))
        if self.after_write is not None:
            self.after_write()

    async def insert_row(self, spreadsheet_id: str, tab: str, row: int, values: Sequence[Cell]) -> None:
        """Move ``row`` and every row under it one down, then put ``values`` in ``row`` from column A."""
        self._failures.check("insert_row")
        rows = self.grid.setdefault((spreadsheet_id, tab), {})
        moved = {number + 1 if number >= row else number: cells for number, cells in rows.items()}
        moved[row] = list(values)
        self.grid[(spreadsheet_id, tab)] = moved
        self.inserts.append((spreadsheet_id, tab, row, tuple(values)))
        if self.after_write is not None:
            self.after_write()

    async def export_tab_pdf(self, spreadsheet_id: str, tab: str) -> bytes:
        """Return a stand-in PDF that names the tab."""
        self._failures.check("export_tab_pdf")
        return f"%PDF-{spreadsheet_id}/{tab}".encode()

    async def read_named(self, spreadsheet_id: str, name: str) -> list[list[Cell]]:
        """Return what ``write_named`` last put in the range."""
        self._failures.check("read_named")
        return [list(row) for row in self.named.get((spreadsheet_id, name), [])]

    async def write_named(self, spreadsheet_id: str, name: str, rows: Sequence[Sequence[Cell]]) -> None:
        """Make ``rows`` all the named range holds."""
        self._failures.check("write_named")
        self.named[(spreadsheet_id, name)] = [list(row) for row in rows]

    async def replace_tab(self, spreadsheet_id: str, tab: str, rows: Sequence[Sequence[Cell]]) -> None:
        """Make ``rows``, from row 1, all the tab holds."""
        self._failures.check("replace_tab")
        self.grid[(spreadsheet_id, tab)] = {number: list(row) for number, row in enumerate(rows, start=1)}

    async def hide_row(self, spreadsheet_id: str, tab: str, row: int) -> None:
        """Record the hidden row; its values stay."""
        self._failures.check("hide_row")
        self.hidden.append((spreadsheet_id, tab, row))


class NewFileSheets(FakeSheet):
    """A ``FakeSheet`` where a spreadsheet nobody wrote yet has its one empty tab, as Sheets makes it."""

    async def tabs(self, spreadsheet_id: str) -> list[str]:
        """Return the tabs, or the one a new file has."""
        return await super().tabs(spreadsheet_id) or ["Hoja 1"]


class FakeMedia:
    """A ``Media`` that returns the files put by ``media_ref``, and fails on demand."""

    def __init__(self) -> None:
        self.reads: list[str] = []
        self._files: dict[str, MediaFile] = {}
        self._failures = 0
        self._refused = False

    def put(self, media_ref: str, data: bytes, mime: str, name: str) -> None:
        """Seed the file ``media_ref`` resolves to."""
        self._files[media_ref] = MediaFile(data=data, mime=mime, name=name)

    def fail(self, times: int = 1, *, refused: bool = False) -> None:
        """Make the next ``times`` reads raise ``MediaUnavailable``, or ``MediaRefused`` when ``refused``."""
        self._failures = times
        self._refused = refused

    async def read(self, channel: ChannelName, attachment: Attachment) -> MediaFile:
        """Return the seeded file, or fail while a failure is armed."""
        self.reads.append(attachment.media_ref)
        if self._failures > 0:
            self._failures -= 1
            raise MediaRefused(channel) if self._refused else MediaUnavailable(channel)
        return self._files[attachment.media_ref]


class FakeReader:
    """A ``FileReader`` that maps a file's bytes to its text."""

    def __init__(self, texts: dict[bytes, FileText]) -> None:
        self._texts = texts
        self.calls = 0
        self.mimes: list[str] = []

    async def read(self, file: MediaFile) -> FileText:
        """Return the text mapped to ``file.data``, or an empty one."""
        self.calls += 1
        self.mimes.append(file.mime)
        return self._texts.get(file.data, FileText(""))
