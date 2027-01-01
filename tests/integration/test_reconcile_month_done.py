"""R-9.16: the reconciliation month done check against Postgres with synthetic rows."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any
from uuid import uuid4

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from integration.expenses_db import add_party, category_id
from invoicebot.modules.bank.store import OPEN_ANSWERS
from invoicebot.modules.expenses.names import HAND_PENDING_MARK as PENDING_MARK
from invoicebot.modules.expenses.names import PHOTO_LABEL
from invoicebot.ops.reconcile_month_done import month_done, render

pytestmark = pytest.mark.asyncio(loop_scope="session")

type Conn = AsyncConnection[Any]
type Pool = AsyncConnectionPool[Conn]

MONTH = "2099-11"
YEAR = 2099
MONTH_NUMBER = 11
ACCOUNT = "TEST-DONE"
OTHER_ACCOUNT = "TEST-OTHER"
ACCOUNT_FIRSTS = {ACCOUNT: (2099, 10)}
OTHER_FIRSTS = {OTHER_ACCOUNT: (2099, 10)}
DAY = date(2099, 11, 2)
OTHER_MONTH = "2099-12"


@pytest_asyncio.fixture(loop_scope="session")
async def conn(db_pool: Pool) -> AsyncIterator[Conn]:
    """Yield a connection whose writes are all rolled back."""
    async with db_pool.connection() as connection, connection.transaction(force_rollback=True):
        yield connection


async def _bank_line(
    conn: Conn,
    nn: int,
    *,
    direction: str = "out",
    amount: str = "10.00",
    book_row_id: int | None = None,
    answer: str | None = None,
) -> None:
    """Insert one synthetic bank line of the test month."""
    await conn.execute(
        "INSERT INTO bank_lines (account_code, year, month, nn, day, description, direction, amount, "
        "book_row_id, answer) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
        (
            ACCOUNT,
            YEAR,
            MONTH_NUMBER,
            nn,
            DAY,
            "synthetic line",
            direction,
            Decimal(amount),
            book_row_id,
            answer,
        ),
    )


async def _extra_line(
    conn: Conn,
    account: str,
    year: int,
    month: int,
    nn: int,
    *,
    answer: str | None = None,
) -> None:
    """Insert one synthetic unmatched bank line in another account or month."""
    await conn.execute(
        "INSERT INTO bank_lines (account_code, year, month, nn, day, description, direction, amount, "
        "book_row_id, answer) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
        (
            account,
            year,
            month,
            nn,
            DAY,
            "synthetic line",
            "out",
            Decimal("10.00"),
            None,
            answer,
        ),
    )


async def _statement(
    conn: Conn,
    *,
    total_in: Decimal | None,
    total_out: Decimal | None,
    account: str = ACCOUNT,
    lines_read_at: datetime | None = None,
    lines_failed_at: datetime | None = None,
) -> None:
    """Insert one synthetic filed statement of the test month."""
    await conn.execute(
        "INSERT INTO bank_statements (account_code, year, month, file_id, file_name, total_in, "
        "total_out, closing_balance, filed_by, filed_at, lines_read_at, lines_failed_at) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
        (
            account,
            YEAR,
            MONTH_NUMBER,
            "file-1",
            "statement.pdf",
            total_in,
            total_out,
            Decimal("0.00"),
            "test",
            datetime(2099, 11, 30, tzinfo=UTC),
            lines_read_at,
            lines_failed_at,
        ),
    )


async def _expense(conn: Conn, invoice_state: str, *, cancelled: bool = False) -> int:
    """Insert one synthetic expense in ``invoice_state`` and return its id."""
    party = await add_party(conn, "Proveedor Prueba")
    category = await category_id(conn, "Combustible")
    filed = invoice_state == "filed"
    cur = await conn.execute(
        "INSERT INTO expenses_expenses (number, year, month, nn, party_id, category_id, folder_name, "
        "invoice_state, invoice_doc, invoice_file_id, created_by, created_at, state, cancelled_at) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id",
        (
            f"G-{YEAR}-{MONTH_NUMBER:02d}-001",
            YEAR,
            MONTH_NUMBER,
            1,
            party,
            category,
            "01_Proveedor",
            invoice_state,
            "F001-1" if filed else None,
            "invoice-file" if filed else None,
            "test",
            datetime(2099, 11, 2, tzinfo=UTC),
            "cancelled" if cancelled else "open",
            datetime(2099, 11, 2, tzinfo=UTC) if cancelled else None,
        ),
    )
    row = await cur.fetchone()
    assert row is not None
    return int(row[0])


async def _book_row(conn: Conn, expense_id: int | None, concept: str = "synthetic") -> int:
    """Insert one synthetic book row for ``expense_id`` (or a hand row) and return its id."""
    cur = await conn.execute(
        "INSERT INTO expenses_book_rows (origin, idem_key, sheet_code, row_date, date_text, concept, "
        "out_pen, state, expense_id) VALUES ('owner', %s, 'BCA', %s, 'x', %s, %s, 'present', %s) "
        "RETURNING id",
        (f"month-done-{uuid4().hex}", DAY, concept, Decimal("10.00"), expense_id),
    )
    row = await cur.fetchone()
    assert row is not None
    return int(row[0])


async def test_empty_month_fails_only_totals(conn: Conn) -> None:
    """R-9.16: a month with no statement for the expected account fails totals at 1 and passes the rest."""
    done = await month_done(
        conn,
        MONTH,
        open_answers=OPEN_ANSWERS,
        pending_mark=PENDING_MARK,
        photo_label=PHOTO_LABEL,
        account_firsts=ACCOUNT_FIRSTS,
    )

    assert done.open_lines.name == "open_lines"
    assert done.open_lines.count == 0
    assert done.without_document.count == 0
    assert done.totals.name == "totals"
    assert done.totals.count == 1
    assert done.compare_findings.count == 0
    assert not done.ok


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        (None, 1),
        ("later", 1),
        ("gone", 1),
        ("expense", 1),
        ("sale", 1),
        ("skip", 0),
        ("exchange", 0),
        ("loan", 0),
        ("other", 0),
    ],
)
async def test_open_lines_counts_unanswered_unmatched_lines(
    conn: Conn, answer: str | None, expected: int
) -> None:
    """R-9.16: an unmatched line fails open_lines unless its answer parks it."""
    await _bank_line(conn, 1, answer=answer)

    done = await month_done(
        conn,
        MONTH,
        open_answers=OPEN_ANSWERS,
        pending_mark=PENDING_MARK,
        photo_label=PHOTO_LABEL,
        account_firsts=ACCOUNT_FIRSTS,
    )

    assert done.open_lines.name == "open_lines"
    assert done.open_lines.count == expected


@pytest.mark.parametrize(("invoice_state", "expected"), [("missing", 1), ("filed", 0), ("not_applicable", 0)])
async def test_without_document_counts_lines_of_missing_invoices(
    conn: Conn, invoice_state: str, expected: int
) -> None:
    """R-9.16: a matched line fails without_document only when its expense lacks the document."""
    expense = await _expense(conn, invoice_state)
    book_row = await _book_row(conn, expense)
    await _bank_line(conn, 1, book_row_id=book_row)

    done = await month_done(
        conn,
        MONTH,
        open_answers=OPEN_ANSWERS,
        pending_mark=PENDING_MARK,
        photo_label=PHOTO_LABEL,
        account_firsts=ACCOUNT_FIRSTS,
    )

    assert done.without_document.name == "without_document"
    assert done.without_document.count == expected
    assert done.open_lines.count == 0


@pytest.mark.parametrize(("labelled", "expected"), [(True, 0), (False, 1)])
async def test_without_document_ignores_an_expense_whose_photo_stands_in_for_its_pdf(
    conn: Conn, labelled: bool, expected: int
) -> None:
    """R-G19, D260: a missing invoice with the receipt's photo filed is no open point; a plain one is."""
    expense = await _expense(conn, "missing")
    if labelled:
        await conn.execute(
            "INSERT INTO expenses_documents (expense_id, kind, expected, label, created_by, created_at) "
            "VALUES (%s, 'other', false, %s, 'test', %s)",
            (expense, PHOTO_LABEL, datetime(2099, 11, 2, tzinfo=UTC)),
        )
    await _bank_line(conn, 1, book_row_id=await _book_row(conn, expense))

    done = await month_done(
        conn,
        MONTH,
        open_answers=OPEN_ANSWERS,
        pending_mark=PENDING_MARK,
        photo_label=PHOTO_LABEL,
        account_firsts=ACCOUNT_FIRSTS,
    )

    assert done.without_document.count == expected


@pytest.mark.parametrize(
    ("concept", "expected"),
    [
        ("(05_Foo) -- FACTURA PENDIENTE", 1),
        ("(05_Foo) -- PENDIENTE COMPROBANTE", 1),
        ("(05_Foo) -- F001-77", 0),
    ],
)
async def test_without_document_counts_a_hand_row_with_the_pending_mark(
    conn: Conn, concept: str, expected: int
) -> None:
    """R-9.16: a linked row typed by hand, no expense, fails without_document while it is pending."""
    book_row = await _book_row(conn, None, concept)
    await _bank_line(conn, 1, book_row_id=book_row)

    done = await month_done(
        conn,
        MONTH,
        open_answers=OPEN_ANSWERS,
        pending_mark=PENDING_MARK,
        photo_label=PHOTO_LABEL,
        account_firsts=ACCOUNT_FIRSTS,
    )

    assert done.without_document.count == expected


@pytest.mark.parametrize(
    ("total_in", "total_out", "expected"),
    [
        (Decimal("10.00"), Decimal("20.00"), 0),
        (Decimal("10.01"), Decimal("20.00"), 1),
        (None, Decimal("20.00"), 1),
        (Decimal("10.00"), None, 1),
    ],
)
async def test_totals_compares_statement_totals_with_line_sums(
    conn: Conn, total_in: Decimal | None, total_out: Decimal | None, expected: int
) -> None:
    """R-9.16: totals passes when both filed totals equal the line sums, else fails one."""
    await _bank_line(conn, 1, direction="in", amount="10.00")
    await _bank_line(conn, 2, direction="out", amount="20.00")
    await _statement(conn, total_in=total_in, total_out=total_out)

    done = await month_done(
        conn,
        MONTH,
        open_answers=OPEN_ANSWERS,
        pending_mark=PENDING_MARK,
        photo_label=PHOTO_LABEL,
        account_firsts=ACCOUNT_FIRSTS,
    )

    assert done.totals.name == "totals"
    assert done.totals.count == expected


async def test_totals_fails_a_statement_without_lines(conn: Conn) -> None:
    """R-9.16: a filed statement whose lines were never read fails totals."""
    await _statement(conn, total_in=Decimal("0.00"), total_out=Decimal("0.00"))

    done = await month_done(
        conn,
        MONTH,
        open_answers=OPEN_ANSWERS,
        pending_mark=PENDING_MARK,
        photo_label=PHOTO_LABEL,
        account_firsts=ACCOUNT_FIRSTS,
    )

    assert done.totals.count == 1


async def test_totals_fails_one_per_expected_account_without_statement(conn: Conn) -> None:
    """R-9.16: two expected accounts with one filed statement fail totals with count 1."""
    read_at = datetime(2099, 11, 30, tzinfo=UTC)
    await _statement(conn, total_in=Decimal("0.00"), total_out=Decimal("0.00"), lines_read_at=read_at)

    done = await month_done(
        conn,
        MONTH,
        open_answers=OPEN_ANSWERS,
        pending_mark=PENDING_MARK,
        photo_label=PHOTO_LABEL,
        account_firsts={**ACCOUNT_FIRSTS, **OTHER_FIRSTS},
    )

    assert done.totals.count == 1


async def test_totals_passes_read_statement_with_no_lines(conn: Conn) -> None:
    """R-9.16: a statement with lines read, no lines and zero totals passes totals."""
    read_at = datetime(2099, 11, 30, tzinfo=UTC)
    await _statement(conn, total_in=Decimal("0.00"), total_out=Decimal("0.00"), lines_read_at=read_at)

    done = await month_done(
        conn,
        MONTH,
        open_answers=OPEN_ANSWERS,
        pending_mark=PENDING_MARK,
        photo_label=PHOTO_LABEL,
        account_firsts=ACCOUNT_FIRSTS,
    )

    assert done.totals.count == 0


async def test_totals_fails_failed_statement_with_no_lines(conn: Conn) -> None:
    """R-9.16: a statement whose lines failed to read and has no lines fails totals."""
    failed_at = datetime(2099, 11, 30, tzinfo=UTC)
    await _statement(conn, total_in=Decimal("0.00"), total_out=Decimal("0.00"), lines_failed_at=failed_at)

    done = await month_done(
        conn,
        MONTH,
        open_answers=OPEN_ANSWERS,
        pending_mark=PENDING_MARK,
        photo_label=PHOTO_LABEL,
        account_firsts=ACCOUNT_FIRSTS,
    )

    assert done.totals.count == 1


async def test_totals_passes_with_no_expected_accounts_and_no_statements(conn: Conn) -> None:
    """R-9.16: with no expected accounts and no statements totals passes with count 0."""
    done = await month_done(
        conn,
        MONTH,
        open_answers=OPEN_ANSWERS,
        pending_mark=PENDING_MARK,
        photo_label=PHOTO_LABEL,
        account_firsts={},
    )

    assert done.totals.count == 0


@pytest.mark.parametrize(("first", "expected"), [((2099, 12), 0), ((2099, 11), 1)])
async def test_totals_expects_statement_only_from_account_first_month(
    conn: Conn, first: tuple[int, int], expected: int
) -> None:
    """R-9.16: an account whose first month is after the tested month is not expected to have a statement."""
    done = await month_done(
        conn,
        MONTH,
        open_answers=OPEN_ANSWERS,
        pending_mark=PENDING_MARK,
        photo_label=PHOTO_LABEL,
        account_firsts={ACCOUNT: first},
    )

    assert done.totals.count == expected


async def test_totals_passes_closed_month_with_no_statement(conn: Conn) -> None:
    """R-9.16: a month closed without a statement counts as satisfied for that account."""
    await conn.execute(
        "INSERT INTO bank_closed_months (account_code, year, month, closed_by) VALUES (%s, %s, %s, %s)",
        (ACCOUNT, YEAR, MONTH_NUMBER, "test"),
    )

    done = await month_done(
        conn,
        MONTH,
        open_answers=OPEN_ANSWERS,
        pending_mark=PENDING_MARK,
        photo_label=PHOTO_LABEL,
        account_firsts=ACCOUNT_FIRSTS,
    )

    assert done.totals.count == 0


async def test_totals_closed_month_satisfies_only_its_account(conn: Conn) -> None:
    """R-9.16: a closed month for one account leaves another expected account missing a statement."""
    await conn.execute(
        "INSERT INTO bank_closed_months (account_code, year, month, closed_by) VALUES (%s, %s, %s, %s)",
        (ACCOUNT, YEAR, MONTH_NUMBER, "test"),
    )

    done = await month_done(
        conn,
        MONTH,
        open_answers=OPEN_ANSWERS,
        pending_mark=PENDING_MARK,
        photo_label=PHOTO_LABEL,
        account_firsts={**ACCOUNT_FIRSTS, **OTHER_FIRSTS},
    )

    assert done.totals.count == 1


async def test_without_document_ignores_cancelled_expense(conn: Conn) -> None:
    """R-9.16: a line of a cancelled expense in invoice_state missing does not fail without_document."""
    expense = await _expense(conn, "missing", cancelled=True)
    book_row = await _book_row(conn, expense)
    await _bank_line(conn, 1, book_row_id=book_row)

    done = await month_done(
        conn,
        MONTH,
        open_answers=OPEN_ANSWERS,
        pending_mark=PENDING_MARK,
        photo_label=PHOTO_LABEL,
        account_firsts=ACCOUNT_FIRSTS,
    )

    assert done.without_document.count == 0


async def test_open_lines_counts_asked_line_with_no_answer(conn: Conn) -> None:
    """R-9.16: a line with asked_row_id set and no answer counts as an open line."""
    await _bank_line(conn, 1)
    await conn.execute(
        "UPDATE bank_lines SET asked_row_id = 999 WHERE account_code = %s AND year = %s "
        "AND month = %s AND nn = 1",
        (ACCOUNT, YEAR, MONTH_NUMBER),
    )

    done = await month_done(
        conn,
        MONTH,
        open_answers=OPEN_ANSWERS,
        pending_mark=PENDING_MARK,
        photo_label=PHOTO_LABEL,
        account_firsts=ACCOUNT_FIRSTS,
    )

    assert done.open_lines.count == 1


async def test_other_month_and_other_account_lines_are_ignored(conn: Conn) -> None:
    """R-9.16: lines of other months or accounts do not count in open_lines or change statement totals."""
    await _bank_line(conn, 1, direction="in", amount="10.00", answer="skip")
    await _bank_line(conn, 2, direction="out", amount="20.00", answer="skip")
    await _extra_line(conn, ACCOUNT, 2099, 12, 1)
    await _extra_line(conn, "TEST-OTHER", YEAR, MONTH_NUMBER, 1, answer="skip")
    await _statement(conn, total_in=Decimal("10.00"), total_out=Decimal("20.00"))

    done = await month_done(
        conn,
        MONTH,
        open_answers=OPEN_ANSWERS,
        pending_mark=PENDING_MARK,
        photo_label=PHOTO_LABEL,
        account_firsts=ACCOUNT_FIRSTS,
    )

    assert done.open_lines.count == 0
    assert done.totals.count == 0


@pytest.mark.parametrize(("compare_month", "expected"), [(MONTH, 1), (OTHER_MONTH, 0)])
async def test_compare_findings_counts_rows_of_the_month(
    conn: Conn, compare_month: str, expected: int
) -> None:
    """R-9.16: compare_findings counts only reconcile_compare rows of the asked month."""
    await conn.execute(
        "INSERT INTO reconcile_compare (month, kind, detail) VALUES (%s, 'only_sheet', '{}'::jsonb)",
        (compare_month,),
    )

    done = await month_done(
        conn,
        MONTH,
        open_answers=OPEN_ANSWERS,
        pending_mark=PENDING_MARK,
        photo_label=PHOTO_LABEL,
        account_firsts=ACCOUNT_FIRSTS,
    )

    assert done.compare_findings.name == "compare_findings"
    assert done.compare_findings.count == expected


async def test_month_done_rejects_invalid_month(conn: Conn) -> None:
    """R-9.16: month_done raises ValueError for a month outside 01-12."""
    with pytest.raises(ValueError, match="month must be YYYY-MM"):
        await month_done(
            conn,
            "2026-13",
            open_answers=OPEN_ANSWERS,
            pending_mark=PENDING_MARK,
            photo_label=PHOTO_LABEL,
            account_firsts=ACCOUNT_FIRSTS,
        )


async def test_month_done_is_ok_when_all_four_checks_pass(conn: Conn) -> None:
    """R-9.16: a month whose four checks all pass reports ok and four pass lines."""
    expense = await _expense(conn, "filed")
    book_row = await _book_row(conn, expense)
    await _bank_line(conn, 1, direction="in", amount="10.00", book_row_id=book_row)
    await _bank_line(conn, 2, direction="out", amount="20.00", book_row_id=book_row)
    await _statement(conn, total_in=Decimal("10.00"), total_out=Decimal("20.00"))

    done = await month_done(
        conn,
        MONTH,
        open_answers=OPEN_ANSWERS,
        pending_mark=PENDING_MARK,
        photo_label=PHOTO_LABEL,
        account_firsts=ACCOUNT_FIRSTS,
    )

    assert done.ok
    assert render(done) == [
        "open_lines: pass (0)",
        "without_document: pass (0)",
        "totals: pass (0)",
        "compare_findings: pass (0)",
        "wrong_month: pass (0)",
        "number_gaps: pass (0)",
        "outdated_names: pass (0)",
    ]
