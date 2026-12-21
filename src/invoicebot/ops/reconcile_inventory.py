"""Read-only inventory of the old Drive tree for the reconciliation (R-9.16).

The command is a one-off ops task: it walks the year folders of ``Empresa/Facturas``, and
``Empresa/EECC`` and ``Empresa/Exportaciones``, records each file in ``reconcile_inventory`` and
optionally writes ``reconcile_inventory.csv`` to a Drive folder. It never moves, renames or changes
an old file.
"""

from __future__ import annotations

import csv
import io
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from collections.abc import Set as AbstractSet
from dataclasses import dataclass
from typing import Any, Protocol

from psycopg import AsyncConnection

from invoicebot.config.models import GOOGLE_DRIVE_ROOT_ID
from invoicebot.erp_google.drive_walk import WalkedFile
from invoicebot.ops.reconcile_names import parse_name
from invoicebot.text import escape_formula

#: Folder names of the old tree (one-off command, so constants instead of settings).
COMPANY_FOLDER = "Empresa"
FACTURAS_FOLDER = "Facturas"
EECC_FOLDER = "EECC"
EXPORTACIONES_FOLDER = "Exportaciones"
TOP_FOLDERS: tuple[str, ...] = (FACTURAS_FOLDER, EECC_FOLDER, EXPORTACIONES_FOLDER)
FACTURAS_YEARS: tuple[str, ...] = ("2024", "2025", "2026")

#: Name and mime of the inventory CSV put in the private folder given by ``--csv-folder``.
CSV_NAME = "reconcile_inventory.csv"
CSV_MIME = "text/csv"
CSV_COLUMNS: tuple[str, ...] = (
    "drive_id",
    "folder_path",
    "name",
    "modified_at",
    "size_bytes",
    "supplier_ruc",
    "serie_numero",
)

#: Files modified before this moment are historic: they count in totals and searches but never
#: trigger reminders, bank matching, SUNAT checks or renames (R-9.16).
HISTORIC_BEFORE = "2026-10-23 00:00 America/Lima"

_UPSERT = """
INSERT INTO reconcile_inventory
    (drive_id, folder_path, name, modified_at, size_bytes, supplier_ruc, serie_numero, historic)
VALUES (
    %s, %s, %s, %s::timestamptz, %s, %s, %s,
    (%s::timestamptz IS NOT NULL AND %s::timestamptz < %s::timestamptz)
)
ON CONFLICT (drive_id) DO UPDATE SET
    folder_path = EXCLUDED.folder_path,
    name = EXCLUDED.name,
    modified_at = EXCLUDED.modified_at,
    size_bytes = EXCLUDED.size_bytes,
    supplier_ruc = EXCLUDED.supplier_ruc,
    serie_numero = EXCLUDED.serie_numero,
    historic = (EXCLUDED.modified_at IS NOT NULL AND EXCLUDED.modified_at < %s::timestamptz),
    seen_at = now()
"""


class InventoryFolder(Protocol):
    """A Drive folder entry: the inventory only reads its id."""

    @property
    def id(self) -> str:
        """Return the Drive id of the folder."""
        ...


class InventoryFolders(Protocol):
    """The Drive operations the inventory uses: look up a folder and put the CSV (R-G10)."""

    async def child(self, parent_id: str, name: str) -> InventoryFolder | None:
        """Return the non-trashed entry of ``parent_id`` called exactly ``name``, or None."""
        ...

    async def put_file(self, folder_id: str, name: str, data: bytes, mime: str) -> str:
        """Create the file ``name`` in ``folder_id`` and return its id."""
        ...


#: Builds the read-only walk of one Drive folder from its id.
type Walker = Callable[[str], AsyncIterator[WalkedFile]]


class MissingFolder(ValueError):
    """The old Drive tree lacks one of the folders the inventory reads."""


class CsvExists(ValueError):
    """The inventory CSV already exists in the chosen folder."""


class CsvFolderRefused(ValueError):
    """The CSV folder is one of the old tree's folders, not a private folder."""


@dataclass(frozen=True)
class InventoryRow:
    """One file of the old tree as the inventory table stores it."""

    drive_id: str
    folder_path: str
    name: str
    modified_at: str | None
    size_bytes: int | None
    supplier_ruc: str | None
    serie_numero: str | None


def _row(walked: WalkedFile, prefix: str) -> InventoryRow:
    """Return the inventory row of one walked file under the folder path ``prefix``."""
    folder_path = f"{prefix}/{walked.folder_path}" if walked.folder_path else prefix
    parsed = parse_name(walked.name)
    return InventoryRow(
        drive_id=walked.drive_id,
        folder_path=folder_path,
        name=walked.name,
        modified_at=walked.modified_at,
        size_bytes=walked.size_bytes,
        supplier_ruc=parsed.ruc,
        serie_numero=parsed.serie_numero,
    )


def _unique_rows(rows: Sequence[InventoryRow]) -> list[InventoryRow]:
    """Return the rows once per ``drive_id``, keeping the first of each and their order (R-9.16)."""
    seen: set[str] = set()
    unique: list[InventoryRow] = []
    for row in rows:
        if row.drive_id not in seen:
            seen.add(row.drive_id)
            unique.append(row)
    return unique


async def _rows_under(walker: Walker, root_id: str, prefix: str) -> list[InventoryRow]:
    """Return the inventory rows of every file the walk of ``root_id`` yields under ``prefix``."""
    return [_row(walked, prefix) async for walked in walker(root_id)]


async def _facturas_rows(
    folders: InventoryFolders, walker: Walker, facturas_id: str
) -> tuple[list[InventoryRow], set[str]]:
    """Return the rows of the ``FACTURAS_YEARS`` folders and their ids, skipping missing years."""
    rows: list[InventoryRow] = []
    folder_ids: set[str] = set()
    for year in FACTURAS_YEARS:
        found = await folders.child(facturas_id, year)
        if found is None:
            continue
        folder_ids.add(found.id)
        rows.extend(await _rows_under(walker, found.id, f"{COMPANY_FOLDER}/{FACTURAS_FOLDER}/{year}"))
    return rows, folder_ids


async def _collect_inventory(
    folders: InventoryFolders, walker: Walker
) -> tuple[list[InventoryRow], set[str]]:
    """Return the rows and the ids of ``Empresa``, its top folders and the ``Facturas`` years."""
    empresa = await folders.child(GOOGLE_DRIVE_ROOT_ID, COMPANY_FOLDER)
    if empresa is None:
        raise MissingFolder(f"{COMPANY_FOLDER} folder not found")
    rows: list[InventoryRow] = []
    folder_ids = {empresa.id}
    for top_folder in TOP_FOLDERS:
        found = await folders.child(empresa.id, top_folder)
        if found is None:
            raise MissingFolder(f"{COMPANY_FOLDER}/{top_folder} folder not found")
        folder_ids.add(found.id)
        if top_folder == FACTURAS_FOLDER:
            facturas_rows, year_ids = await _facturas_rows(folders, walker, found.id)
            rows.extend(facturas_rows)
            folder_ids.update(year_ids)
        else:
            rows.extend(await _rows_under(walker, found.id, f"{COMPANY_FOLDER}/{top_folder}"))
    return rows, folder_ids


async def collect_inventory(folders: InventoryFolders, walker: Walker) -> list[InventoryRow]:
    """Return every file under ``Empresa``'s three trees, parsed for the inventory (R-9.16).

    Raises:
        MissingFolder: ``Empresa`` or one of its three top folders is missing.
    """
    rows, _ = await _collect_inventory(folders, walker)
    return rows


def _count_key(folder_path: str) -> tuple[str, str | None]:
    """Return the top folder and year a folder path belongs to."""
    parts = folder_path.split("/")
    top_folder = parts[1]
    year: str | None = None
    if top_folder == FACTURAS_FOLDER and len(parts) > 2 and parts[2] in FACTURAS_YEARS:
        year = parts[2]
    return top_folder, year


def inventory_counts(rows: Sequence[InventoryRow]) -> dict[tuple[str, str | None], int]:
    """Return the file counts keyed by top folder and year (R-9.16)."""
    counts: dict[tuple[str, str | None], int] = {}
    for row in rows:
        key = _count_key(row.folder_path)
        counts[key] = counts.get(key, 0) + 1
    return counts


def count_lines(counts: Mapping[tuple[str, str | None], int]) -> list[str]:
    """Return the terminal lines for the counts; they hold no file names or other data (R-9.16)."""
    ordered = sorted(counts.items(), key=lambda item: (item[0][0], item[0][1] or ""))
    return [f"{top}/{year}: {count}" if year else f"{top}: {count}" for (top, year), count in ordered]


def inventory_csv(rows: Sequence[InventoryRow]) -> bytes:
    """Return the inventory CSV, with a header and one line per file (R-9.16)."""
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer)
    writer.writerow(CSV_COLUMNS)
    for row in rows:
        writer.writerow(
            (
                escape_formula(row.drive_id),
                escape_formula(row.folder_path),
                escape_formula(row.name),
                row.modified_at or "",
                "" if row.size_bytes is None else row.size_bytes,
                row.supplier_ruc or "",
                row.serie_numero or "",
            )
        )
    return buffer.getvalue().encode("utf-8-sig")


async def run_inventory(
    conn: AsyncConnection[Any],
    folders: InventoryFolders,
    walker: Walker,
    *,
    csv_folder: str | None = None,
    walked_folder_ids: AbstractSet[str] = frozenset(),
) -> dict[tuple[str, str | None], int]:
    """Record the inventory of the old Drive tree and return counts per top folder and year (R-9.16).

    Rows of files deleted from Drive stay in the table; ``seen_at`` tells them apart.
    Rows are upserted in one transaction by ``drive_id``; the CSV goes to ``csv_folder`` when
    given, refusing a folder in the old tree (including any folder the walk entered).
    Drive is only read, apart from creating that CSV file (R-G10).
    """
    rows, folder_ids = await _collect_inventory(folders, walker)
    rows = _unique_rows(rows)
    if csv_folder is not None:
        # shortcut: folders of years not walked (e.g. Facturas/2023) are not covered
        if csv_folder in folder_ids or csv_folder in walked_folder_ids:
            raise CsvFolderRefused("the CSV folder must be a private folder outside Empresa")
        if await folders.child(csv_folder, CSV_NAME) is not None:
            raise CsvExists(f"{CSV_NAME} already exists in that folder; remove it first")
    async with conn.transaction():
        for row in rows:
            await conn.execute(
                _UPSERT,
                (
                    row.drive_id,
                    row.folder_path,
                    row.name,
                    row.modified_at,
                    row.size_bytes,
                    row.supplier_ruc,
                    row.serie_numero,
                    row.modified_at,
                    row.modified_at,
                    HISTORIC_BEFORE,
                    HISTORIC_BEFORE,
                ),
            )
    if csv_folder is not None:
        await folders.put_file(csv_folder, CSV_NAME, inventory_csv(rows), CSV_MIME)
    return inventory_counts(rows)
