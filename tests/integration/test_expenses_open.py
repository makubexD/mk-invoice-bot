"""R-G8, R-G11, R-G25, R-G59: opening an expense takes the month's next number under a lock, with its rows."""

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from integration.catalog_db import clear_catalog
from integration.expenses_db import add_party, category_id, clear_expenses
from invoicebot.modules.expenses import expenses, queries
from invoicebot.modules.expenses.records import Expense, NewExpense, NewPayment
from invoicebot.modules.expenses.settings import Account

pytestmark = pytest.mark.asyncio(loop_scope="session")

Pool = AsyncConnectionPool[AsyncConnection[Any]]
Conn = AsyncConnection[Any]

NOW = datetime(2026, 11, 30, 15, 0, tzinfo=UTC)
ACCOUNT = Account(code="BA-PEN", name="Banco A soles", currency="PEN", sheet_code="BCP S/")
ACCOUNT_USD = Account(code="BA-USD", name="Banco A dólares", currency="USD", sheet_code="BCP US$")


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def _clean(db_pool: Pool) -> None:
    async with db_pool.connection() as conn:
        await clear_expenses(conn)
        await clear_catalog(conn)


@pytest_asyncio.fixture(loop_scope="session")
async def conn(db_pool: Pool) -> AsyncIterator[Conn]:
    """Yield a connection whose writes are all rolled back."""
    async with db_pool.connection() as connection, connection.transaction(force_rollback=True):
        yield connection


async def _new(
    conn: Conn,
    *,
    folder_nns: frozenset[int] = frozenset(),
    payment: NewPayment | None = None,
    invoice_expected: bool = True,
) -> NewExpense:
    return NewExpense(
        year=2026,
        month=11,
        folder_nns=folder_nns,
        party_id=await _vendor(conn),
        short_name="Grifo Sur",
        category_id=await category_id(conn, "Combustible"),
        invoice_expected=invoice_expected,
        payment=payment,
    )


async def _vendor(conn: Conn) -> int:
    cur = await conn.execute("SELECT id FROM catalog_parties WHERE short_name = 'Grifo Sur'")
    row = await cur.fetchone()
    return int(row[0]) if row else await add_party(conn, "Grifo Sur")


def _payment(
    *,
    amount: str = "1200.00",
    currency: str = "PEN",
    ext: str | None = "jpg",
    account: Account = ACCOUNT,
    tip: str | None = None,
) -> NewPayment:
    paid_tip = None if tip is None else Decimal(tip)
    return NewPayment(Decimal(amount), currency, date(2026, 11, 14), account, ext, tip=paid_tip)


async def _tips_read(conn: Conn, expense: Expense) -> list[Decimal | None]:
    """Return the tip as each read of the expense gives it: by id, by number and through a list query."""
    by_id = await expenses.get(conn, expense.id)
    by_number = await expenses.by_number(conn, expense.year, expense.month, expense.nn)
    (listed,) = await queries._expenses(conn, "e.id = %s", (expense.id,), "e.id")
    assert by_id is not None
    assert by_number is not None
    return [by_id.tip, by_number.tip, listed.tip]


async def _tip_rows(conn: Conn) -> int:
    cur = await conn.execute("SELECT count(*) FROM expenses_tips")
    row = await cur.fetchone()
    assert row is not None
    return int(row[0])


async def _open(conn: Conn, **kwargs: Any) -> Expense:
    return await expenses.open_expense(conn, await _new(conn, **kwargs), actor="ana", now=NOW)


async def test_open_with_payment_writes_expense_payment_proof_book_row_and_audit(conn: Conn) -> None:
    """R-G8, R-G11, R-G25: the first expense of a month, paid, with a proof."""
    expense = await _open(conn, payment=_payment())
    assert (expense.number, expense.folder_name, expense.nn) == ("G-2026-11-01", "01_Grifo Sur", 1)
    assert expense.invoice_state == "missing"
    (payment,) = await expenses.payments(conn, expense.id)
    assert (payment.amount, payment.currency, payment.account_code) == (Decimal("1200.00"), "PEN", "BA-PEN")
    docs = await expenses.documents(conn, expense.id)
    proof = next(d for d in docs if d.kind == "payment_proof")
    assert (proof.file_name, proof.expected, proof.file_id) == ("Pago_01.jpg", False, None)
    assert payment.proof_document_id == proof.id
    (row,) = await expenses.book_rows(conn, expense.id)
    assert (row.origin, row.state, row.sheet_row, row.sheet_code) == ("bot", "pending", None, "BCP S/")
    assert (row.date_text, row.row_date, row.out_pen, row.out_usd) == (
        "14/11/2026",
        date(2026, 11, 14),
        Decimal("1200.00"),
        None,
    )
    assert row.concept == "(01_Grifo Sur) -- FACTURA PENDIENTE"
    assert (row.idem_key, row.payment_id, row.expense_id) == (f"pay:{payment.id}", payment.id, expense.id)
    cur = await conn.execute(
        "SELECT action FROM k_audit WHERE module = 'expenses' AND subject = %s ORDER BY id",
        (f"expense:{expense.number}",),
    )
    assert [r[0] for r in await cur.fetchall()] == ["expense_opened", "payment_added"]


async def test_folder_numbers_in_use_are_skipped(conn: Conn) -> None:
    """R-G8: the number is above every folder number on Drive, then above the last one given."""
    first = await _open(conn, folder_nns=frozenset({1, 2, 14}))
    second = await _open(conn, folder_nns=frozenset({3}))
    assert (first.nn, second.nn) == (15, 16)


async def test_usd_payment_fills_out_usd(conn: Conn) -> None:
    """R-G11: the amount goes to the column of its currency."""
    expense = await _open(conn, payment=_payment(amount="350.50", currency="USD", account=ACCOUNT_USD))
    (row,) = await expenses.book_rows(conn, expense.id)
    assert (row.out_usd, row.out_pen) == (Decimal("350.50"), None)


async def test_no_payment_writes_no_payment_no_proof_no_book_row(conn: Conn) -> None:
    """R-G4: without a payment only the expense and its expected invoice exist."""
    expense = await _open(conn)
    assert await expenses.payments(conn, expense.id) == []
    assert await expenses.book_rows(conn, expense.id) == []
    docs = await expenses.documents(conn, expense.id)
    assert [(d.kind, d.expected) for d in docs] == [("invoice", True)]


async def test_no_invoice_expected_is_not_applicable_without_document(conn: Conn) -> None:
    """R-G11: no invoice is expected → not_applicable and no invoice document."""
    expense = await _open(conn, invoice_expected=False)
    assert expense.invoice_state == "not_applicable"
    assert await expenses.documents(conn, expense.id) == []


async def test_rollback_leaves_last_nn_unchanged(db_pool: Pool) -> None:
    """R-G8: a rolled-back opener does not burn its number."""
    async with db_pool.connection() as conn:
        new = await _new(conn)
        await conn.commit()
    async with db_pool.connection() as conn, conn.transaction(force_rollback=True):
        first = await expenses.open_expense(conn, new, actor="ana", now=NOW)
    async with db_pool.connection() as conn:
        again = await expenses.open_expense(conn, new, actor="ana", now=NOW)
        await conn.commit()
    assert first.nn == again.nn == 1


async def test_second_opener_of_the_month_waits_for_the_first_commit(db_pool: Pool) -> None:
    """R-G8: the per-month lock serialises openers."""
    async with db_pool.connection() as setup:
        new = await _new(setup)
        await setup.commit()
    async with db_pool.connection() as a, db_pool.connection() as b:
        await a.execute("SELECT 1")
        first = await expenses.open_expense(a, new, actor="ana", now=NOW)
        waiting = asyncio.create_task(expenses.open_expense(b, new, actor="luis", now=NOW))
        await asyncio.sleep(0.2)
        assert not waiting.done()
        await a.commit()
        second = await asyncio.wait_for(waiting, timeout=5)
        await b.commit()
    assert (first.nn, second.nn) == (1, 2)


async def test_number_past_99_has_three_digits(conn: Conn) -> None:
    """R-G8: nn 99 stored, the next one is 100."""
    await _open(conn, folder_nns=frozenset({98}))
    expense = await _open(conn)
    assert expense.nn == 100
    assert (expense.number, expense.folder_name) == ("G-2026-11-100", "100_Grifo Sur")


async def test_by_number_finds_the_expense(conn: Conn) -> None:
    """R-G8: an expense is found by its month and number."""
    opened = await _open(conn, folder_nns=frozenset({14}))
    found = await expenses.by_number(conn, 2026, 11, 15)
    assert found == opened
    assert await expenses.get(conn, opened.id) == opened


async def test_open_with_a_tipped_payment_keeps_the_tip_and_marks_the_row(conn: Conn) -> None:
    """R-G59: the tip of the opening payment is on the expense in every read and ends the row's concept."""
    expense = await _open(conn, payment=_payment(amount="115.80", tip="3.00"))
    assert expense.tip == Decimal("3.00")
    assert await _tips_read(conn, expense) == [Decimal("3.00")] * 3
    (row,) = await expenses.book_rows(conn, expense.id)
    assert row.out_pen == Decimal("115.80")
    assert row.concept == "(01_Grifo Sur) -- FACTURA PENDIENTE [+3 DE PROPINA]"


@pytest.mark.parametrize("paid", [True, False])
async def test_open_without_a_tip_writes_no_tip(conn: Conn, paid: bool) -> None:
    """R-G59: a payment with no tip, and no payment, leave no tip and the concept as before."""
    expense = await _open(conn, payment=_payment() if paid else None)
    assert expense.tip is None
    assert await _tips_read(conn, expense) == [None] * 3
    assert await _tip_rows(conn) == 0
    concepts = [row.concept for row in await expenses.book_rows(conn, expense.id)]
    assert concepts == (["(01_Grifo Sur) -- FACTURA PENDIENTE"] if paid else [])
