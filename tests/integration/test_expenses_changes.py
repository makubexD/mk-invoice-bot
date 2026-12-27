"""R-G11 to R-G14, R-G25, R-G59: payments, documents, the invoice, the category and cancelling an expense."""

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from integration.catalog_db import clear_catalog
from integration.expenses_db import add_party, category_id, clear_expenses
from invoicebot.modules.expenses import book, changes, expenses
from invoicebot.modules.expenses.records import Expense, InvoiceFile, NewDocument, NewExpense, NewPayment
from invoicebot.modules.expenses.settings import Account

pytestmark = pytest.mark.asyncio(loop_scope="session")

Pool = AsyncConnectionPool[AsyncConnection[Any]]
Conn = AsyncConnection[Any]

NOW = datetime(2026, 11, 30, 15, 0, tzinfo=UTC)
ACCOUNT = Account(code="BA-PEN", name="Banco A soles", currency="PEN", sheet_code="BCP S/")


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


def _payment(amount: str = "1200.00", tip: Decimal | None = None) -> NewPayment:
    return NewPayment(Decimal(amount), "PEN", date(2026, 11, 14), ACCOUNT, "jpg", tip=tip)


async def _open(conn: Conn, *, paid: bool = True, tip: Decimal | None = None) -> Expense:
    cur = await conn.execute("SELECT id FROM catalog_parties WHERE short_name = 'Grifo Sur'")
    row = await cur.fetchone()
    party_id = int(row[0]) if row else await add_party(conn, "Grifo Sur")
    new = NewExpense(
        year=2026,
        month=11,
        folder_nns=frozenset(),
        party_id=party_id,
        short_name="Grifo Sur",
        category_id=await category_id(conn, "Combustible"),
        invoice_expected=True,
        payment=_payment(tip=tip) if paid else None,
    )
    return await expenses.open_expense(conn, new, actor="ana", now=NOW)


async def _concepts(conn: Conn, expense: Expense) -> list[str]:
    return [row.concept for row in await expenses.book_rows(conn, expense.id)]


async def _audit_actions(conn: Conn, expense: Expense) -> list[str]:
    cur = await conn.execute(
        "SELECT action FROM k_audit WHERE module = 'expenses' AND subject = %s ORDER BY id",
        (f"expense:{expense.number}",),
    )
    return [row[0] for row in await cur.fetchall()]


def _invoice() -> InvoiceFile:
    return InvoiceFile("factura", "F001-123", Decimal("1500.00"), "PEN", "file-1", "Factura_F001-123.pdf")


async def test_add_payment_names_its_proof_and_adds_a_pending_row(conn: Conn) -> None:
    """R-G11: the second payment's proof is Pago_02 and the paid sum adds up."""
    expense = await _open(conn)
    await changes.add_payment(conn, expense.id, _payment("300.00"), actor="ana", now=NOW)
    proofs = [d.file_name for d in await expenses.documents(conn, expense.id) if d.kind == "payment_proof"]
    assert proofs == ["Pago_01.jpg", "Pago_02.jpg"]
    rows = await expenses.book_rows(conn, expense.id)
    assert [(r.state, r.out_pen) for r in rows] == [
        ("pending", Decimal("1200.00")),
        ("pending", Decimal("300.00")),
    ]
    assert await changes.paid(conn, expense.id) == {"PEN": Decimal("1500.00")}


async def test_expected_guia_is_missing_until_filed(conn: Conn) -> None:
    """R-G13: an expected guía is listed as missing, and filing it clears it."""
    expense = await _open(conn)
    await changes.expect_document(conn, expense.id, "guia", None, actor="ana", now=NOW)
    assert await changes.missing(conn, expense.id) == ("factura", "guía")
    await changes.file_document(
        conn, NewDocument(expense.id, "guia", False, None, "g-1", "Guia_1.pdf"), actor="ana", now=NOW
    )
    assert await changes.missing(conn, expense.id) == ("factura",)


async def test_an_expected_proof_is_missing_until_filed_or_dropped(conn: Conn) -> None:
    """R-G11, R-G69: an expected proof is a "falta", once; a filed proof fills it and a drop ends it."""
    expense = await _open(conn, paid=False)

    added = await changes.expect_document(conn, expense.id, "payment_proof", None, actor="ana", now=NOW)
    again = await changes.expect_document(conn, expense.id, "payment_proof", None, actor="ana", now=NOW)

    assert (added, again) == (True, False)
    assert (await _audit_actions(conn, expense)).count("document_expected") == 1
    assert await changes.missing(conn, expense.id) == ("factura", "constancia de pago")
    await changes.mark_no_invoice(conn, expense.id, actor="ana", now=NOW)
    assert await changes.missing(conn, expense.id) == ("constancia de pago",)

    await changes.file_document(
        conn,
        NewDocument(expense.id, "payment_proof", False, None, "p-1", "Pago_01.jpg"),
        actor="ana",
        now=NOW,
    )

    proofs = [d for d in await expenses.documents(conn, expense.id) if d.kind == "payment_proof"]
    assert [(d.file_id, d.file_name) for d in proofs] == [("p-1", "Pago_01.jpg")]
    assert await changes.missing(conn, expense.id) == ()

    await changes.expect_document(conn, expense.id, "payment_proof", None, actor="ana", now=NOW)
    (proof,) = changes.waiting(await expenses.documents(conn, expense.id))
    assert await changes.drop_expected(conn, expense.id, proof.id, actor="ana", now=NOW)
    assert await changes.missing(conn, expense.id) == ()


async def test_a_cancelled_expense_lacks_no_proof(conn: Conn) -> None:
    """R-G12, R-G69: cancelling ends the reminders of an expected proof too."""
    expense = await _open(conn, paid=False)
    await changes.expect_document(conn, expense.id, "payment_proof", None, actor="ana", now=NOW)

    await changes.cancel(conn, expense.id, actor="ana", now=NOW)

    assert await changes.missing(conn, expense.id) == ()


@pytest.mark.parametrize(
    ("kind", "first", "second"), [("guia", None, None), ("other", "Certificado", "CERTIFICADO")]
)
async def test_expect_document_refuses_a_second_open_one(
    conn: Conn, kind: str, first: str | None, second: str | None
) -> None:
    """R-G13: the same document still missing is not recorded again, whatever the capitals."""
    expense = await _open(conn)

    added = await changes.expect_document(conn, expense.id, kind, first, actor="ana", now=NOW)
    again = await changes.expect_document(conn, expense.id, kind, second, actor="ana", now=NOW)

    assert (added, again) == (True, False)
    assert len(await changes.missing(conn, expense.id)) == 2  # the invoice and the one document


async def test_a_name_differing_only_in_capitals_clears_the_expectation(conn: Conn) -> None:
    """R-G13: a file named ``certificado`` fills the expected "Certificado"."""
    expense = await _open(conn, paid=False)
    await changes.expect_document(conn, expense.id, "other", "Certificado", actor="ana", now=NOW)

    await changes.file_document(
        conn, NewDocument(expense.id, "other", False, "certificado", "c-1", "c.pdf"), actor="ana", now=NOW
    )

    assert await changes.missing(conn, expense.id) == ("factura",)


async def test_drop_expected_removes_only_an_unfiled_document_of_the_expense(conn: Conn) -> None:
    """R-G13: "Ya no falta" drops the row, never a filed one, and only on its own expense."""
    expense = await _open(conn, paid=False)
    await changes.expect_document(conn, expense.id, "guia", None, actor="ana", now=NOW)
    (guia,) = changes.waiting(await expenses.documents(conn, expense.id))

    other = await _open(conn, paid=False)
    elsewhere = await changes.drop_expected(conn, other.id, guia.id, actor="ana", now=NOW)
    dropped = await changes.drop_expected(conn, expense.id, guia.id, actor="ana", now=NOW)
    again = await changes.drop_expected(conn, expense.id, guia.id, actor="ana", now=NOW)

    assert (elsewhere, dropped, again) == (False, True, False)
    assert await changes.missing(conn, expense.id) == ("factura",)
    assert [d.kind for d in await expenses.documents(conn, expense.id)] == ["invoice"]


@pytest.mark.parametrize("kind", ["invoice", "quote"])
async def test_expect_document_refuses_an_invoice_and_a_quote(conn: Conn, kind: str) -> None:
    """R-G13, R-G69: only a guía, a payment proof or another document can be expected this way."""
    expense = await _open(conn)
    with pytest.raises(ValueError, match="cannot be expected"):
        await changes.expect_document(conn, expense.id, kind, None, actor="ana", now=NOW)


async def test_file_document_without_expectation_adds_a_filed_one(conn: Conn) -> None:
    """R-G13: nothing expected → a filed document that was not expected."""
    expense = await _open(conn)
    document = await changes.file_document(
        conn, NewDocument(expense.id, "other", False, "Acta", "a-1", "Acta.pdf"), actor="ana", now=NOW
    )
    assert (document.expected, document.label, document.file_id) == (False, "Acta", "a-1")


async def test_file_invoice_sets_the_concept_of_rows_not_yet_on_the_sheet(conn: Conn) -> None:
    """R-G14: both pending rows take the invoice's concept; one audit row names the doc."""
    expense = await _open(conn)
    await changes.add_payment(conn, expense.id, _payment("300.00"), actor="ana", now=NOW)
    await changes.file_invoice(conn, expense.id, _invoice(), actor="ana", now=NOW)
    filed = await expenses.get(conn, expense.id)
    assert filed is not None
    assert (filed.invoice_state, filed.invoice_doc, filed.invoice_total) == (
        "filed",
        "F001-123",
        Decimal("1500.00"),
    )
    assert await _concepts(conn, expense) == ["(01_Grifo Sur) -- F001-123"] * 2
    assert await changes.missing(conn, expense.id) == ()
    invoice_doc = next(d for d in await expenses.documents(conn, expense.id) if d.kind == "invoice")
    assert invoice_doc.file_id == "file-1"
    cur = await conn.execute("SELECT detail FROM k_audit WHERE action = 'invoice_filed'")
    (detail,) = [row[0] for row in await cur.fetchall()]
    assert detail["doc"] == "F001-123"


async def test_file_invoice_keeps_the_concept_of_a_row_with_a_sheet_row(conn: Conn) -> None:
    """R-G14: a row whose append chose a sheet row keeps its stored concept; the other changes."""
    expense = await _open(conn)
    await changes.add_payment(conn, expense.id, _payment("300.00"), actor="ana", now=NOW)
    first = (await expenses.book_rows(conn, expense.id))[0]
    await conn.execute("UPDATE expenses_book_rows SET sheet_row = 24 WHERE id = %s", (first.id,))
    await changes.file_invoice(conn, expense.id, _invoice(), actor="ana", now=NOW)
    assert await _concepts(conn, expense) == [
        "(01_Grifo Sur) -- FACTURA PENDIENTE",
        "(01_Grifo Sur) -- F001-123",
    ]


async def test_file_invoice_leaves_a_present_row_alone(conn: Conn) -> None:
    """R-G14: a present row belongs to the book; its concept does not change here."""
    expense = await _open(conn)
    await conn.execute(
        "UPDATE expenses_book_rows SET state = 'present', sheet_row = 30 WHERE expense_id = %s", (expense.id,)
    )
    await changes.file_invoice(conn, expense.id, _invoice(), actor="ana", now=NOW)
    assert await _concepts(conn, expense) == ["(01_Grifo Sur) -- FACTURA PENDIENTE"]


async def test_mark_no_invoice(conn: Conn) -> None:
    """R-G14: refused once filed; otherwise not applicable, with the SIN FACTURA concept."""
    filed = await _open(conn)
    await changes.file_invoice(conn, filed.id, _invoice(), actor="ana", now=NOW)
    with pytest.raises(ValueError, match="already has its invoice"):
        await changes.mark_no_invoice(conn, filed.id, actor="ana", now=NOW)
    fresh = await _open(conn)
    await changes.mark_no_invoice(conn, fresh.id, actor="ana", now=NOW)
    assert fresh.folder_name == "02_Grifo Sur"
    assert await _concepts(conn, fresh) == ["(02_Grifo Sur) -- SIN FACTURA"]
    assert await changes.missing(conn, fresh.id) == ()


async def test_file_invoice_keeps_the_tip_mark_and_a_sync_agrees(conn: Conn) -> None:
    """R-G59: the filed concept ends with the tip mark, and it is the one the book sync wants."""
    expense = await _open(conn, tip=Decimal("3.00"))
    await changes.file_invoice(conn, expense.id, _invoice(), actor="ana", now=NOW)
    filed = await expenses.get(conn, expense.id)
    assert filed is not None
    assert await _concepts(conn, expense) == ["(01_Grifo Sur) -- F001-123 [+3 DE PROPINA]"]
    assert [book.concept_of(filed)] == await _concepts(conn, expense)


async def test_mark_no_invoice_keeps_the_tip_mark(conn: Conn) -> None:
    """R-G59: the no-invoice concept ends with the tip mark."""
    expense = await _open(conn, tip=Decimal("3.00"))
    await changes.mark_no_invoice(conn, expense.id, actor="ana", now=NOW)
    assert await _concepts(conn, expense) == ["(01_Grifo Sur) -- SIN FACTURA [+3 DE PROPINA]"]


async def test_cancel(conn: Conn) -> None:
    """R-G8, R-G12: no cancel with a payment; a cancelled expense keeps its number and takes no changes."""
    paid = await _open(conn)
    with pytest.raises(ValueError, match="has a payment"):
        await changes.cancel(conn, paid.id, actor="ana", now=NOW)
    unpaid = await _open(conn, paid=False)
    await changes.cancel(conn, unpaid.id, actor="ana", now=NOW)
    cancelled = await expenses.get(conn, unpaid.id)
    assert cancelled is not None
    assert (cancelled.state, cancelled.cancelled_at, cancelled.number) == ("cancelled", NOW, unpaid.number)
    assert (await _open(conn)).nn == unpaid.nn + 1
    with pytest.raises(ValueError, match="is cancelled"):
        await changes.add_payment(conn, unpaid.id, _payment(), actor="ana", now=NOW)
    assert await changes.missing(conn, unpaid.id) == ()


async def test_change_category_audits_the_new_id(conn: Conn) -> None:
    """R-G25: the category is stored and the audit detail names it."""
    expense = await _open(conn)
    other = await category_id(conn, "Otros")
    await changes.change_category(conn, expense.id, other, actor="ana", now=NOW)
    stored = await expenses.get(conn, expense.id)
    assert stored is not None
    assert stored.category_id == other
    cur = await conn.execute("SELECT detail FROM k_audit WHERE action = 'category_changed'")
    old = {"category_id": expense.category_id}
    assert (await cur.fetchone()) == ({"old": old, "fields": {"category_id": other}},)
    assert "category_changed" in await _audit_actions(conn, expense)


async def test_set_folder_and_document_file_record_without_audit(conn: Conn) -> None:
    """R-G25: where Drive put things is recorded, with no audit row."""
    expense = await _open(conn)
    proof = next(d for d in await expenses.documents(conn, expense.id) if d.kind == "payment_proof")
    before = await _audit_actions(conn, expense)
    await changes.set_folder(conn, expense.id, "folder-1", suffixed=False)
    await changes.set_document_file(conn, proof.id, "file-9", "Pago_1.jpg")
    stored = await expenses.get(conn, expense.id)
    assert stored is not None
    assert stored.folder_id == "folder-1"
    assert next(d for d in await expenses.documents(conn, expense.id) if d.id == proof.id).file_id == "file-9"
    assert await _audit_actions(conn, expense) == before


async def test_a_cancelled_expense_frees_its_invoice_number(conn: Conn) -> None:
    """R-G13: a number filed on an expense that was then cancelled is no longer taken for the vendor."""
    expense = await _open(conn, paid=False)
    await changes.file_invoice(conn, expense.id, _invoice(), actor="ana", now=NOW)
    assert await changes.number_taken(conn, expense.party_id, "F001-123")

    await changes.cancel(conn, expense.id, actor="ana", now=NOW)

    assert not await changes.number_taken(conn, expense.party_id, "F001-123")


type Change = Callable[[Conn, int], Awaitable[object]]


async def _cancel(conn: Conn, expense_id: int) -> None:
    await changes.cancel(conn, expense_id, actor="ana", now=NOW)


async def _pay(conn: Conn, expense_id: int) -> None:
    await changes.add_payment(conn, expense_id, _payment(), actor="ana", now=NOW)


async def _invoice_filed(conn: Conn, expense_id: int) -> None:
    await changes.file_invoice(conn, expense_id, _invoice(), actor="ana", now=NOW)


async def _no_invoice(conn: Conn, expense_id: int) -> None:
    await changes.mark_no_invoice(conn, expense_id, actor="ana", now=NOW)


async def _race(pool: Pool, first: Change, second: Change) -> tuple[Expense, str]:
    """Run ``second`` while ``first`` is not yet committed; return the expense and what refused ``second``."""
    async with pool.connection() as setup:
        expense = await _open(setup, paid=False)
    async with pool.connection() as one, pool.connection() as two:

        async def _second() -> None:
            async with two.transaction():
                await second(two, expense.id)

        task: asyncio.Task[None] | None = None
        try:
            async with one.transaction():
                await first(one, expense.id)
                task = asyncio.create_task(_second())
                await _until_blocked_or_done(one, two, task)
            try:
                await task
                refused = ""
            except ValueError as err:
                refused = str(err)
        finally:
            if task is not None:
                if not task.done():
                    task.cancel()
                await asyncio.gather(task, return_exceptions=True)
    async with pool.connection() as check:
        stored = await expenses.get(check, expense.id)
    assert stored is not None
    return stored, refused


async def _until_blocked_or_done(watch: Conn, other: Conn, task: asyncio.Task[None]) -> None:
    async with asyncio.timeout(10):
        while not task.done():
            cur = await watch.execute("SELECT cardinality(pg_blocking_pids(%s))", (other.info.backend_pid,))
            row = await cur.fetchone()
            if row is not None and row[0]:
                return
            await asyncio.sleep(0.02)


async def test_no_invoice_waits_for_a_filing_in_progress(db_pool: Pool) -> None:
    """R-G14: an invoice being filed is not overwritten with "no invoice"."""
    stored, refused = await _race(db_pool, _invoice_filed, _no_invoice)

    assert stored.invoice_state == "filed"
    assert "already has its invoice" in refused


async def test_cancel_waits_for_a_payment_in_progress(db_pool: Pool) -> None:
    """R-G8: an expense getting its payment is not cancelled."""
    stored, refused = await _race(db_pool, _pay, _cancel)

    assert stored.state == "open"
    assert "has a payment" in refused


async def test_a_payment_waits_for_a_cancel_in_progress(db_pool: Pool) -> None:
    """R-G8, R-G11: an expense being cancelled gets no payment."""
    stored, refused = await _race(db_pool, _cancel, _pay)

    async with db_pool.connection() as conn:
        assert await expenses.payments(conn, stored.id) == []
    assert stored.state == "cancelled"
    assert "is cancelled" in refused
