"""Check whether one reconciliation month is done: five counts, read-only (R-9.16).

Counts open bank lines, lines whose expense still lacks a document, filed statements whose
totals do not match their lines, stored compare findings, and expenses whose folder month is
not the month of their first payment (R-G8). Only SELECTs run, and the
output carries counts only, never names, amounts or ids (R-9.16).
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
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
WHERE l.year = %s AND l.month = %s AND e.invoice_state = 'missing' AND e.state <> 'cancelled'
  AND NOT EXISTS (SELECT 1 FROM expenses_documents d WHERE d.expense_id = e.id AND d.label = %s)
"""
_HAND_ROWS_SQL = """
SELECT r.concept
FROM bank_lines l
JOIN expenses_book_rows r ON r.id = l.book_row_id
WHERE l.year = %s AND l.month = %s AND r.expense_id IS NULL AND r.state = 'present'
"""
_TOTALS_SQL = """
WITH statement_lines AS (
    SELECT s.total_in, s.total_out, s.lines_read_at, s.lines_failed_at,
           count(l.id) AS line_count,
           coalesce(sum(l.amount) FILTER (WHERE l.direction = 'in'), 0) AS sum_in,
           coalesce(sum(l.amount) FILTER (WHERE l.direction = 'out'), 0) AS sum_out
    FROM bank_statements s
    LEFT JOIN bank_lines l
      ON l.account_code = s.account_code AND l.year = s.year AND l.month = s.month
    WHERE s.year = %s AND s.month = %s
    GROUP BY s.id
)
SELECT count(*)
FROM statement_lines
WHERE (line_count = 0 AND (lines_read_at IS NULL OR lines_failed_at IS NOT NULL))
   OR total_in IS NULL OR total_out IS NULL
   OR total_in <> sum_in OR total_out <> sum_out
"""
_PRESENT_STATEMENTS_SQL = """
SELECT DISTINCT account_code
FROM bank_statements
WHERE year = %s AND month = %s AND account_code = ANY(%s)
"""
_CLOSED_MONTHS_SQL = """
SELECT DISTINCT account_code
FROM bank_closed_months
WHERE year = %s AND month = %s AND account_code = ANY(%s)
"""
_COMPARE_FINDINGS_SQL = "SELECT count(*) FROM reconcile_compare WHERE month = %s"
# An expense's folder and number go by the month of its first payment (R-G8); one that is not there, in the
# month asked or out of it, is a file in the wrong month's folder. A refund is no payment.
# A month's expense numbers start at 01 with no gap (R-G8): a live number missing below the highest, or a
# cancelled expense still holding a number of the month (a renumber retires it). 900 is the first retired
# number (``names.RETIRED_FROM``, tied by a test). The numbers of hand-made folders come from the month's last
# renumber audit row: they are no gap.
_LIVE_NNS_SQL = """
SELECT nn, state FROM expenses_expenses WHERE year = %s AND month = %s AND nn < 900
"""
_HAND_NNS_SQL = """
SELECT detail->'hand' FROM k_audit
WHERE module = 'expenses' AND action = 'expense_month_hand_numbers' AND subject = %s
ORDER BY id DESC LIMIT 1
"""
# A row whose label still says the invoice is pending although the expense has its invoice and a proof.
_OUTDATED_NAMES_SQL = """
SELECT r.concept, e.invoice_state
FROM expenses_book_rows r
JOIN expenses_expenses e ON e.id = r.expense_id
WHERE e.year = %s AND e.month = %s AND e.state <> 'cancelled' AND e.invoice_state <> 'missing'
  AND r.state IN ('pending', 'present')
  AND EXISTS (SELECT 1 FROM expenses_documents d
              WHERE d.expense_id = e.id AND d.kind = 'payment_proof' AND d.file_id IS NOT NULL)
"""
_NO_INVOICE_MARK = re.compile(r"SIN\s+FACTURA", re.IGNORECASE)
_WRONG_MONTH_SQL = """
SELECT count(*)
FROM expenses_expenses e
JOIN LATERAL (
    SELECT p.paid_on FROM expenses_payments p
    WHERE p.expense_id = e.id AND p.direction = 'out'
    ORDER BY p.paid_on, p.id LIMIT 1
) f ON true
WHERE e.state <> 'cancelled' AND NOT e.adopted AND e.nn < 900
  AND (e.year, e.month) <> (extract(year FROM f.paid_on)::int, extract(month FROM f.paid_on)::int)
  AND ((e.year = %(y)s AND e.month = %(m)s)
       OR (extract(year FROM f.paid_on)::int = %(y)s AND extract(month FROM f.paid_on)::int = %(m)s))
"""


@dataclass(frozen=True)
class Check:
    """One pass/fail count line of the month check."""

    name: str
    count: int


@dataclass(frozen=True)
class MonthDone:
    """The checks of one reconciliation month."""

    open_lines: Check
    without_document: Check
    totals: Check
    compare_findings: Check
    wrong_month: Check = Check("wrong_month", 0)
    number_gaps: Check = Check("number_gaps", 0)
    outdated_names: Check = Check("outdated_names", 0)

    @property
    def checks(self) -> tuple[Check, ...]:
        """Return the checks in output order."""
        return (
            self.open_lines,
            self.without_document,
            self.totals,
            self.compare_findings,
            self.wrong_month,
            self.number_gaps,
            self.outdated_names,
        )

    @property
    def ok(self) -> bool:
        """Return whether every check passed."""
        return all(check.count == 0 for check in self.checks)


def year_month(month: str) -> tuple[int, int]:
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


async def _pending_hand_rows_count(
    conn: AsyncConnection[Any], year: int, mon: int, pending_mark: re.Pattern[str]
) -> int:
    """Count linked hand rows still carrying the pending mark: no expense says their invoice is missing."""
    cur = await conn.execute(_HAND_ROWS_SQL, (year, mon))
    return sum(pending_mark.search(str(row[0])) is not None for row in await cur.fetchall())


async def _without_document_count(
    conn: AsyncConnection[Any], year: int, mon: int, pending_mark: re.Pattern[str], photo_label: str
) -> int:
    """Count linked lines whose invoice is missing: a bot expense says so, or a hand row's concept does.

    An expense whose receipt's photo stands in for its PDF (``photo_label``) does not count (D260).
    """
    return await _count(
        conn, _WITHOUT_DOCUMENT_SQL, (year, mon, photo_label)
    ) + await _pending_hand_rows_count(conn, year, mon, pending_mark)


async def _missing_statements_count(
    conn: AsyncConnection[Any], year: int, mon: int, account_firsts: Mapping[str, tuple[int, int]]
) -> int:
    """Count expected accounts that have no filed statement or closed month."""
    expected = [code for code, first in account_firsts.items() if first <= (year, mon)]
    if not expected:
        return 0
    cur = await conn.execute(_PRESENT_STATEMENTS_SQL, (year, mon, expected))
    satisfied = {str(row[0]) for row in await cur.fetchall()}
    cur = await conn.execute(_CLOSED_MONTHS_SQL, (year, mon, expected))
    satisfied |= {str(row[0]) for row in await cur.fetchall()}
    return sum(code not in satisfied for code in expected)


async def _totals_count(
    conn: AsyncConnection[Any], year: int, mon: int, account_firsts: Mapping[str, tuple[int, int]]
) -> int:
    """Count bad-total statements plus expected accounts without a statement."""
    bad = await _count(conn, _TOTALS_SQL, (year, mon))
    return bad + await _missing_statements_count(conn, year, mon, account_firsts)


async def _wrong_month_count(conn: AsyncConnection[Any], year: int, mon: int) -> int:
    """Count expenses filed in another month's folder than their first payment's (R-G8)."""
    cur = await conn.execute(_WRONG_MONTH_SQL, {"y": year, "m": mon})
    row = await cur.fetchone()
    return 0 if row is None else int(row[0])


async def _number_gaps_count(conn: AsyncConnection[Any], year: int, mon: int) -> int:
    """Count numbers missing below the month's highest, and cancelled expenses still holding one (R-G8)."""
    cur = await conn.execute(_LIVE_NNS_SQL, (year, mon))
    rows = await cur.fetchall()
    live = {int(r[0]) for r in rows if r[1] != "cancelled"}
    cancelled = sum(1 for r in rows if r[1] == "cancelled")
    cur = await conn.execute(_HAND_NNS_SQL, (f"expense:month-{year}-{mon:02d}",))
    row = await cur.fetchone()
    hand = {int(n) for n in (row[0] if row and row[0] else [])}
    missing = [n for n in range(1, max(live, default=0) + 1) if n not in live and n not in hand]
    return len(missing) + cancelled


async def _outdated_names_count(
    conn: AsyncConnection[Any], year: int, mon: int, pending_mark: re.Pattern[str]
) -> int:
    """Count book rows that say the invoice is pending though the expense has it and its proof.

    ``SIN FACTURA`` is outdated only when an invoice is filed: for an expense that needs none it is true.
    """
    cur = await conn.execute(_OUTDATED_NAMES_SQL, (year, mon))
    count = 0
    for concept, state in await cur.fetchall():
        text = str(concept)
        if pending_mark.search(text) is not None or (state == "filed" and _NO_INVOICE_MARK.search(text)):
            count += 1
    return count


async def month_done(
    conn: AsyncConnection[Any],
    month: str,
    *,
    open_answers: Sequence[str],
    account_firsts: Mapping[str, tuple[int, int]],
    pending_mark: re.Pattern[str],
    photo_label: str,
) -> MonthDone:
    """Return the done checks of ``month`` (``YYYY-MM``); only SELECTs run.

    ``account_firsts`` maps each active account code to its first ``(year, month)``; an account
    is expected from its first month on, unless ``month`` is closed without a statement (R-G46).
    ``pending_mark`` is the rule that says a book concept is still pending (the caller owns it, since ops
    never imports an ERP module); a linked hand row it matches counts as without a document.
    ``photo_label`` is the label of the photo that stands in for a missing PDF: an expense with it is no
    open point (D260).
    """
    year, mon = year_month(month)
    return MonthDone(
        open_lines=Check(
            "open_lines",
            await _count(conn, _OPEN_LINES_SQL, (year, mon, list(open_answers))),
        ),
        without_document=Check(
            "without_document", await _without_document_count(conn, year, mon, pending_mark, photo_label)
        ),
        totals=Check("totals", await _totals_count(conn, year, mon, account_firsts)),
        # shortcut: compare_findings passes when reconcile-compare never ran for the month; no run marker
        # is stored.
        compare_findings=Check("compare_findings", await _count(conn, _COMPARE_FINDINGS_SQL, (month,))),
        wrong_month=Check("wrong_month", await _wrong_month_count(conn, year, mon)),
        number_gaps=Check("number_gaps", await _number_gaps_count(conn, year, mon)),
        outdated_names=Check("outdated_names", await _outdated_names_count(conn, year, mon, pending_mark)),
    )


def render(done: MonthDone) -> list[str]:
    """Return the output lines of ``done``; pass at 0, fail otherwise."""
    return [
        f"{check.name}: {'pass' if check.count == 0 else 'fail'} ({check.count})" for check in done.checks
    ]
