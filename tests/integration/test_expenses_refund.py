"""A refund on an expense: money in, its proof and its book row (mvp2b R-Q16, E-D145)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
import pytest_asyncio

from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    OWNER,
    clean_catalog_chat,
)
from integration.expenses_db import clear_expenses
from integration.expenses_fakes import FakeFolders, FakeSheet
from integration.test_expenses_after import (
    ACCOUNT,
    FIRST_ROW,
    NOW,
    Pool,
    _file_invoice,
    _paid_expense,
    _World,
)
from invoicebot.modules.expenses import api, book, changes, expenses
from invoicebot.modules.expenses.records import Expense, ExpensesEnv, NewPayment

pytestmark = pytest.mark.asyncio(loop_scope="session")

_BOOK = ("book-sheet-id", "2026")


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def _no_expenses(db_pool: Pool) -> AsyncIterator[None]:
    async with db_pool.connection() as conn:
        await clear_expenses(conn)
    yield
    async with db_pool.connection() as conn:
        await clear_expenses(conn)


@pytest.fixture
def world(db_pool: Pool, tmp_path: Path) -> _World:
    return _World(db_pool, tmp_path, FakeFolders("root"), FakeSheet())


async def _setup(world: _World) -> tuple[ExpensesEnv, Expense]:
    env = await world.env(world.chat())
    return env, await _paid_expense(world, env)


async def _refund(world: _World, env: ExpensesEnv, expense: Expense, amount: str) -> None:
    payment = NewPayment(Decimal(amount), "PEN", date(2026, 11, 15), ACCOUNT, "jpg")
    async with world.pool.connection() as conn:
        await api.add_refund(
            conn,
            {"admin"},
            env,
            person=OWNER,
            expense_id=expense.id,
            payment=payment,
            proof=b"back",
            now=NOW,
        )


@pytest.mark.parametrize(("amount", "left"), [("1200.00", "0.00"), ("200.00", "1000.00")])
async def test_a_refund_counts_as_a_negative_payment(world: _World, amount: str, left: str) -> None:
    """R-G14, R-Q16: a full or partial refund lowers what the expense has paid."""
    env, expense = await _setup(world)

    await _refund(world, env, expense, amount)

    async with world.pool.connection() as conn:
        assert await changes.paid(conn, expense.id) == {"PEN": Decimal(left)}
        shown = await expenses.payments(conn, expense.id)
    assert [p.direction for p in shown] == ["out", "in"]


async def test_refund_proofs_are_numbered_apart_from_payments(world: _World) -> None:
    """R-Q16: ``Devolucion_01`` sits beside ``Pago_01``, and the next payment is ``Pago_02``."""
    env, expense = await _setup(world)
    await _refund(world, env, expense, "10")
    await _refund(world, env, expense, "20")
    more = NewPayment(Decimal(5), "PEN", date(2026, 11, 16), ACCOUNT, "jpg")
    async with world.pool.connection() as conn:
        await api.add_payment(
            conn, {"admin"}, env, person=OWNER, expense_id=expense.id, payment=more, proof=b"p", now=NOW
        )
        found = [d.file_name for d in await expenses.documents(conn, expense.id) if d.kind == "payment_proof"]

    assert found == ["Pago_01.jpg", "Devolucion_01.jpg", "Devolucion_02.jpg", "Pago_02.jpg"]


async def test_the_refund_row_is_money_in_and_is_cleared_with_the_others(world: _World) -> None:
    """E-D145, R-G16: the "in" column with the expense's concept, rewritten when the invoice arrives."""
    env, expense = await _setup(world)
    await _refund(world, env, expense, "200.00")
    await book.append_pending(world.pool.connection, env.sheets, env.settings.book, NOW)
    paid, back = (world.sheet.grid[_BOOK][FIRST_ROW + n] for n in (0, 1))

    assert back[3:7] == [Decimal("200.00"), None, None, None]
    assert paid[3:7] == [None, Decimal("1200.00"), None, None]
    assert back[2] == paid[2]

    await _file_invoice(world, expense.id)
    await book.rewrite_expense(world.pool.connection, env.sheets, env.settings.book, expense.id, NOW)

    concepts = {world.sheet.grid[_BOOK][FIRST_ROW + n][2] for n in (0, 1)}
    assert concepts == {"(01_Grifo Sur) -- F001-123"}


async def test_an_expense_with_a_refund_cannot_be_cancelled(world: _World) -> None:
    """R-G12: a refund is a payment, so "Anular" stays closed."""
    env, expense = await _setup(world)
    await _refund(world, env, expense, "1200.00")

    async with world.pool.connection() as conn:
        with pytest.raises(ValueError, match="has a payment"):
            await changes.cancel(conn, expense.id, actor=OWNER, now=NOW)


async def test_the_button_opens_the_card_and_it_shows_the_money_back(world: _World) -> None:
    """R-Q16: another module's "Ver gasto" opens GA-009, with the refund marked."""
    env, expense = await _setup(world)
    await _refund(world, env, expense, "200.00")
    chat = world.chat()
    button = api.open_expense(expense.id, "Ver gasto")

    [card] = await chat.press(button.id)

    assert card.rule_id == "GA-009"
    assert "−S/ 200.00" in card.text  # the minus sign the card writes
