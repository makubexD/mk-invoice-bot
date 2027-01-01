"""R-G8: folder and number go by the month of the first payment; ``month_move`` fixes the ones that do not.

Real Postgres and the fake Drive and sheet.
"""

import asyncio
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from integration.catalog_db import clear_catalog
from integration.expenses_db import add_party, category_id, clear_expenses
from integration.expenses_fakes import SETTINGS as SECTION
from integration.expenses_fakes import FakeFolders, FakeSheet
from invoicebot.expenses_move import expense_ids
from invoicebot.kernel.storage import StorageUnavailable
from invoicebot.modules.expenses import api, changes, drive, expenses, month_move
from invoicebot.modules.expenses.records import Expense, ExpensesEnv, NewPayment
from invoicebot.modules.expenses.settings import Account, ExpenseSettings
from invoicebot.ops.reconcile_month_done import month_done

pytestmark = pytest.mark.asyncio(loop_scope="session")

Pool = AsyncConnectionPool[AsyncConnection[Any]]
Conn = AsyncConnection[Any]

#: December 22nd: the day the three live expenses were opened, a month or two after their payments.
DEC = datetime(2026, 12, 22, 15, 0, tzinfo=UTC)
ACCOUNT = Account(code="BA-PEN", name="Banco A soles", currency="PEN", sheet_code="BCP S/")
SETTINGS = ExpenseSettings.model_validate(SECTION)
GASTOS = {"gastos"}
_WRITES = ("ensure_folder", "put_file", "move_file", "rename_folder", "copy_file", "trash_file")


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def _clean(db_pool: Pool) -> None:
    async with db_pool.connection() as conn:
        await clear_expenses(conn)
        await clear_catalog(conn)
        await conn.execute("DELETE FROM k_grants")


@pytest_asyncio.fixture(loop_scope="session")
async def conn(db_pool: Pool) -> AsyncIterator[Conn]:
    """Yield a connection whose writes are all rolled back."""
    async with db_pool.connection() as connection, connection.transaction(force_rollback=True):
        yield connection


@pytest.fixture
def folders() -> FakeFolders:
    fake = FakeFolders()
    fake.mkdir("root/2026/10/Compras - Pagos/07_Otro")
    fake.mkdir("root/2026/12/Compras - Pagos/01_Otro")
    return fake


@pytest.fixture
def env(folders: FakeFolders, tmp_path: Path) -> ExpensesEnv:
    return ExpensesEnv(
        folders, FakeSheet(), SETTINGS, tmp_path, ZoneInfo("America/Lima"), asyncio.Lock(), asyncio.Lock()
    )


def _tx(conn: Conn) -> Any:
    @asynccontextmanager
    async def tx() -> AsyncIterator[Conn]:
        yield conn

    return tx


def _pay(paid_on: date, proof_ext: str | None = "jpg", direction: str = "out") -> NewPayment:
    return NewPayment(Decimal("1200.00"), "PEN", paid_on, ACCOUNT, proof_ext, direction)


async def _open(conn: Conn, env: ExpensesEnv, **kwargs: Any) -> Expense:
    expense, staged = await api.create_expense(
        conn,
        GASTOS,
        env,
        person="ana",
        opened_at=DEC,
        party_id=await add_party(conn, "Grifo Sur"),
        short_name="Grifo Sur",
        category_id=await category_id(conn, "Combustible"),
        now=DEC,
        **kwargs,
    )
    if staged is not None:
        await drive.stage(env.data_dir, staged)
    return expense


async def _pay_later(conn: Conn, env: ExpensesEnv, expense: Expense, payment: NewPayment) -> None:
    _, staged = await api.add_payment(
        conn, GASTOS, env, person="ana", expense_id=expense.id, payment=payment, proof=b"proof", now=DEC
    )
    if staged is not None:
        await drive.stage(env.data_dir, staged)


async def test_a_payment_opens_the_expense_in_its_own_month(conn: Conn, env: ExpensesEnv) -> None:
    """R-G8: opened on 22/12, paid 23/10: the number and the folder are October's, the next free one."""
    expense = await _open(conn, env, payment=_pay(date(2026, 10, 23)), proof=b"proof")

    assert (expense.year, expense.month, expense.nn) == (2026, 10, 8)
    assert expense.number == "G-2026-10-08"
    assert expense.folder_name == "08_Grifo Sur"


async def test_a_payment_on_the_last_day_keeps_its_month_whenever_it_is_registered(
    conn: Conn, env: ExpensesEnv
) -> None:
    """R-G8: paid 31/01, registered 02/02: still January."""
    registered = datetime(2027, 2, 2, 15, 0, tzinfo=UTC)
    expense, _ = await api.create_expense(
        conn,
        GASTOS,
        env,
        person="ana",
        opened_at=registered,
        party_id=await add_party(conn, "Grifo Sur"),
        short_name="Grifo Sur",
        category_id=await category_id(conn, "Combustible"),
        payment=_pay(date(2027, 1, 31), None),
        now=registered,
    )

    assert expense.number == "G-2027-01-01"


async def test_no_payment_yet_takes_the_issue_month_else_the_opening_month(
    conn: Conn, env: ExpensesEnv
) -> None:
    """R-G8: with no payment, the invoice's issue month when known, else today's."""
    issued = await _open(conn, env, issued_on=date(2026, 10, 19))
    unknown = await _open(conn, env)

    assert issued.number == "G-2026-10-08"
    assert unknown.number == "G-2026-12-02"


async def test_a_later_payment_in_another_month_does_not_move_the_expense(
    conn: Conn, env: ExpensesEnv
) -> None:
    """R-G8: the month is decided at opening; a later payment or a refund never renumbers it."""
    expense = await _open(conn, env)
    await _pay_later(conn, env, expense, _pay(date(2026, 10, 23)))
    await _pay_later(conn, env, expense, _pay(date(2026, 12, 26), direction="in"))

    kept = await expenses.get(conn, expense.id)
    assert kept is not None
    assert kept.number == "G-2026-12-02"
    payments = await expenses.payments(conn, expense.id)
    assert month_move.wrong_month(kept, payments)
    assert not month_move.wrong_month(kept, [p for p in payments if p.direction == "in"])


async def _filed_wrong(conn: Conn, env: ExpensesEnv, folders: FakeFolders) -> tuple[Expense, str]:
    """An expense opened 22/12 with no payment, paid 23/10, its folder made in December's month."""
    expense = await _open(conn, env)
    await _pay_later(conn, env, expense, _pay(date(2026, 10, 23)))
    await drive.sync_files(_tx(conn), env, expense.id)
    filed = await expenses.get(conn, expense.id)
    assert filed is not None
    assert filed.folder_id is not None
    return filed, filed.folder_id


async def test_the_preview_writes_nothing(conn: Conn, env: ExpensesEnv, folders: FakeFolders) -> None:
    """The preview names the new number, folder and proofs and changes neither the database nor Drive."""
    expense, _ = await _filed_wrong(conn, env, folders)
    calls = len(folders.calls)

    plan = await month_move.plan(_tx(conn), env, expense.id)

    assert (plan.old_number, plan.number, plan.folder_name) == (
        "G-2026-12-02",
        "G-2026-10-08",
        "08_Grifo Sur",
    )
    assert [(p.was, p.wanted) for p in plan.proofs] == [("Pago_01.jpg", "Pago_01.jpg")]
    assert not plan.renumbered
    assert [c for c in folders.calls[calls:] if c[0] in _WRITES] == []
    same = await expenses.get(conn, expense.id)
    assert same is not None
    assert same.number == "G-2026-12-02"


async def test_the_move_renumbers_moves_the_folder_and_keeps_ids(
    conn: Conn, env: ExpensesEnv, folders: FakeFolders
) -> None:
    """Number, Drive folder (same id, October's month, new name), book label and audit line all move."""
    expense, folder_id = await _filed_wrong(conn, env, folders)
    (row_before,) = await expenses.book_rows(conn, expense.id)
    proof_id = next(
        d.file_id for d in await expenses.documents(conn, expense.id) if d.kind == "payment_proof"
    )

    done = await month_move.apply(_tx(conn), env, expense.id, now=DEC)

    assert (done.old_number, done.number) == ("G-2026-12-02", "G-2026-10-08")
    moved = await expenses.get(conn, expense.id)
    assert moved is not None
    assert (moved.number, moved.folder_name, moved.folder_id) == ("G-2026-10-08", "08_Grifo Sur", folder_id)
    october = await folders.child(folders.mkdir("root/2026/10"), "Compras - Pagos")
    assert october is not None
    assert folders.folder_of(folder_id) == october.id
    assert (await folders.look(folder_id)) is not None
    assert folders.folder_of(proof_id) is not None
    (row,) = await expenses.book_rows(conn, expense.id)
    assert row.id == row_before.id
    assert row.concept.startswith("(08_Grifo Sur)")  # the rows on the sheet are the bot's sync to relabel
    audit = await (
        await conn.execute("SELECT count(*) FROM k_audit WHERE action = %s", (month_move.ACTION,))
    ).fetchone()
    assert audit is not None
    assert audit[0] == 1
    assert not month_move.wrong_month(moved, await expenses.payments(conn, expense.id))


async def test_running_the_move_again_changes_nothing(
    conn: Conn, env: ExpensesEnv, folders: FakeFolders
) -> None:
    """Repeatable: a second run finds all in place, writes no second audit line, takes no new number."""
    expense, _ = await _filed_wrong(conn, env, folders)
    await month_move.apply(_tx(conn), env, expense.id, now=DEC)
    calls = len(folders.calls)

    again = await month_move.apply(_tx(conn), env, expense.id, now=DEC)

    assert again.number == "G-2026-10-08"
    assert again.renumbered
    audit = await (
        await conn.execute("SELECT count(*) FROM k_audit WHERE action = %s", (month_move.ACTION,))
    ).fetchone()
    assert audit is not None
    assert audit[0] == 1
    assert [c for c in folders.calls[calls:] if c[0] in ("put_file", "rename_folder", "trash_file")] == []


async def test_a_failure_midway_is_finished_by_running_again(
    conn: Conn, env: ExpensesEnv, folders: FakeFolders
) -> None:
    """Drive fails after the new number is saved: the second run moves the folder and nothing else changes."""
    expense, folder_id = await _filed_wrong(conn, env, folders)
    folders.fail("move_file")

    with pytest.raises(StorageUnavailable):
        await month_move.apply(_tx(conn), env, expense.id, now=DEC)
    half = await expenses.get(conn, expense.id)
    assert half is not None
    assert half.number == "G-2026-10-08"

    done = await month_move.apply(_tx(conn), env, expense.id, now=DEC)

    assert done.number == "G-2026-10-08"
    october = await folders.child(folders.mkdir("root/2026/10"), "Compras - Pagos")
    assert october is not None
    assert folders.folder_of(folder_id) == october.id


async def test_the_second_proof_in_the_cancelled_folder_ends_as_pago_02_in_the_own_folder(
    conn: Conn, env: ExpensesEnv, folders: FakeFolders
) -> None:
    """The trap: the 05/11 proof sits elsewhere as ``Pago_01.jpg``; it becomes ``Pago_02.jpg`` here."""
    expense, folder_id = await _filed_wrong(conn, env, folders)
    await _pay_later(conn, env, expense, _pay(date(2026, 11, 5)))
    cancelled = folders.mkdir("root/2026/12/Compras - Pagos/05_Grifo Sur -- FACTURA PENDIENTE")
    stray = await folders.put_file(cancelled, "Pago_01.jpg", b"second", "image/jpeg")
    second = next(d for d in await expenses.documents(conn, expense.id) if d.file_name == "Pago_02.jpg")
    await changes.set_document_file(conn, second.id, stray, "Pago_01.jpg")

    await month_move.apply(_tx(conn), env, expense.id, now=DEC)

    proofs = await folders.child(folder_id, "Comprobantes")
    assert proofs is not None
    assert sorted(folders.files_in(proofs.id)) == ["Pago_01.jpg", "Pago_02.jpg"]
    assert folders.folder_of(stray) == proofs.id
    assert folders.files_in(cancelled) == {}
    document = next(d for d in await expenses.documents(conn, expense.id) if d.id == second.id)
    assert (document.file_id, document.file_name) == (stray, "Pago_02.jpg")


async def test_an_expense_without_payment_or_cancelled_is_refused(conn: Conn, env: ExpensesEnv) -> None:
    """Nothing is moved while the month is not decided, and a cancelled expense stays where it was."""
    unpaid = await _open(conn, env)
    with pytest.raises(month_move.MoveRefused, match="no payment"):
        await month_move.plan(_tx(conn), env, unpaid.id)

    await conn.execute(
        "UPDATE expenses_expenses SET state = 'cancelled', cancelled_at = now() WHERE id = %s", (unpaid.id,)
    )
    with pytest.raises(month_move.MoveRefused, match="cancelled"):
        await month_move.apply(_tx(conn), env, unpaid.id, now=DEC)


async def test_an_expense_already_in_its_month_is_left_alone(conn: Conn, env: ExpensesEnv) -> None:
    """A plan for an expense whose number is right says so, and the act does nothing."""
    expense = await _open(conn, env, payment=_pay(date(2026, 12, 20), None))

    done = await month_move.apply(_tx(conn), env, expense.id, now=DEC)

    assert done.renumbered
    assert done.number == expense.number


async def test_the_month_check_reports_a_folder_in_the_wrong_month(
    conn: Conn, env: ExpensesEnv, folders: FakeFolders
) -> None:
    """``reconcile-month-done``: October and December both show the one expense until it is moved."""
    expense, _ = await _filed_wrong(conn, env, folders)

    async def count(month: str) -> int:
        done = await month_done(
            conn,
            month,
            open_answers=[],
            account_firsts={},
            pending_mark=re.compile("nomatch"),
            photo_label="x",
        )
        return done.wrong_month.count

    assert (await count("2026-10"), await count("2026-12"), await count("2026-11")) == (1, 1, 0)

    await month_move.apply(_tx(conn), env, expense.id, now=DEC)

    assert (await count("2026-10"), await count("2026-12")) == (0, 0)


async def test_the_old_number_finds_the_expense_a_stopped_run_renumbered(
    conn: Conn, env: ExpensesEnv, folders: FakeFolders
) -> None:
    """Rerunning with the number typed the first time still reaches the expense after a failure midway."""
    expense, _ = await _filed_wrong(conn, env, folders)
    folders.fail("move_file")
    with pytest.raises(StorageUnavailable):
        await month_move.apply(_tx(conn), env, expense.id, now=DEC)

    found = await expense_ids(conn, ["G-2026-12-02", "G-2026-10-08", "G-2026-12-77"])

    assert found == {"G-2026-12-02": expense.id, "G-2026-10-08": expense.id, "G-2026-12-77": None}


async def test_the_history_follows_the_new_number(conn: Conn, env: ExpensesEnv, folders: FakeFolders) -> None:
    """The audit rows of the expense are found under its new number, so earlier answers still count."""
    expense, _ = await _filed_wrong(conn, env, folders)
    await month_move.apply(_tx(conn), env, expense.id, now=DEC)

    old = await (
        await conn.execute("SELECT count(*) FROM k_audit WHERE subject = 'expense:G-2026-12-02'")
    ).fetchone()
    new = await (
        await conn.execute("SELECT count(*) FROM k_audit WHERE subject = 'expense:G-2026-10-08'")
    ).fetchone()

    assert old is not None
    assert new is not None
    assert old[0] == 0
    assert new[0] >= 3
