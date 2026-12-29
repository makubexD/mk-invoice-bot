"""The monthly comparison, against real Postgres and a fake Drive (R-G19, R-G34, R-G59)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest
import pytest_asyncio

from integration.expenses_db import add_party, category_id, clear_expenses
from integration.expenses_fakes import SETTINGS, FakeFolders
from integration.test_bank_month_lines import PEN, _file
from integration.test_expenses_after import Pool
from integration.test_expenses_channels import OPENED, OWNER, PAID, _expense
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.storage import INBOX_FOLDER, NO_EXPENSE_FOLDER
from invoicebot.modules.expenses import changes, expenses, month_check, names
from invoicebot.modules.expenses.records import Expense, InvoiceFile, NewExpense

pytestmark = pytest.mark.asyncio(loop_scope="session")

_BANK = {"statements_folder_id": "root", "accounts": [PEN]}
_ERP = ErpConfig(enabled=("expenses", "bank"), modules={"expenses": SETTINGS, "bank": _BANK})
_ROOT = SETTINGS["facturas_folder_id"]
_MONTH = f"{_ROOT}/2026/11/Compras - Pagos"


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def _no_expenses(db_pool: Pool) -> AsyncIterator[None]:
    async with db_pool.connection() as conn:
        await clear_expenses(conn)
    yield
    async with db_pool.connection() as conn:
        await clear_expenses(conn)


@pytest.fixture
def folders() -> FakeFolders:
    return FakeFolders(_ROOT)


async def _row(pool: Pool, concept: str, day: date, *, state: str = "present", out: str = "10.00") -> None:
    async with pool.connection() as conn:
        await conn.execute(
            "INSERT INTO expenses_book_rows (origin, idem_key, sheet_code, row_date, date_text, concept, "
            "out_pen, state) VALUES ('owner', %s, 'BCA', %s, 'x', %s, %s, %s)",
            (uuid4().hex, day, concept, Decimal(out), state),
        )


async def _check(pool: Pool, folders: FakeFolders, erp: ErpConfig = _ERP) -> month_check.Findings:
    async with pool.connection() as conn:
        return await month_check.run(conn, erp, _ROOT, folders.children, 2026, 11)


def _concept(expense: Expense) -> str:
    return f"({expense.folder_name}) -- F001-1"


async def test_expenses_and_folders_are_split_by_whether_they_have_a_row(
    db_pool: Pool, folders: FakeFolders
) -> None:
    """R-G19: a hand-made folder counts like an expense; a later month's row still pays it."""
    paid = await _expense(db_pool)
    unpaid = await _expense(db_pool, nn_before=1)
    folders.mkdir(f"{_MONTH}/30_Taller")
    folders.mkdir(f"{_MONTH}/31_Imprenta")
    await _row(db_pool, _concept(paid), date(2026, 11, 20))
    await _row(db_pool, "(30_Taller) -- F001-2", date(2027, 1, 5))

    found = await _check(db_pool, folders)

    assert found.ok == 2
    assert found.unpaid == tuple(sorted([unpaid.folder_name, "31_Imprenta"]))


async def test_a_row_may_name_a_folder_of_the_two_months_before(db_pool: Pool, folders: FakeFolders) -> None:
    """R-G19: only a row naming no folder of the three months is reported."""
    folders.mkdir(f"{_ROOT}/2026/09/Compras - Pagos/7_Taller")
    await _row(db_pool, "(7_Taller) -- F001-1", date(2026, 11, 2))
    await _row(db_pool, "(8_Nadie) -- F001-2", date(2026, 11, 3))
    await _row(db_pool, "COMISION BANCARIA", date(2026, 11, 4))

    found = await _check(db_pool, folders)

    assert found.rows_without_folder == ("(8_Nadie) -- F001-2",)


async def test_missing_invoices_name_their_vendor(db_pool: Pool, folders: FakeFolders) -> None:
    """R-G19: invoices still missing, by vendor; a cancelled expense expects nothing."""
    expense = await _expense(db_pool)
    cancelled = await _expense(db_pool, nn_before=1)
    async with db_pool.connection() as conn:
        await changes.cancel(conn, cancelled.id, actor="o", now=cancelled.created_at)

    found = await _check(db_pool, folders)

    assert found.missing_invoices == ((expense.number, "Grifo Sur"),)
    assert found.unpaid == (expense.folder_name,)


async def test_a_missing_invoice_with_the_receipts_photo_is_named_so(
    db_pool: Pool, folders: FakeFolders
) -> None:
    """R-G19, D260: an expense whose photo stands in for its PDF is named with that note; others are not."""
    photo = await _expense(db_pool)
    plain = await _expense(db_pool, nn_before=1)
    async with db_pool.connection() as conn:
        await conn.execute(
            "INSERT INTO expenses_documents (expense_id, kind, expected, label, created_by, created_at) "
            "VALUES (%s, 'other', false, %s, %s, %s)",
            (photo.id, names.PHOTO_LABEL, OWNER, photo.created_at),
        )

    found = await _check(db_pool, folders)

    assert set(found.missing_invoices) == {(photo.number, "Grifo Sur"), (plain.number, "Grifo Sur")}
    assert found.photo_numbers == (photo.number,)


async def test_one_number_with_two_names_is_reported(db_pool: Pool, folders: FakeFolders) -> None:
    """R-G19: one NN used by two names."""
    folders.mkdir(f"{_MONTH}/14_Taller")
    folders.mkdir(f"{_MONTH}/14_Imprenta")

    found = await _check(db_pool, folders)

    assert found.shared_numbers == ((14, ("Imprenta", "Taller")),)


async def test_the_receipt_folders_are_not_folders_of_the_month(db_pool: Pool, folders: FakeFolders) -> None:
    """E-D882: ``00_Por registrar`` and ``00_No es gasto`` hold receipts; the check names neither."""
    inbox = folders.mkdir(f"{_MONTH}/{INBOX_FOLDER}")
    folders.mkdir(f"{_MONTH}/{NO_EXPENSE_FOLDER}")
    await folders.put_file(inbox, "20999999991_F001-7.pdf", b"x", "application/pdf")
    folders.mkdir(f"{_MONTH}/14_Taller")

    found = await _check(db_pool, folders)

    assert found.unpaid == ("14_Taller",)
    assert found.shared_numbers == ()
    assert found.pending_with_pdf == ()
    assert found.ok == 0


async def test_a_pending_folder_holding_a_pdf_is_reported(db_pool: Pool, folders: FakeFolders) -> None:
    """R-G19: the name still says PENDIENTE but the invoice is there."""
    full = folders.mkdir(f"{_MONTH}/14_Taller PENDIENTE")
    folders.mkdir(f"{_MONTH}/15_Imprenta PENDIENTE")
    await folders.put_file(full, "factura.pdf", b"x", "application/pdf")
    await _row(db_pool, "(14_Taller) -- F001-1", date(2026, 11, 2))

    found = await _check(db_pool, folders)

    assert found.pending_with_pdf == ("14_Taller PENDIENTE",)
    assert found.ok == 1


async def test_a_pdf_proof_in_a_pending_folder_is_not_an_invoice(db_pool: Pool, folders: FakeFolders) -> None:
    """R-G19, E-D144: a payment or refund proof in PDF is not reported."""
    folder = folders.mkdir(f"{_MONTH}/14_Taller -- FACTURA PENDIENTE")
    for name in (names.proof_file_name(1, "pdf"), names.proof_file_name(1, "pdf", "in")):
        await folders.put_file(folder, name, b"x", "application/pdf")

    found = await _check(db_pool, folders)

    assert found.pending_with_pdf == ()


async def test_a_payment_above_the_invoice_is_reported(db_pool: Pool, folders: FakeFolders) -> None:
    """R-G19: payments above the invoice total."""
    over = await _expense(db_pool, paid=True)
    equal = await _expense(db_pool, paid=True, nn_before=1)
    async with db_pool.connection() as conn:
        for expense, total in ((over, "1199.99"), (equal, "1200.00")):
            await conn.execute(
                "UPDATE expenses_expenses SET invoice_state = 'filed', invoice_kind = 'factura', "
                "invoice_doc = 'F001-1', invoice_total = %s, invoice_currency = 'PEN', "
                "invoice_file_id = 'f' WHERE id = %s",
                (Decimal(total), expense.id),
            )

    found = await _check(db_pool, folders)

    assert found.overpaid == (over.number,)


async def _receipt_paid_with(pool: Pool, tip: str | None, extra: str | None) -> Expense:
    """Open an expense paid 115.80 for an invoice of 112.80, with a tip and a second payment on request."""
    payment = replace(PAID, amount=Decimal("115.80"), tip=None if tip is None else Decimal(tip))
    invoice = InvoiceFile("factura", "FF02-2830", Decimal("112.80"), "PEN", "file-1", "Factura_FF02-2830.pdf")
    async with pool.connection() as conn:
        party = await add_party(conn, "Resto")
        category = await category_id(conn, "Combustible")
        new = NewExpense(2026, 11, (), party, "Resto", category, True, payment)
        expense = await expenses.open_expense(conn, new, actor=OWNER, now=OPENED)
        await changes.file_invoice(conn, expense.id, invoice, actor=OWNER, now=OPENED)
        if extra is not None:
            second = replace(PAID, amount=Decimal(extra))
            await changes.add_payment(conn, expense.id, second, actor=OWNER, now=OPENED)
    return expense


@pytest.mark.parametrize(
    ("tip", "extra", "listed"),
    [("3.00", None, False), ("3.00", "1.00", True), (None, None, True)],
)
async def test_a_confirmed_tip_is_not_a_payment_above_the_invoice(
    db_pool: Pool, folders: FakeFolders, tip: str | None, extra: str | None, listed: bool
) -> None:
    """R-G59: total plus tip is not overpaid; anything above it is, and so is the same sum with no tip."""
    expense = await _receipt_paid_with(db_pool, tip, extra)

    found = await _check(db_pool, folders)

    assert found.overpaid == ((expense.number,) if listed else ())


async def test_the_bank_lines_sum_the_months_present_rows(db_pool: Pool, folders: FakeFolders) -> None:
    """R-G34: a gone row and another month's row are not summed; without a statement it says so."""
    await _row(db_pool, "a", date(2026, 11, 2), out="10.00")
    await _row(db_pool, "b", date(2026, 11, 3), out="5.00", state="gone")
    await _row(db_pool, "c", date(2026, 12, 1), out="7.00")
    async with db_pool.connection() as conn, conn.transaction(force_rollback=True):
        await _file(conn, "BA-PEN", "0.00", "10.00")
        found = await month_check.run(conn, _ERP, _ROOT, folders.children, 2026, 11)

    assert [line.ok for line in found.bank] == [True]


async def test_without_the_bank_module_there_are_no_bank_lines(db_pool: Pool, folders: FakeFolders) -> None:
    """R-G34: no ``modules.bank``."""
    erp = ErpConfig(enabled=("expenses",), modules={"expenses": SETTINGS})

    assert (await _check(db_pool, folders, erp)).bank == ()


async def test_a_row_linked_to_the_expense_pays_it_whatever_its_date(
    db_pool: Pool, folders: FakeFolders
) -> None:
    """A proof dated before the month's first day is still the payment of an expense opened in it."""
    expense = await _expense(db_pool)
    async with db_pool.connection() as conn:
        await conn.execute(
            "INSERT INTO expenses_book_rows (origin, idem_key, sheet_code, row_date, date_text, concept, "
            "out_pen, state, expense_id) VALUES ('owner', %s, 'BCA', %s, 'x', 'proof', 10, 'present', %s)",
            (uuid4().hex, date(2026, 10, 30), expense.id),
        )

    found = await _check(db_pool, folders)

    assert found.unpaid == ()
    assert found.ok == 1
