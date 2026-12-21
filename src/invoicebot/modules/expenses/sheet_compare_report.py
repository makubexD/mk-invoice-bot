"""Render sheet comparison findings as CSV; pure, no I/O."""

from __future__ import annotations

import csv
from io import StringIO

from invoicebot.modules.expenses.sheet_compare import Comparison, Orphans

HEADER = ("kind", "tab", "sheet_row", "db_id", "date", "concept", "sheet_amount", "db_amount")


def _row(kind: str, **values: str) -> list[str]:
    return [kind, *(values.get(column, "") for column in HEADER[1:])]


def report_csv(comparison: Comparison, orphans: Orphans) -> str:
    """Write one CSV row per finding."""
    buffer = StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(HEADER)

    for sheet_line in comparison.only_in_sheet:
        writer.writerow(
            _row(
                "only_sheet",
                tab=sheet_line.tab,
                sheet_row=str(sheet_line.sheet_row),
                date=sheet_line.row_date.isoformat(),
                concept=sheet_line.concept,
                sheet_amount=str(sheet_line.amount),
            )
        )
    for db_line in comparison.only_in_db:
        writer.writerow(
            _row(
                "only_db",
                db_id=str(db_line.id),
                date=db_line.row_date.isoformat(),
                concept=db_line.concept,
                db_amount=str(db_line.amount),
            )
        )
    for sheet_line, db_line in comparison.amount_differs:
        writer.writerow(
            _row(
                "amount",
                tab=sheet_line.tab,
                sheet_row=str(sheet_line.sheet_row),
                db_id=str(db_line.id),
                date=sheet_line.row_date.isoformat(),
                concept=sheet_line.concept,
                sheet_amount=str(sheet_line.amount),
                db_amount=str(db_line.amount),
            )
        )
    for file in orphans.files_without_row:
        writer.writerow(_row("orphan_file", concept=file.drive_id))
    for row in orphans.rows_without_file:
        writer.writerow(_row("orphan_row", db_id=str(row.id), concept=row.parsed_doc or ""))

    return buffer.getvalue()
