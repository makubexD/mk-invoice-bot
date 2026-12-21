"""Run the read-only sheet comparison for one month and store its findings (R-9.16)."""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any, Final, Protocol, cast

from psycopg import AsyncConnection
from psycopg.types.json import Jsonb

from invoicebot.kernel.storage import Cell, SheetValues
from invoicebot.modules.expenses import names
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
_DOC_NUMBER: Final = re.compile(r"^[A-Za-z0-9]+-[0-9]+$")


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


async def db_lines(conn: AsyncConnection[Any], month: str) -> list[DbLine]:
    """Read the month's non-gone ``expenses_book_rows`` as lines to compare (R-9.16)."""
    start, end = _month_range(month)
    cur = await conn.execute(
        "SELECT id, row_date, concept, in_pen, out_pen, in_usd, out_usd "
        "FROM expenses_book_rows "
        "WHERE row_date >= %s AND row_date < %s AND state <> 'gone' "
        "ORDER BY id",
        (start, end),
    )
    lines: list[DbLine] = []
    for row_id, row_date, concept, in_pen, out_pen, in_usd, out_usd in await cur.fetchall():
        amount, currency = _amount_and_currency(in_pen, out_pen, in_usd, out_usd)
        lines.append(DbLine(row_id, row_date, concept, amount, currency))
    return lines


async def inventory_files(conn: AsyncConnection[Any], month: str) -> list[InventoryFile]:
    """Read the inventory files modified in the month that carry a document number (R-9.16)."""
    start, end = _month_range(month)
    start_at = datetime(start.year, start.month, start.day, tzinfo=UTC)
    end_at = datetime(end.year, end.month, end.day, tzinfo=UTC)
    # shortcut: the month bounds are UTC and the folder path carries no month; modified_at
    # stands in until the owner says how the tree is laid out.
    cur = await conn.execute(
        "SELECT drive_id, serie_numero, modified_at FROM reconcile_inventory "
        "WHERE modified_at >= %s AND modified_at < %s AND serie_numero IS NOT NULL "
        "ORDER BY drive_id",
        (start_at, end_at),
    )
    files: list[InventoryFile] = []
    for drive_id, serie_numero, modified_at in await cur.fetchall():
        month_utc = modified_at.astimezone(UTC)
        files.append(InventoryFile(drive_id, serie_numero, month_utc.year, month_utc.month))
    return files


async def doc_rows(conn: AsyncConnection[Any], month: str) -> list[DocRow]:
    """Read the month's non-gone book rows that cite a document number (R-9.16)."""
    start, end = _month_range(month)
    cur = await conn.execute(
        "SELECT id, parsed_doc FROM expenses_book_rows "
        "WHERE parsed_doc IS NOT NULL AND state <> 'gone' "
        "AND row_date >= %s AND row_date < %s "
        "ORDER BY id",
        (start, end),
    )
    return [
        DocRow(row_id, parsed_doc)
        for row_id, parsed_doc in await cur.fetchall()
        if _DOC_NUMBER.match(parsed_doc) is not None
    ]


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
    specs: Sequence[SheetSpec],
    month: str,
    folders: CompareFolders,
    target: ReportTarget,
) -> dict[str, int]:
    """Compare the month's sheets with the database, store the findings and put the CSV (R-9.16).

    Re-running a month replaces that month's rows in ``reconcile_compare`` in one transaction.
    The findings commit with the caller's transaction, so a failed ``put_file`` rolls them back.
    Raises:
        ValueError: ``month`` is not ``YYYY-MM``.
        CsvExists: the CSV already exists in ``target.csv_folder``.
    """
    start, end = _month_range(month)
    csv_name = f"reconcile_compare_{month}.csv"
    if await folders.child(target.csv_folder, csv_name) is not None:
        raise CsvExists(f"{csv_name} already exists in that folder; remove it first")

    sheet: list[SheetLine] = []
    for spec in specs:
        cells = await sheets.read(spec.spreadsheet_id, spec.tab, spec.first_row, None, "A", "G")
        sheet.extend(
            line for line in sheet_lines(cells, spec.tab, spec.first_row) if start <= line.row_date < end
        )
    comparison = compare_lines(sheet, await db_lines(conn, month))
    orphans = compare_files(await inventory_files(conn, month), await doc_rows(conn, month))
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
