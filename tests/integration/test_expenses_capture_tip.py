"""R-G66, R-G59: the tip of an expense that already exists, offered when it is paid above its invoice."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from integration.catalog_db import COMPANY_RUC, catalog_fake_sunat, clear_catalog
from integration.expenses_db import add_party, category_id, clear_expenses
from integration.expenses_fakes import SETTINGS, FakeFolders, FakeMedia, FakeSheet
from integration.task_context import CFG, task_context
from invoicebot.channels.base import OutboundMessage
from invoicebot.kernel.access import Roles
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.registry import TaskContext
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules.expenses import book, capture_tip, changes, expenses, module, month_check
from invoicebot.modules.expenses.records import Expense, InvoiceFile, NewExpense, NewPayment
from invoicebot.modules.expenses.settings import Account

pytestmark = pytest.mark.asyncio(loop_scope="session")

Pool = AsyncConnectionPool[AsyncConnection[Any]]

NOW = datetime(2026, 11, 14, 15, 0, tzinfo=UTC)
OWNER = CFG.owner.profile
DAY = date(2026, 11, 14)
ACCOUNTS = {
    "PEN": Account(code="BA-PEN", name="Banco A soles", currency="PEN", sheet_code="BA"),
    "USD": Account(code="BA-USD", name="Banco A dólares", currency="USD", sheet_code="BA $"),
}
ERP = ErpConfig(enabled=("expenses",), modules={"expenses": SETTINGS})
TIP = Decimal("3.00")
#: What ``_expense`` takes for each expense that is not paid above its invoice, or may not be offered a tip.
NOT_OVER = [
    pytest.param({"paid": "112.80"}, id="paid-the-total"),
    pytest.param({"paid": "100.00"}, id="paid-less"),
    pytest.param({"total": None}, id="no-invoice-total"),
    pytest.param({"tip": "3.00"}, id="a-tip-already"),
    pytest.param({"cancelled": True}, id="cancelled"),
    pytest.param({"currency": "USD"}, id="paid-in-dollars-only"),
]


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def _clean(db_pool: Pool) -> AsyncIterator[None]:
    async with db_pool.connection() as conn:
        await clear_expenses(conn)
        await clear_catalog(conn)
        await conn.execute(
            "INSERT INTO k_people (profile_id, display_name, source, active, created_at) "
            "VALUES (%s, %s, 'config', true, %s) "
            "ON CONFLICT (profile_id) DO UPDATE SET active = true",
            (OWNER, "Dueño", NOW),
        )
        await conn.commit()
    yield
    async with db_pool.connection() as conn:
        await clear_expenses(conn)
        await clear_catalog(conn)


@pytest.fixture
def task(db_pool: Pool, tmp_path: Path) -> TaskContext:
    deps = ModuleDeps(
        sunat=catalog_fake_sunat(),
        company_ruc=COMPANY_RUC,
        folders=FakeFolders("root"),
        sheets=FakeSheet(),
        media=FakeMedia(),
        data_dir=tmp_path,
    )
    return task_context(db_pool, module.build(ERP, Roles(OWNER, frozenset()), deps), NOW)


async def _pay(conn: AsyncConnection[Any], expense: Expense, amount: str, currency: str = "PEN") -> None:
    payment = NewPayment(Decimal(amount), currency, DAY, ACCOUNTS[currency], None)
    await changes.add_payment(conn, expense.id, payment, actor=OWNER, now=NOW)


async def _expense(  # five choices, each a case of the step
    pool: Pool,
    *,
    paid: str = "115.80",
    currency: str = "PEN",
    total: str | None = "112.80",
    tip: str | None = None,
    cancelled: bool = False,
) -> Expense:
    """Open an expense paid ``paid`` in ``currency``, with a factura of ``total`` soles, and return it."""
    opening = NewPayment(
        Decimal(paid), currency, DAY, ACCOUNTS[currency], None, tip=None if tip is None else Decimal(tip)
    )
    async with pool.connection() as conn:
        new = NewExpense(
            2026,
            11,
            (),
            await add_party(conn, "Resto"),
            "Resto",
            await category_id(conn, "Combustible"),
            True,
            opening,
        )
        opened = await expenses.open_expense(conn, new, actor=OWNER, now=NOW)
        if total is not None:
            invoice = InvoiceFile("factura", "FF02-2830", Decimal(total), "PEN", "file-1", "Factura.pdf")
            await changes.file_invoice(conn, opened.id, invoice, actor=OWNER, now=NOW)
        if cancelled:
            # ``changes.cancel`` refuses an expense with a payment; only the state matters here.
            await conn.execute(
                "UPDATE expenses_expenses SET state = 'cancelled', cancelled_at = %s WHERE id = %s",
                (NOW, opened.id),
            )
        found = await expenses.get(conn, opened.id)
    assert found is not None
    return found


async def _offered(pool: Pool, task: TaskContext, expense: Expense) -> list[OutboundMessage]:
    """Offer the tip of ``expense`` to the owner and return what that queued."""
    async with pool.connection() as conn:
        cur = await conn.execute("SELECT coalesce(max(id), 0) FROM outbox")
        before = await cur.fetchone()
        assert before is not None
        await capture_tip.offer(task, conn, expense.id, OWNER)
        cur = await conn.execute("SELECT payload_json FROM outbox WHERE id > %s ORDER BY id", (before[0],))
        return [OutboundMessage.model_validate(found[0]) for found in await cur.fetchall()]


async def _set_tip(pool: Pool, expense: Expense, tip: Decimal = TIP) -> Expense:
    async with pool.connection() as conn:
        return await changes.set_tip(conn, expense.id, tip, actor=OWNER, now=NOW)


async def test_paid_over_is_what_was_paid_above_the_invoice(db_pool: Pool) -> None:
    """R-G66: an expense paid 115.80 for an invoice of 112.80 is paid 3.00 over."""
    expense = await _expense(db_pool)

    async with db_pool.connection() as conn:
        assert await changes.paid_over(conn, expense) == TIP


@pytest.mark.parametrize("case", NOT_OVER)
async def test_paid_over_is_none_for_an_expense_with_no_tip_to_offer(
    db_pool: Pool, case: dict[str, Any]
) -> None:
    """R-G66: not paid above the invoice in its currency, no total, a tip already or cancelled: None."""
    expense = await _expense(db_pool, **case)

    async with db_pool.connection() as conn:
        assert await changes.paid_over(conn, expense) is None


async def test_offer_names_the_amounts_and_carries_the_button(db_pool: Pool, task: TaskContext) -> None:
    """R-G66: GA-643 names what was paid, the total and the 3.00 over; its button holds the id and cents."""
    expense = await _expense(db_pool)

    [offer] = await _offered(db_pool, task, expense)

    assert offer.profile_id == OWNER
    assert offer.text == (
        f"Gastos\nEl gasto {expense.number} tiene pagado S/ 115.80 y su factura FF02-2830 es de S/ 112.80. "
        "Si los S/ 3.00 de más son propina, toca el botón."
    )
    assert [(button.id, button.title) for button in offer.buttons] == [
        (f"gas_captip_{expense.id}_300", "Es propina")
    ]


@pytest.mark.parametrize("case", NOT_OVER)
async def test_offer_sends_nothing_for_an_expense_with_no_tip_to_offer(
    db_pool: Pool, task: TaskContext, case: dict[str, Any]
) -> None:
    """R-G66: the same expenses get no GA-643."""
    expense = await _expense(db_pool, **case)

    assert await _offered(db_pool, task, expense) == []


async def test_set_tip_stores_the_tip_and_rewrites_the_pending_row(db_pool: Pool) -> None:
    """R-G66, R-G59: the tip reads back, the concept and the pending row end with its mark; one audit row."""
    expense = await _expense(db_pool)

    returned = await _set_tip(db_pool, expense)

    async with db_pool.connection() as conn:
        stored = await expenses.get(conn, expense.id)
        rows = await expenses.book_rows(conn, expense.id)
        cur = await conn.execute(
            "SELECT detail FROM k_audit WHERE module = 'expenses' AND action = 'tip_set' AND subject = %s",
            (f"expense:{expense.number}",),
        )
        audited = await cur.fetchall()
    assert stored is not None
    assert (stored.tip, returned) == (TIP, stored)
    assert book.concept_of(stored) == f"({expense.folder_name}) -- FF02-2830 [+3 DE PROPINA]"
    assert [row.concept for row in rows] == [book.concept_of(stored)]
    assert [row[0] for row in audited] == [{"fields": {"tip": "3.00"}}]


async def test_a_second_set_tip_is_refused(db_pool: Pool) -> None:
    """R-G66: an expense that has its tip takes no other."""
    expense = await _expense(db_pool)
    await _set_tip(db_pool, expense)

    with pytest.raises(changes.ExpenseMoved, match=r"is not paid 3\.00 above its invoice"):
        await _set_tip(db_pool, expense)


async def test_set_tip_refuses_another_amount(db_pool: Pool) -> None:
    """R-G66: 2.00 is not what the expense has paid above its invoice, so nothing is written."""
    expense = await _expense(db_pool)

    with pytest.raises(changes.ExpenseMoved, match=r"is not paid 2\.00 above its invoice"):
        await _set_tip(db_pool, expense, Decimal("2.00"))

    async with db_pool.connection() as conn:
        stored = await expenses.get(conn, expense.id)
    assert stored is not None
    assert stored.tip is None


async def test_set_tip_is_refused_after_a_payment_saved_meanwhile(db_pool: Pool) -> None:
    """R-G66: a second payment of 10.00 makes the 3.00 the text named stale."""
    expense = await _expense(db_pool)
    async with db_pool.connection() as conn:
        await _pay(conn, expense, "10.00")

    with pytest.raises(changes.ExpenseMoved, match=r"is not paid 3\.00 above its invoice"):
        await _set_tip(db_pool, expense)


async def test_set_tip_refuses_a_cancelled_expense(db_pool: Pool) -> None:
    """R-G66: a cancelled expense takes no tip."""
    expense = await _expense(db_pool, cancelled=True)

    with pytest.raises(changes.ExpenseMoved, match="is cancelled"):
        await _set_tip(db_pool, expense)


async def test_an_expense_with_its_tip_is_no_longer_overpaid(db_pool: Pool) -> None:
    """R-G66, R-G59: the month's comparison names the expense as paid over until the tip is set."""
    expense = await _expense(db_pool)
    folders = FakeFolders(SETTINGS["facturas_folder_id"])

    async def overpaid() -> tuple[str, ...]:
        async with db_pool.connection() as conn:
            found = await month_check.run(conn, ERP, folders.root_id, folders.children, 2026, 11)
        return found.overpaid

    before = await overpaid()
    await _set_tip(db_pool, expense)

    assert (before, await overpaid()) == ((expense.number,), ())
