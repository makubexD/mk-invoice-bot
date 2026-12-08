"""Money in with no expense, and cash, against real Postgres and a fake sheet (mvp2b R-Q16, R-Q17)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest
import pytest_asyncio

from integration.expenses_db import clear_expenses
from integration.expenses_fakes import SETTINGS, FakeFolders, FakeSheet
from invoicebot.kernel.storage import Cell
from invoicebot.modules.expenses import api, book, book_owner
from invoicebot.modules.expenses.records import ExpensesEnv
from invoicebot.modules.expenses.settings import ExpenseSettings

pytestmark = pytest.mark.asyncio(loop_scope="session")

NOW = datetime(2026, 11, 14, 15, 0, tzinfo=UTC)
SALES = {"ventas"}
BANK = {"code": "BA-PEN", "name": "Banco A", "currency": "PEN", "sheet_code": "BA"}


def _settings(**changes: Any) -> ExpenseSettings:
    return ExpenseSettings.model_validate({**SETTINGS, "accounts": [BANK], **changes})


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def _no_expenses(db_pool: Any) -> AsyncIterator[None]:
    async with db_pool.connection() as conn:
        await clear_expenses(conn)
    yield
    async with db_pool.connection() as conn:
        await clear_expenses(conn)


@pytest.fixture
def env(tmp_path: Path) -> ExpensesEnv:
    return ExpensesEnv(
        FakeFolders("root"),
        FakeSheet(),
        _settings(),
        tmp_path,
        ZoneInfo("America/Lima"),
        asyncio.Lock(),
        asyncio.Lock(),
    )


def _income(
    env: ExpensesEnv, amount: str = "100.50", currency: str = "PEN", code: str = "BA-PEN"
) -> api.NewIncome:
    account = api.account_of(env.settings, code, currency)  # type: ignore[arg-type]  # PEN or USD
    return api.NewIncome(account, date(2026, 11, 13), Decimal(amount), currency, "Cliente COT-1")


async def _add(pool: Any, env: ExpensesEnv, income: api.NewIncome, ref: str = "r1") -> int:
    async with pool.connection() as conn:
        return await api.add_income(conn, SALES, income, person="luis", ref=ref, now=NOW)


async def _append(pool: Any, env: ExpensesEnv) -> book.AppendResult:
    return await book.append_pending(pool.connection, env.sheets, env.settings.book, NOW)


async def _cells(env: ExpensesEnv, row: int) -> list[Cell]:
    found = await env.sheets.read(env.settings.book.spreadsheet_id, env.settings.book.tab, row, row, "A", "G")
    return found[0] if found else []


async def _rows(pool: Any) -> list[tuple[str, str, str]]:
    async with pool.connection() as conn:
        cur = await conn.execute("SELECT origin, kind, state FROM expenses_book_rows ORDER BY id")
        return [tuple(found) for found in await cur.fetchall()]


async def _put(env: ExpensesEnv, row: int, values: list[Cell]) -> None:
    await env.sheets.write(env.settings.book.spreadsheet_id, env.settings.book.tab, row, "A", values)


async def test_an_income_is_written_once_in_the_in_column(db_pool: Any, env: ExpensesEnv) -> None:
    """R-Q16: one receipt is one row across two calls and two runs, in soles' "in" column."""
    first = await _add(db_pool, env, _income(env))
    assert await _add(db_pool, env, _income(env)) == first

    assert (await _append(db_pool, env)).written == [7]
    assert (await _append(db_pool, env)).written == []

    assert await _cells(env, 7) == [
        "BA",
        "13/11/2026",
        "Cliente COT-1",
        Decimal("100.50"),
        None,
        None,
        None,
    ]
    assert await _rows(db_pool) == [("bot", "income", "present")]


async def test_cash_takes_the_setting_name_and_the_payment_currency(db_pool: Any, env: ExpensesEnv) -> None:
    """R-Q17: cash has no currency of its own, and the book names it by the setting."""
    env = replace(env, settings=_settings(cash_sheet_code="Caja"))
    await _add(db_pool, env, _income(env, "20", "USD", "CASH"))

    await _append(db_pool, env)

    assert (await _cells(env, 7))[:1] + (await _cells(env, 7))[3:] == ["Caja", None, None, Decimal(20), None]


@pytest.mark.parametrize(
    "changes",
    [{"accounts": [{**BANK, "code": "CASH"}]}, {"cash_sheet_code": "ba"}],
    ids=["a bank coded CASH", "cash named as a bank"],
)
async def test_a_bank_account_may_not_pass_for_cash(changes: dict[str, Any]) -> None:
    """R-Q17: the code and the book name of cash are its own."""
    with pytest.raises(ValueError, match="cash"):
        _settings(**changes)


async def test_ventas_adds_income_and_nothing_else(db_pool: Any, env: ExpensesEnv) -> None:
    """E-D154: the area adds that row kind only; ``gastos`` alone does not."""
    async with db_pool.connection() as conn:
        with pytest.raises(api.ExpensesDenied):
            await api.add_income(conn, {"gastos"}, _income(env), person="ana", ref="r", now=NOW)
        with pytest.raises(api.ExpensesDenied):
            await api.add_payment(
                conn,
                SALES,
                env,
                person="luis",
                expense_id=1,
                payment=None,
                proof=None,
                now=NOW,  # type: ignore[arg-type]  # refused first
            )


@pytest.mark.parametrize("amount", ["0", "-5", "NaN"])
async def test_an_income_is_more_than_zero(db_pool: Any, env: ExpensesEnv, amount: str) -> None:
    """R-Q16: anything else is refused before a row exists."""
    with pytest.raises(ValueError, match="zero"):
        await _add(db_pool, env, _income(env, amount))
    assert await _rows(db_pool) == []


async def _correct(db_pool: Any, env: ExpensesEnv, row_id: int, income: api.NewIncome) -> api.Correction:
    return await api.correct_income(
        db_pool.connection, SALES, env.sheets, env.settings.book, row_id, income, person="luis", now=NOW
    )


async def test_a_correction_rewrites_only_its_row(db_pool: Any, env: ExpensesEnv) -> None:
    """R-Q16: found where it moved to, changed to another currency, and the old amount cleared."""
    row_id = await _add(db_pool, env, _income(env))
    await _add(db_pool, env, _income(env, "7"), ref="r2")
    await _append(db_pool, env)
    mine, other = await _cells(env, 7), await _cells(env, 8)
    await _put(env, 7, other)
    await _put(env, 8, mine)

    assert await _correct(db_pool, env, row_id, _income(env, "30", "USD", "CASH")) == "corrected"

    assert await _cells(env, 7) == other
    assert (await _cells(env, 8))[3:] == [None, None, Decimal(30), None]
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT actor_profile_id FROM k_audit WHERE action = 'income_corrected'")
        assert await cur.fetchall() == [("luis",)]


async def test_a_row_not_yet_on_the_sheet_is_corrected_before_it_is_written(
    db_pool: Any, env: ExpensesEnv
) -> None:
    """R-Q16: the pending append lands the corrected values."""
    row_id = await _add(db_pool, env, _income(env))

    assert await _correct(db_pool, env, row_id, _income(env, "99")) == "corrected"
    await _append(db_pool, env)

    assert (await _cells(env, 7))[3] == Decimal(99)


async def test_a_missing_row_is_reported_not_guessed(db_pool: Any, env: ExpensesEnv) -> None:
    """R-G16: nothing is written when the row is not on the sheet."""
    row_id = await _add(db_pool, env, _income(env))
    await _append(db_pool, env)
    await _put(env, 7, [None] * 7)

    assert await _correct(db_pool, env, row_id, _income(env, "99")) == "not_found"

    assert await _cells(env, 7) in ([], [None] * 7)
    assert await _rows(db_pool) == [("bot", "income", "gone")]


async def test_a_duplicated_row_is_reported_not_guessed(db_pool: Any, env: ExpensesEnv) -> None:
    """R-G16: two equal rows away from its place are left as they are."""
    row_id = await _add(db_pool, env, _income(env))
    await _append(db_pool, env)
    mine = await _cells(env, 7)
    await _put(env, 7, [None] * 7)
    await _put(env, 9, mine)
    await _put(env, 10, mine)

    assert await _correct(db_pool, env, row_id, _income(env, "99")) == "ambiguous"

    assert await _cells(env, 9) == mine
    assert await _cells(env, 10) == mine


async def test_the_owner_sync_leaves_an_income_row_alone(db_pool: Any, env: ExpensesEnv) -> None:
    """R-G17, R-Q16: it is not taken for an owner's row nor retired."""
    await _add(db_pool, env, _income(env))
    await _append(db_pool, env)

    synced = await book_owner.sync_owner_rows(db_pool.connection, env.sheets, env.settings.book, NOW)

    assert (synced.added, synced.gone) == (0, [])
    assert await _rows(db_pool) == [("bot", "income", "present")]
