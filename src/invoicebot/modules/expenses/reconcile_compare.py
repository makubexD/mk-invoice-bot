"""Run the read-only sheet comparison for one month and store its findings (R-9.16)."""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from datetime import date
from decimal import Decimal
from typing import Any, Final, Protocol, cast

from psycopg import AsyncConnection
from psycopg.types.json import Jsonb

from invoicebot.kernel.storage import Cell, SheetValues
from invoicebot.modules.expenses import names
from invoicebot.modules.expenses.drive import SUBFOLDERS
from invoicebot.modules.expenses.sheet_compare import (
    Comparison,
    DbLine,
    DocRow,
    InventoryFile,
    Orphans,
    SheetLine,
    compare_files,
    compare_lines,
)
from invoicebot.modules.expenses.sheet_compare_report import CellEscape, report_csv

CSV_MIME: Final = "text/csv"
FINDING_KINDS: Final[tuple[str, ...]] = (
    "only_sheet",
    "only_db",
    "amount",
    "orphan_file",
    "orphan_row",
)

_COLUMNS: Final = 7
_DATE_INDEX: Final = 1
_CONCEPT_INDEX: Final = 2
_IN_PEN_INDEX: Final = 3
_OUT_PEN_INDEX: Final = 4
_IN_USD_INDEX: Final = 5
_OUT_USD_INDEX: Final = 6
_MONTH_FORM: Final = re.compile(r"^(\d{4})-(0[1-9]|1[0-2])$")
# Only the shape the inventory reads from a file name (``ops/reconcile_names.py``): any other document, as the
# number of a receipt from abroad (R-G78), would always be a row without its file.
_DOC_NUMBER: Final = re.compile(r"^[A-Za-z][A-Za-z0-9]{3}-[0-9]{1,8}$")
_INVOICE_PATH: Final = re.compile(r"^[^/]+/Facturas/(\d{4})/(0[1-9]|1[0-2])(?:/|$)")
#: Drive subfolders under a month that hold guides, quotes and proofs, never invoices.
_NOT_INVOICE_FOLDERS: Final = frozenset(SUBFOLDERS.values())


class CompareFolder(Protocol):
    """A Drive folder entry: the comparison only reads its id."""

    @property
    def id(self) -> str:
        """Return the Drive id of the folder."""
        ...


class CompareFolders(Protocol):
    """The Drive operations the comparison uses: look up a folder and put the CSV (R-G10)."""

    async def child(self, parent_id: str, name: str) -> CompareFolder | None:
        """Return the non-trashed entry of ``parent_id`` called exactly ``name``, or None."""
        ...

    async def put_file(self, folder_id: str, name: str, data: bytes, mime: str) -> str:
        """Create the file ``name`` in ``folder_id`` and return its id."""
        ...


class CsvExists(ValueError):
    """The comparison CSV already exists in the chosen folder."""


@dataclass(frozen=True)
class ReportTarget:
    """Where the comparison CSV goes and how its text cells are escaped (R-6.6)."""

    csv_folder: str
    escape: CellEscape


@dataclass(frozen=True)
class Sources:
    """What a month is compared with: the old sheet tabs and the book in use (its spreadsheet id)."""

    specs: Sequence[SheetSpec]
    book_id: str


@dataclass(frozen=True)
class SheetSpec:
    """One old sheet tab the comparison reads: its spreadsheet, tab and first data row."""

    spreadsheet_id: str
    tab: str
    first_row: int


def _month_range(month: str) -> tuple[date, date]:
    """Return the first day of ``month`` (YYYY-MM) and of the next month."""
    found = _MONTH_FORM.match(month)
    if found is None:
        raise ValueError(f"month must be YYYY-MM, got {month!r}")
    year, month_number = int(found.group(1)), int(found.group(2))
    start = date(year, month_number, 1)
    end = date(year + 1, 1, 1) if month_number == 12 else date(year, month_number + 1, 1)
    return start, end


def _text(cell: Cell) -> str:
    """Return a cell as text, the way the book stores it."""
    if cell is None:
        return ""
    if isinstance(cell, Decimal):
        return format(cell.normalize(), "f")
    return cell


def _money(cell: Cell) -> Decimal | None:
    """Return a cell's numeric amount, or None when it is empty or not a number."""
    return cell if isinstance(cell, Decimal) else None


def _amount_and_currency(
    in_pen: Decimal | None,
    out_pen: Decimal | None,
    in_usd: Decimal | None,
    out_usd: Decimal | None,
) -> tuple[Decimal, str]:
    """Return in minus out of PEN when either PEN column has a value, else of USD."""
    if in_pen is not None or out_pen is not None:
        return (in_pen or Decimal(0)) - (out_pen or Decimal(0)), "PEN"
    return (in_usd or Decimal(0)) - (out_usd or Decimal(0)), "USD"


def sheet_lines(cells: Sequence[Sequence[Cell]], tab: str, first_row: int) -> list[SheetLine]:
    """Turn rows of columns A to G into sheet lines, skipping rows whose date does not parse."""
    lines: list[SheetLine] = []
    for index, raw in enumerate(cells):
        row: list[Cell] = [*raw, *([None] * max(0, _COLUMNS - len(raw)))]
        row_date = names.parse_date_text(_text(row[_DATE_INDEX]))
        if row_date is None:
            continue
        amount, currency = _amount_and_currency(
            _money(row[_IN_PEN_INDEX]),
            _money(row[_OUT_PEN_INDEX]),
            _money(row[_IN_USD_INDEX]),
            _money(row[_OUT_USD_INDEX]),
        )
        lines.append(
            SheetLine(
                tab,
                first_row + index,
                row_date,
                _text(row[_CONCEPT_INDEX]),
                amount,
                currency,
            )
        )
    return lines


# shortcut: the book in use is told by its spreadsheet only, not its tab; one tab is written today.
_BOOK_ROWS_SQL = (
    "SELECT id, row_date, concept, in_pen, out_pen, in_usd, out_usd FROM expenses_book_rows "
    "WHERE state <> 'gone' AND (spreadsheet_id IS NULL OR spreadsheet_id = %s) "
    "AND (%s::date IS NULL OR (row_date >= %s AND row_date < %s)) ORDER BY id"
)


def _window(month: str | None) -> tuple[date | None, date | None]:
    """Return the first day of ``month`` and of the next one, or two Nones for every month."""
    return (None, None) if month is None else _month_range(month)


async def db_lines(conn: AsyncConnection[Any], month: str, book_id: str) -> list[DbLine]:
    """Read the month's non-gone rows of the book in use as lines to compare (R-9.16)."""
    start, end = _month_range(month)
    cur = await conn.execute(_BOOK_ROWS_SQL, (book_id, start, start, end))
    lines: list[DbLine] = []
    for row_id, row_date, concept, in_pen, out_pen, in_usd, out_usd in await cur.fetchall():
        amount, currency = _amount_and_currency(in_pen, out_pen, in_usd, out_usd)
        lines.append(DbLine(row_id, row_date, concept, amount, currency))
    return lines


async def inventory_files(conn: AsyncConnection[Any], month: str | None) -> list[InventoryFile]:
    """Read the invoice files filed under ``Facturas/YYYY/MM`` of ``month``, or of every month (R-9.16).

    A file's month is the one in its folder path. Guides, quotes, proofs and anything outside ``Facturas`` are
    left out. So is a receipt from abroad (R-G78), unless its whole number is what the inventory reads: a part
    of it ("INV-ABCD-0001") matches no row.
    """
    if month is not None:
        _month_range(month)
    cur = await conn.execute(
        "SELECT drive_id, serie_numero, folder_path FROM reconcile_inventory "
        "WHERE serie_numero IS NOT NULL AND (NOT starts_with(name, 'Recibo_')"
        " OR starts_with(upper(name), 'RECIBO_' || upper(serie_numero) || '.')) ORDER BY drive_id"
    )
    files: list[InventoryFile] = []
    for drive_id, serie_numero, folder_path in await cur.fetchall():
        found = _INVOICE_PATH.match(folder_path)
        if found is None or not _NOT_INVOICE_FOLDERS.isdisjoint(folder_path.split("/")):
            continue
        year, mon = int(found.group(1)), int(found.group(2))
        if month is None or f"{year:04d}-{mon:02d}" == month:
            files.append(InventoryFile(drive_id, serie_numero, year, mon))
    return files


async def doc_rows(conn: AsyncConnection[Any], book_id: str, month: str | None) -> list[DocRow]:
    """Read the documents the concepts of non-gone rows cite, of ``month`` or of every month (R-9.16).

    The documents come from the concept, one per number; ``parsed_doc`` is not filled on every row.
    """
    start, end = _window(month)
    cur = await conn.execute(_BOOK_ROWS_SQL, (book_id, start, start, end))
    rows: list[DocRow] = []
    for row_id, _row_date, concept, *_amounts in await cur.fetchall():
        parsed = names.parse_concept(concept)
        if parsed is None or parsed.doc is None:
            continue
        rows.extend(
            DocRow(row_id, doc) for doc in parsed.doc.split(",") if _DOC_NUMBER.match(doc) is not None
        )
    return rows


def _json(value: SheetLine | DbLine | InventoryFile | DocRow) -> dict[str, Any]:
    """Return a finding's dataclass as JSON-ready data, with dates and amounts as text."""
    return cast(dict[str, Any], json.loads(json.dumps(asdict(value), default=str)))


def _findings(comparison: Comparison, orphans: Orphans) -> list[tuple[str, dict[str, Any]]]:
    """Return ``(kind, detail)`` for every finding, in the CSV's order."""
    findings: list[tuple[str, dict[str, Any]]] = [
        ("only_sheet", _json(line)) for line in comparison.only_in_sheet
    ]
    findings.extend(("only_db", _json(line)) for line in comparison.only_in_db)
    findings.extend(
        ("amount", {"sheet": _json(sheet), "db": _json(db)}) for sheet, db in comparison.amount_differs
    )
    findings.extend(("orphan_file", _json(file)) for file in orphans.files_without_row)
    findings.extend(("orphan_row", _json(row)) for row in orphans.rows_without_file)
    return findings


def _counts(findings: Sequence[tuple[str, dict[str, Any]]]) -> dict[str, int]:
    """Return the finding count per kind, including kinds with none."""
    counts = dict.fromkeys(FINDING_KINDS, 0)
    for kind, _ in findings:
        counts[kind] += 1
    return counts


async def run_compare(
    conn: AsyncConnection[Any],
    sheets: SheetValues,
    sources: Sources,
    month: str,
    folders: CompareFolders,
    target: ReportTarget,
) -> dict[str, int]:
    """Compare the month's sheets with the database, store the findings and put the CSV (R-9.16).

    Only the rows of the book ``sources.book_id`` count. Re-running a month replaces that month's rows in
    ``reconcile_compare`` in one transaction and puts a new CSV named with the run's time, so no file has
    to be removed first. The findings commit with the caller's transaction, so a failed ``put_file``
    rolls them back.
    Raises:
        ValueError: ``month`` is not ``YYYY-MM``.
    """
    start, end = _month_range(month)
    cur = await conn.execute("SELECT to_char(now() AT TIME ZONE 'UTC', 'YYYYMMDD\"T\"HH24MISS\"Z\"')")
    stamp = (await cur.fetchone() or ("",))[0]
    csv_name = f"reconcile_compare_{month}_{stamp}.csv"

    sheet: list[SheetLine] = []
    for spec in sources.specs:
        cells = await sheets.read(spec.spreadsheet_id, spec.tab, spec.first_row, None, "A", "G")
        sheet.extend(
            line for line in sheet_lines(cells, spec.tab, spec.first_row) if start <= line.row_date < end
        )
    comparison = compare_lines(sheet, await db_lines(conn, month, sources.book_id))
    orphans = compare_files(
        await inventory_files(conn, month),
        await doc_rows(conn, sources.book_id, month),
        other_files=await inventory_files(conn, None),
        other_rows=await doc_rows(conn, sources.book_id, None),
    )
    findings = _findings(comparison, orphans)

    async with conn.transaction():
        await conn.execute("DELETE FROM reconcile_compare WHERE month = %s", (month,))
        for kind, detail in findings:
            await conn.execute(
                "INSERT INTO reconcile_compare (month, kind, detail) VALUES (%s, %s, %s)",
                (month, kind, Jsonb(detail)),
            )
        data = report_csv(comparison, orphans, target.escape).encode("utf-8")
        await folders.put_file(target.csv_folder, csv_name, data, CSV_MIME)
    return _counts(findings)
