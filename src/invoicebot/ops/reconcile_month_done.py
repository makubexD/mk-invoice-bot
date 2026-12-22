"""Check whether one reconciliation month is done: four counts, read-only (R-9.16).

Counts open bank lines, lines whose expense still lacks a document, filed statements whose
totals do not match their lines, and stored compare findings. Only SELECTs run, and the
output carries counts only, never names, amounts or ids (R-9.16).
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from psycopg import AsyncConnection

_MONTH = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")
_OPEN_LINES_SQL = """
SELECT count(*)
FROM bank_lines
WHERE year = %s AND month = %s AND book_row_id IS NULL
  AND (answer IS NULL OR answer = ANY(%s))
"""
_WITHOUT_DOCUMENT_SQL = """
SELECT count(*)
FROM bank_lines l
JOIN expenses_book_rows r ON r.id = l.book_row_id
JOIN expenses_expenses e ON e.id = r.expense_id
WHERE l.year = %s AND l.month = %s AND e.invoice_state = 'missing'
"""
_TOTALS_SQL = """
WITH statement_lines AS (
    SELECT s.total_in, s.total_out,
           count(l.id) AS line_count,
           coalesce(sum(l.amount) FILTER (WHERE l.direction = 'in'), 0) AS sum_in,
           coalesce(sum(l.amount) FILTER (WHERE l.direction = 'out'), 0) AS sum_out
    FROM bank_statements s
    LEFT JOIN bank_lines l
      ON l.account_code = s.account_code AND l.year = s.year AND l.month = s.month
    WHERE s.year = %s AND s.month = %s
    GROUP BY s.id
)
SELECT count(*), count(*) FILTER (
    WHERE line_count = 0
       OR total_in IS NULL OR total_out IS NULL
       OR total_in <> sum_in OR total_out <> sum_out
)
FROM statement_lines
"""
_COMPARE_FINDINGS_SQL = "SELECT count(*) FROM reconcile_compare WHERE month = %s"


@dataclass(frozen=True)
class Check:
    """One pass/fail count line of the month check."""

    name: str
    count: int


@dataclass(frozen=True)
class MonthDone:
    """The four checks of one reconciliation month."""

    open_lines: Check
    without_document: Check
    totals: Check
    compare_findings: Check

    @property
    def checks(self) -> tuple[Check, ...]:
        """Return the four checks in output order."""
        return (self.open_lines, self.without_document, self.totals, self.compare_findings)

    @property
    def ok(self) -> bool:
        """Return whether every check passed."""
        return all(check.count == 0 for check in self.checks)


def _year_month(month: str) -> tuple[int, int]:
    """Split a ``YYYY-MM`` month into its year and month numbers; raise ``ValueError`` otherwise."""
    if _MONTH.fullmatch(month) is None:
        raise ValueError("month must be YYYY-MM")
    year, mon = month.split("-")
    return int(year), int(mon)


async def _count(conn: AsyncConnection[Any], query: str, params: tuple[object, ...]) -> int:
    """Run a counting query and return its first value."""
    cur = await conn.execute(query, params)
    row = await cur.fetchone()
    return 0 if row is None else int(row[0])


async def _totals_count(conn: AsyncConnection[Any], year: int, mon: int) -> int:
    """Count filed statements whose totals do not match their lines; no statement is one failure."""
    # shortcut: totals passes when one account has a statement and another has none, same gap as
    # reconcile_exceptions.py _BANKS.
    cur = await conn.execute(_TOTALS_SQL, (year, mon))
    row = await cur.fetchone()
    filed, bad = (0, 0) if row is None else (int(row[0]), int(row[1]))
    return bad if filed > 0 else 1


async def month_done(conn: AsyncConnection[Any], month: str, *, open_answers: Sequence[str]) -> MonthDone:
    """Return the four done checks of ``month`` (``YYYY-MM``); only SELECTs run."""
    year, mon = _year_month(month)
    return MonthDone(
        open_lines=Check(
            "open_lines",
            await _count(conn, _OPEN_LINES_SQL, (year, mon, list(open_answers))),
        ),
        without_document=Check("without_document", await _count(conn, _WITHOUT_DOCUMENT_SQL, (year, mon))),
        totals=Check("totals", await _totals_count(conn, year, mon)),
        # shortcut: compare_findings passes when reconcile-compare never ran for the month; no run marker
        # is stored.
        compare_findings=Check("compare_findings", await _count(conn, _COMPARE_FINDINGS_SQL, (month,))),
    )


def render(done: MonthDone) -> list[str]:
    """Return the four output lines of ``done``; pass at 0, fail otherwise."""
    return [
        f"{check.name}: {'pass' if check.count == 0 else 'fail'} ({check.count})" for check in done.checks
    ]
