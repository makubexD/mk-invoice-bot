"""R-G66, R-G59: the tip of an expense that already exists, offered when it is paid above its invoice.

The offer and the write are tried on their own, with the example config's owner. The tap on "Es
propina" goes through a chat, whose owner and ``gastos`` holder are ``catalog_chat``'s.
"""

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

from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is a fixture, which _clean asks for
    DB_CHATTER,
    Replies,
    clean_catalog_chat,
)
from integration.catalog_chat import OWNER as CHAT_OWNER
from integration.catalog_db import COMPANY_RUC, catalog_fake_sunat, clear_catalog
from integration.expenses_db import add_party, category_id, clear_expenses
from integration.expenses_fakes import SETTINGS, FakeFolders, FakeMedia, FakeSheet
from integration.task_context import CFG, task_context
from integration.test_expenses_after import _World
from invoicebot.channels.base import OutboundMessage
from invoicebot.kernel.access import Roles
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.registry import TaskContext
from invoicebot.kernel.storage import Cell
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules.expenses import after, book, capture_tip, changes, expenses, module, month_check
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
BOOK = (SETTINGS["book"]["spreadsheet_id"], SETTINGS["book"]["tab"])
#: The sheet's column C, counted from 0.
CONCEPT_COLUMN = 2
CONCEPT = "(01_Resto) -- FF02-2830"
WITH_TIP = f"{CONCEPT} [+3 DE PROPINA]"
#: What an old button is answered with when no question is open.
HOME = ["GA-001"]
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
async def _clean(db_pool: Pool, clean_catalog_chat: None) -> AsyncIterator[None]:  # noqa: F811  the imported fixture, asked for so that it empties ``k_people`` before the owner is added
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


async def _overpaid(pool: Pool, folders: FakeFolders) -> tuple[str, ...]:
    """Return the expenses November's check names as paid above their invoice."""
    async with pool.connection() as conn:
        found = await month_check.run(conn, ERP, folders.root_id, folders.children, 2026, 11)
    return found.overpaid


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

    before = await _overpaid(db_pool, folders)
    await _set_tip(db_pool, expense)

    assert (before, await _overpaid(db_pool, folders)) == ((expense.number,), ())


# --- A tap on "Es propina" ---


@pytest.fixture
def world(db_pool: Pool, tmp_path: Path) -> _World:
    return _World(db_pool, tmp_path, FakeFolders("root"), FakeSheet())


def _tap(expense_id: int, cents: int = 300) -> str:
    """Return the id of GA-643's button for that expense and amount."""
    return f"gas_captip_{expense_id}_{cents}"


def _rules(replies: Replies) -> list[str | None]:
    return [sent.rule_id for sent in replies]


def _concepts(sheet: FakeSheet) -> list[Cell]:
    """Return the concept of each row of the book's sheet, top down."""
    return [row[CONCEPT_COLUMN] for _, row in sorted(sheet.grid.get(BOOK, {}).items())]


async def _tips_written(pool: Pool, expense: Expense) -> tuple[Decimal | None, int]:
    """Return the expense's tip and how many times one was audited."""
    async with pool.connection() as conn:
        stored = await expenses.get(conn, expense.id)
        cur = await conn.execute("SELECT count(*) FROM k_audit WHERE action = 'tip_set'")
        audited = await cur.fetchone()
    assert stored is not None
    assert audited is not None
    return stored.tip, audited[0]


async def test_a_tap_on_es_propina_writes_the_tip_and_rewrites_the_sheet_row(
    db_pool: Pool, world: _World
) -> None:
    """R-G66, R-G59: 115.80 paid for 112.80, a tap on the button of 3.00: GA-645 names S/ 3.00, the row
    on the sheet takes the tip's mark after the job, and the month's check no longer names the expense."""
    expense = await _expense(db_pool)
    chat = world.chat()
    on_sheet = after.after_message(await world.env(chat), expense.id, person=CHAT_OWNER, rewrite=False)
    await world.run(chat, on_sheet)
    before = (_concepts(world.sheet), await _overpaid(db_pool, world.folders))

    done = await chat.press(_tap(expense.id))

    assert [(sent.rule_id, sent.text) for sent in done] == [
        ("GA-645", f"Gastos\nListo: el gasto {expense.number} queda con S/ 3.00 de propina.")
    ]
    assert before == ([CONCEPT], (expense.number,))
    assert (_concepts(world.sheet), await _overpaid(db_pool, world.folders)) == ([WITH_TIP], ())
    assert await _tips_written(db_pool, expense) == (TIP, 1)


async def test_a_second_tap_on_es_propina_is_an_old_button(db_pool: Pool, world: _World) -> None:
    """R-G66: the expense has its tip, so the same button shows the home: one tip, one audit row."""
    expense = await _expense(db_pool)
    chat = world.chat()
    await chat.press(_tap(expense.id))
    writes = len(world.sheet.writes)

    again = await chat.press(_tap(expense.id))

    assert _rules(again) == HOME
    assert await _tips_written(db_pool, expense) == (TIP, 1)
    assert len(world.sheet.writes) == writes


async def test_a_payment_saved_since_makes_the_button_old(db_pool: Pool, world: _World) -> None:
    """R-G66: 10.00 more was paid, so 13.00 is over: the button that says 3.00 writes nothing."""
    expense = await _expense(db_pool)
    async with db_pool.connection() as conn:
        await _pay(conn, expense, "10.00")

    replies = await world.chat().press(_tap(expense.id))

    assert _rules(replies) == HOME
    assert await _tips_written(db_pool, expense) == (None, 0)


async def test_only_who_may_change_the_expense_writes_its_tip(db_pool: Pool, world: _World) -> None:
    """R-G66, R-G23: a ``gastos`` holder who did not create the expense is shown the home and nothing is
    written; the owner's tap on the same button writes the tip."""
    expense = await _expense(db_pool)

    refused = await world.chat(DB_CHATTER).press(_tap(expense.id))
    between = await _tips_written(db_pool, expense)
    done = await world.chat().press(_tap(expense.id))

    assert (_rules(refused), between) == (HOME, (None, 0))
    assert _rules(done) == ["GA-645"]
    assert await _tips_written(db_pool, expense) == (TIP, 1)


@pytest.mark.parametrize(
    ("case", "pressed"),
    [
        pytest.param({"cancelled": True}, "gas_captip_{id}_300", id="cancelled"),
        pytest.param({}, "gas_captip_{other}_300", id="no-such-expense"),
        pytest.param({}, "gas_captip_{id}_0", id="an-amount-of-0"),
        pytest.param({}, "gas_captip_{id}", id="no-amount"),
    ],
)
async def test_a_button_that_names_no_tip_to_write_is_an_old_button(
    db_pool: Pool, world: _World, case: dict[str, Any], pressed: str
) -> None:
    """R-G66: a cancelled expense, an id that does not exist, an amount of 0 and no amount: the home."""
    expense = await _expense(db_pool, **case)

    replies = await world.chat().press(pressed.format(id=expense.id, other=expense.id + 1))

    assert _rules(replies) == HOME
    assert await _tips_written(db_pool, expense) == (None, 0)
