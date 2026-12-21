"""R-9.16: reconcile exception rows, CSV and counts from stored findings."""

from __future__ import annotations

import csv
from io import StringIO
from typing import Any

from invoicebot.modules.expenses.reconcile_exceptions import (
    ACTIONS,
    ExceptionRow,
    counts,
    exceptions_csv,
    finding_rows,
)

HEADER = ["kind", "month", "reference", "action"]


def _quote(reference: str) -> str:
    """A fake escape that prefixes every reference with an apostrophe."""
    return f"'{reference}"


def _five_findings() -> list[tuple[str, str, dict[str, Any]]]:
    return [
        ("2025-01", "only_sheet", {"concept": "Compra papel", "sheet_row": 2}),
        ("2025-01", "amount", {"sheet": {"concept": "Compra tinta"}, "db": {"concept": "Compra tinta"}}),
        ("2025-01", "orphan_file", {"drive_id": "drive-1", "serie_numero": "F001-123"}),
        ("2025-01", "only_db", {"concept": "Flete"}),
        ("2025-01", "orphan_row", {"id": 11, "parsed_doc": "F001-999"}),
    ]


def test_finding_rows_five_kinds_in_order() -> None:
    """R-9.16: one finding of each kind gives rows in the documented kind order."""
    rows = finding_rows(_five_findings())

    assert [row.kind for row in rows] == [
        "orphan_row",
        "orphan_file",
        "only_db",
        "only_sheet",
        "amount",
    ]
    assert all(row.action == ACTIONS[row.kind] for row in rows)


def test_finding_rows_reference_per_kind() -> None:
    """R-9.16: each kind picks its own detail field as the reference."""
    rows = finding_rows(_five_findings())

    references = {row.kind: row.reference for row in rows}

    assert references == {
        "orphan_row": "F001-999",
        "orphan_file": "drive-1",
        "only_db": "Flete",
        "only_sheet": "Compra papel",
        "amount": "Compra tinta",
    }


def test_finding_rows_missing_key_gives_empty_reference() -> None:
    """R-9.16: a finding whose detail lacks the reference key gets an empty reference."""
    findings: list[tuple[str, str, dict[str, Any]]] = [
        ("2025-01", "orphan_row", {}),
        ("2025-01", "orphan_file", {}),
        ("2025-01", "only_db", {}),
        ("2025-01", "only_sheet", {}),
        ("2025-01", "amount", {}),
        ("2025-01", "amount", {"sheet": {}}),
    ]

    assert [row.reference for row in finding_rows(findings)] == [""] * len(findings)


def test_finding_rows_different_months_sort_by_month() -> None:
    """R-9.16: two orphan rows of different months sort by month."""
    findings: list[tuple[str, str, dict[str, Any]]] = [
        ("2025-03", "orphan_row", {"parsed_doc": "F002-001"}),
        ("2025-01", "orphan_row", {"parsed_doc": "F001-002"}),
    ]

    rows = finding_rows(findings)

    assert [(row.month, row.reference) for row in rows] == [
        ("2025-01", "F001-002"),
        ("2025-03", "F002-001"),
    ]


def test_exceptions_csv_escapes_reference() -> None:
    """R-6.6: an equals-prefixed reference is escaped by the CellEscape passed in."""
    rows = [ExceptionRow("only_db", "2025-01", "=cmd", ACTIONS["only_db"])]

    parsed = list(csv.reader(StringIO(exceptions_csv(rows, _quote))))

    assert parsed[1] == ["only_db", "2025-01", "'=cmd", ACTIONS["only_db"]]
    assert exceptions_csv(rows, _quote).endswith("\n")
    assert "\r\n" not in exceptions_csv(rows, _quote)


def test_exceptions_csv_empty_gives_header_only() -> None:
    """R-9.16: an empty row list writes only the CSV header."""
    assert exceptions_csv([], _quote) == ",".join(HEADER) + "\n"


def test_counts_has_every_kind_including_zeros() -> None:
    """R-9.16: counts lists every kind in ACTIONS, with zeros for absent kinds."""
    rows = finding_rows(_five_findings())

    result = counts(rows)

    assert list(result) == list(ACTIONS)
    assert result["orphan_row"] == 1
    assert result["orphan_file"] == 1
    assert result["only_db"] == 1
    assert result["only_sheet"] == 1
    assert result["amount"] == 1
    assert result["missing_statement"] == 0
    assert result["unparsed_statement"] == 0
