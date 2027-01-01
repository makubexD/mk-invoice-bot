"""R-G81: a receipt from abroad registered by itself links to its statement line and takes the bank's day."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any

import pytest

from integration import test_expenses_reconcile as base
from integration.expenses_db import add_party, category_id
from integration.test_expenses_reconcile import (
    BANK_PEN,
    NOW,
    _account,
    _cells,
    _file_statement,
    _rows,
)
from invoicebot.kernel.registry import TaskContext
from invoicebot.modules.bank.lines import Line
from invoicebot.modules.expenses import api, book_owner, drive, matching, reconcile, sync
from invoicebot.modules.expenses.mail_auto import AUTO_ACTOR
from invoicebot.modules.expenses.records import ExpensesEnv, NewPayment

pytestmark = pytest.mark.asyncio(loop_scope="session")

# The fixtures of the reconcile tests, under the same names so pytest finds them here.
env = base.env
task = base.task
_no_expenses = base._no_expenses  # autouse

AMOUNT = Decimal("50.00")


def _line(day: int, amount: Decimal = AMOUNT, month: int = 11) -> Line:
    return Line(date(2026, month, day), "COMPRA EN LINEA EJEMPLO", "out", amount)


async def _receipt(  # noqa: PLR0913  # the values of one receipt
    db_pool: Any,
    env: ExpensesEnv,
    day: int,
    *,
    by: str = AUTO_ACTOR,
    name: str = "Nube Sur",
    month: int = 11,
    amount: Decimal = AMOUNT,
) -> int:
    """An expense ``by`` registered, paid on ``day`` of the statement's month; return its book row's id."""
    async with db_pool.connection() as conn:
        expense, staged = await api.create_expense(
            conn,
            {"admin"},
            env,
            person=by,
            opened_at=NOW,
            party_id=await add_party(conn, name),
            short_name=name,
            category_id=await category_id(conn, "Combustible"),
            payment=NewPayment(amount, "PEN", date(2026, month, day), _account(), "pdf"),
            proof=f"proof {name} {day}".encode(),
            now=NOW,
        )
        cur = await conn.execute("SELECT id FROM expenses_book_rows WHERE expense_id = %s", (expense.id,))
        row = await cur.fetchone()
    assert staged is not None
    assert row is not None
    await drive.stage(env.data_dir, staged)
    return int(row[0])


async def _links(db_pool: Any) -> list[tuple[int, int | None]]:
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT nn, book_row_id FROM bank_lines ORDER BY year, month, nn")
        return [(r[0], r[1]) for r in await cur.fetchall()]


async def _settle(
    db_pool: Any, env: ExpensesEnv, task: TaskContext, lines: list[Line], month: int = 11
) -> None:
    """Put the receipt on the sheet, then read the statement and match it."""
    await sync.run(env, task, itf_on=True)
    await _file_statement(db_pool, BANK_PEN["code"], 2026, month, lines)
    await sync.run(env, task, itf_on=True)


@pytest.mark.parametrize("after", [0, 1, 2, 3, 4])
async def test_a_line_up_to_four_days_after_links_with_no_question_and_sets_the_banks_day(
    db_pool: Any, env: ExpensesEnv, task: TaskContext, after: int
) -> None:
    """R-G81: one row, one line, 0 to 4 days later: linked; the row's day is the line's, on the sheet too."""
    row_id = await _receipt(db_pool, env, 3)

    await _settle(db_pool, env, task, [_line(3 + after)])

    assert await _links(db_pool) == [(1, row_id)]
    [row] = [each for each in await _rows(db_pool) if each.id == row_id]
    assert row.row_date == date(2026, 11, 3 + after)
    assert row.date_text == f"{3 + after:02d}/11/2026"
    assert (await _cells(env, row.sheet_row or 0))[1] == f"{3 + after:02d}/11/2026"
    assert len([each for each in await _rows(db_pool) if each.kind == "expense"]) == 1  # no second row
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT count(*) FROM k_audit WHERE action = 'day_corrected'")
        assert await cur.fetchone() == ((1 if after else 0),)


async def test_a_line_five_days_after_is_not_linked_and_the_day_stays(
    db_pool: Any, env: ExpensesEnv, task: TaskContext
) -> None:
    """R-G81: past four days nothing links it by itself; the row is listed as R-G43 does today."""
    row_id = await _receipt(db_pool, env, 3)

    await _settle(db_pool, env, task, [_line(8)])

    assert await _links(db_pool) == [(1, None)]
    [row] = [each for each in await _rows(db_pool) if each.id == row_id]
    assert row.row_date == date(2026, 11, 3)


async def test_two_rows_of_one_amount_leave_the_day_alone(
    db_pool: Any, env: ExpensesEnv, task: TaskContext
) -> None:
    """R-G81: two candidate rows for one line: the new rule does not fire, so no day moves."""
    first = await _receipt(db_pool, env, 3, name="Nube Sur")
    second = await _receipt(db_pool, env, 4, name="Otra Nube")

    await _settle(db_pool, env, task, [_line(7)])

    days = {each.id: each.row_date for each in await _rows(db_pool) if each.id in (first, second)}
    assert days == {first: date(2026, 11, 3), second: date(2026, 11, 4)}
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT count(*) FROM k_audit WHERE action = 'day_corrected'")
        assert await cur.fetchone() == (0,)


async def test_two_lines_of_one_amount_leave_the_day_alone(
    db_pool: Any, env: ExpensesEnv, task: TaskContext
) -> None:
    """R-G81: two candidate lines for one row: the new rule does not fire, so the day stays."""
    row_id = await _receipt(db_pool, env, 3)

    await _settle(db_pool, env, task, [_line(5), _line(6)])

    [row] = [each for each in await _rows(db_pool) if each.id == row_id]
    assert row.row_date == date(2026, 11, 3)


async def test_a_row_a_person_registered_is_never_moved(
    db_pool: Any, env: ExpensesEnv, task: TaskContext
) -> None:
    """R-G81: only an expense a receipt from abroad registered by itself takes the bank's day."""
    row_id = await _receipt(db_pool, env, 3, by="yo")

    await _settle(db_pool, env, task, [_line(5)])

    [row] = [each for each in await _rows(db_pool) if each.id == row_id]
    assert row.row_date == date(2026, 11, 3)
    assert await _links(db_pool) == [(1, row_id)]  # R-G43's own pass still links it, in its window


async def test_a_linked_row_is_not_taken_by_a_later_statement(
    db_pool: Any, env: ExpensesEnv, task: TaskContext
) -> None:
    """R-G81: the row is linked once; a line of the next statement in its window finds it held."""
    row_id = await _receipt(db_pool, env, 29)
    await _settle(db_pool, env, task, [_line(30)])
    assert await _links(db_pool) == [(1, row_id)]

    await _file_statement(db_pool, BANK_PEN["code"], 2026, 12, [_line(2, month=12)])
    await sync.run(env, task, itf_on=True)

    assert await _links(db_pool) == [(1, row_id), (1, None)]
    [row] = [each for each in await _rows(db_pool) if each.id == row_id]
    assert row.row_date == date(2026, 11, 30)


async def test_a_line_in_another_month_than_the_row_does_not_move_it(
    db_pool: Any, env: ExpensesEnv, task: TaskContext
) -> None:
    """R-G81: a row of 29 November and a line of 2 December: no move; the ordinary pass links it as today."""
    row_id = await _receipt(db_pool, env, 29)
    await sync.run(env, task, itf_on=True)
    await _file_statement(db_pool, BANK_PEN["code"], 2026, 12, [_line(2, month=12)])

    await sync.run(env, task, itf_on=True)

    [row] = [each for each in await _rows(db_pool) if each.id == row_id]
    assert row.row_date == date(2026, 11, 29)
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT count(*) FROM k_audit WHERE action = 'day_corrected'")
        assert await cur.fetchone() == (0,)


async def test_a_month_closed_or_matched_for_the_account_is_left_to_the_ordinary_pass() -> None:
    """R-G81: a line in a month closed or matched for the account does not settle a row's day."""
    rows = [matching.Row(1, date(2026, 11, 3), "out", AMOUNT, False)]
    lines = [matching.Line(1, date(2026, 11, 5), "COMPRA", "out", AMOUNT)]
    account = _account()

    open_month = reconcile._settled_on_bank_day(account, lines, rows, {1}, set())
    closed_month = reconcile._settled_on_bank_day(account, lines, rows, {1}, {(account.code, 2026, 11)})

    assert open_month == {1: 1}
    assert closed_month == {}


async def test_the_pure_rule_needs_an_automatic_row_and_an_ordinary_line() -> None:
    """R-G81: a row that was not registered by itself, or a fee line, pairs with nothing here."""
    day = date(2026, 11, 3)
    row = matching.Row(1, day, "out", AMOUNT, False)
    line = matching.Line(1, date(2026, 11, 5), "COMPRA", "out", AMOUNT)
    fee = matching.Line(2, date(2026, 11, 5), "COMISION MANTENIMIENTO", "out", AMOUNT)

    assert matching.bank_day_links([line], [row], {1}) == {1: 1}
    assert matching.bank_day_links([line], [row], set()) == {}
    assert matching.bank_day_links([fee], [row], {1}) == {}
    assert (
        matching.bank_day_links([matching.Line(3, date(2026, 11, 2), "X", "out", AMOUNT)], [row], {1}) == {}
    )


async def test_correcting_a_day_twice_writes_the_sheet_once_and_an_owner_row_is_refused(
    db_pool: Any, env: ExpensesEnv, task: TaskContext
) -> None:
    """R-G81: the day edit finds its row, is idempotent, and refuses a row the bot did not write."""
    row_id = await _receipt(db_pool, env, 3)
    await sync.run(env, task, itf_on=True)
    fix = book_owner.DayCorrection(row_id, date(2026, 11, 6))
    args = (task.transaction, env.sheets, env.settings.book, fix)

    assert await book_owner.correct_day(*args, actor="bot", now=NOW) == "corrected"
    writes = len(env.sheets.writes)  # type: ignore[attr-defined]  # the fake sheet counts them
    assert await book_owner.correct_day(*args, actor="bot", now=NOW) == "corrected"

    assert len(env.sheets.writes) == writes  # type: ignore[attr-defined]
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE expenses_book_rows SET origin = 'owner' WHERE id = %s", (row_id,))
    with pytest.raises(ValueError, match="not written by the bot"):
        await book_owner.correct_day(*args, actor="bot", now=NOW)


async def test_a_row_dated_after_the_line_is_a_rival_too() -> None:
    """R-G81: no other row of the amount in the line's window, on either side of it."""
    registered = matching.Row(1, date(2026, 11, 3), "out", AMOUNT, False)
    later = matching.Row(2, date(2026, 11, 7), "out", AMOUNT, False)
    line = matching.Line(1, date(2026, 11, 5), "COMPRA", "out", AMOUNT)

    assert matching.bank_day_links([line], [registered], {1}) == {1: 1}
    assert matching.bank_day_links([line], [registered, later], {1}) == {}
    assert matching.bank_day_links([line], [registered, later], {1, 2}) == {}


async def test_a_line_a_day_before_the_row_is_a_rival_line() -> None:
    """R-G81: the receipt's day may be the UTC day after the local charge, so that line could be the row's."""
    row = matching.Row(1, date(2026, 11, 3), "out", AMOUNT, False)
    after = matching.Line(1, date(2026, 11, 5), "COMPRA", "out", AMOUNT)
    before = matching.Line(2, date(2026, 11, 2), "COMPRA", "out", AMOUNT)
    two_before = matching.Line(3, date(2026, 11, 1), "COMPRA", "out", AMOUNT)

    assert matching.bank_day_links([after], [row], {1}) == {1: 1}
    assert matching.bank_day_links([after, before], [row], {1}) == {}
    assert matching.bank_day_links([after, two_before], [row], {1}) == {1: 1}
