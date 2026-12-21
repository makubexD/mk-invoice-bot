"""Build the reconcile exceptions rows and CSV; pure, no I/O (R-9.16)."""

from __future__ import annotations

import csv
from collections.abc import Sequence
from dataclasses import dataclass
from io import StringIO
from typing import Any, Final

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


@dataclass(frozen=True)
class ExceptionRow:
    """One reconcile exception as the exceptions CSV shows it."""

    kind: str
    month: str
    reference: str
    action: str


def _truthy_text(value: Any) -> str:
    return value if isinstance(value, str) else ""


def _reference(kind: str, detail: dict[str, Any]) -> str:
    """Return the detail field that identifies the finding, or an empty string when absent."""
    if kind == "orphan_row":
        return _truthy_text(detail.get("parsed_doc"))
    if kind == "orphan_file":
        return _truthy_text(detail.get("drive_id"))
    if kind in ("only_sheet", "only_db"):
        return _truthy_text(detail.get("concept"))
    if kind == "amount":
        sheet = detail.get("sheet")
        return _truthy_text(sheet.get("concept")) if isinstance(sheet, dict) else ""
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
