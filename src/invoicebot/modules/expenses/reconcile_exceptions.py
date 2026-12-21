"""Build the reconcile exceptions rows and CSV; the DB read and CSV put (R-9.16)."""

from __future__ import annotations

import csv
from collections.abc import Sequence
from dataclasses import dataclass
from io import StringIO
from typing import Any, Final, cast

from psycopg import AsyncConnection

from invoicebot.modules.expenses.reconcile_compare import CSV_MIME, CompareFolders, CsvExists
from invoicebot.modules.expenses.reconcile_statements import bank_of, missing_months, period_of
from invoicebot.modules.expenses.sheet_compare_report import CellEscape

ACTIONS: Final[dict[str, str]] = {
    "orphan_row": "Find the missing document file or remove the row from the book",
    "orphan_file": "Link this file to its book row or remove it from the folder",
    "only_db": "Add the missing line to the sheet or remove it from the book",
    "only_sheet": "Add the missing line to the book or remove it from the sheet",
    "amount": "Check the amounts and fix the sheet or the book",
    "missing_statement": "Request the missing bank statement for this month",
    "unparsed_statement": "Rename or file the statement so its period is clear",
}

_KIND_ORDER: Final[tuple[str, ...]] = tuple(ACTIONS)
_HEADER: Final[tuple[str, ...]] = ("kind", "month", "reference", "action")
CSV_NAME: Final = "reconcile_exceptions.csv"
# shortcut: a statement counts per bank, not per account, so a USD statement hides a missing PEN one.
_BANKS: Final[tuple[str, ...]] = ("bcp", "ibk")
_EECC_COMPONENT: Final = "EECC"


@dataclass(frozen=True)
class ExceptionRow:
    """One reconcile exception as the exceptions CSV shows it."""

    kind: str
    month: str
    reference: str
    action: str


def _text_or_empty(value: Any) -> str:
    return value if isinstance(value, str) else ""


def _reference(kind: str, detail: dict[str, Any]) -> str:
    """Return the detail field that identifies the finding, or an empty string when absent."""
    if kind == "orphan_row":
        return _text_or_empty(detail.get("parsed_doc"))
    if kind == "orphan_file":
        return _text_or_empty(detail.get("drive_id"))
    if kind in ("only_sheet", "only_db"):
        return _text_or_empty(detail.get("concept"))
    if kind == "amount":
        sheet = detail.get("sheet")
        return _text_or_empty(sheet.get("concept")) if isinstance(sheet, dict) else ""
    return ""


def _sort_key(row: ExceptionRow) -> tuple[int, str, str]:
    return (_KIND_ORDER.index(row.kind), row.month, row.reference)


def finding_rows(findings: Sequence[tuple[str, str, dict[str, Any]]]) -> list[ExceptionRow]:
    """Turn stored ``(month, kind, detail)`` findings into sorted exception rows (R-9.16)."""
    rows = [
        ExceptionRow(kind, month, _reference(kind, detail), ACTIONS[kind]) for month, kind, detail in findings
    ]
    return sorted(rows, key=_sort_key)


def exceptions_csv(rows: Sequence[ExceptionRow], escape: CellEscape) -> str:
    """Render the exception rows as CSV, escaping the reference column (R-6.6)."""
    buffer = StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(_HEADER)
    for row in rows:
        writer.writerow((row.kind, row.month, escape(row.reference), row.action))
    return buffer.getvalue()


def counts(rows: Sequence[ExceptionRow]) -> dict[str, int]:
    """Return the row count per exception kind, including kinds with none."""
    totals = dict.fromkeys(ACTIONS, 0)
    for row in rows:
        totals[row.kind] += 1
    return totals


async def _stored_findings(
    conn: AsyncConnection[Any], first: str, last: str
) -> list[tuple[str, str, dict[str, Any]]]:
    """Read the comparison findings stored for months within ``first``..``last``."""
    cur = await conn.execute(
        "SELECT month, kind, detail FROM reconcile_compare WHERE month >= %s AND month <= %s",
        (first, last),
    )
    return [(month, kind, cast(dict[str, Any], detail)) for month, kind, detail in await cur.fetchall()]


async def _statement_rows(conn: AsyncConnection[Any], first: str, last: str) -> list[ExceptionRow]:
    """Build the unparsed-statement and missing-statement rows from the inventory (R-9.16)."""
    cur = await conn.execute("SELECT drive_id, folder_path, name FROM reconcile_inventory")
    present: dict[str, set[tuple[int, int]]] = {bank: set() for bank in _BANKS}
    rows: list[ExceptionRow] = []
    for drive_id, folder_path, name in await cur.fetchall():
        if _EECC_COMPONENT not in folder_path.split("/"):
            continue
        bank = bank_of(folder_path, name)
        if bank is None:
            continue
        period = period_of(name)
        if period is None:
            rows.append(ExceptionRow("unparsed_statement", "", drive_id, ACTIONS["unparsed_statement"]))
        else:
            present[bank].add(period)
    for bank in _BANKS:
        for month in missing_months(first, last, present[bank]):
            rows.append(ExceptionRow("missing_statement", month, bank, ACTIONS["missing_statement"]))
    return rows


async def run_exceptions(
    conn: AsyncConnection[Any],
    folders: CompareFolders,
    csv_folder: str,
    escape: CellEscape,
    first: str,
    last: str,
) -> dict[str, int]:
    """Read the stored findings and statements, put the exceptions CSV and return counts (R-9.16).

    Read-only on the database: only SELECTs run, so nothing is written to the database.

    Raises:
        CsvExists: ``reconcile_exceptions.csv`` already exists in ``csv_folder``.
        ValueError: ``first`` or ``last`` is not ``YYYY-MM`` or ``first`` is after ``last``.
    """
    missing_months(first, last, set())  # fail fast on a bad range, before any Drive call
    if await folders.child(csv_folder, CSV_NAME) is not None:
        raise CsvExists(f"{CSV_NAME} already exists in that folder; remove it first")
    findings = await _stored_findings(conn, first, last)
    rows = sorted(
        [*finding_rows(findings), *(await _statement_rows(conn, first, last))],
        key=_sort_key,
    )
    data = exceptions_csv(rows, escape).encode("utf-8")
    await folders.put_file(csv_folder, CSV_NAME, data, CSV_MIME)
    return counts(rows)
