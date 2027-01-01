"""R-G8: a month's folders count from 01 with no gap; ``month_renumber`` closes the gaps and retires the rest.

Real Postgres and the fake Drive and sheet.
"""

import asyncio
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
from invoicebot.kernel.storage import StorageUnavailable
from invoicebot.modules.expenses import api, changes, drive, expenses, month_renumber, names
from invoicebot.modules.expenses.records import Expense, ExpensesEnv, NewPayment
from invoicebot.modules.expenses.settings import Account, ExpenseSettings
from invoicebot.ops import reconcile_month_done
from invoicebot.ops.reconcile_month_done import month_done

pytestmark = pytest.mark.asyncio(loop_scope="session")

Pool = AsyncConnectionPool[AsyncConnection[Any]]
Conn = AsyncConnection[Any]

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


async def _open(conn: Conn, env: ExpensesEnv, name: str) -> Expense:
    expense, _ = await api.create_expense(
        conn,
        GASTOS,
        env,
        person="ana",
        opened_at=DEC,
        party_id=await add_party(conn, name),
        short_name=name,
        category_id=await category_id(conn, "Combustible"),
        now=DEC,
    )
    folder_id, _ = await drive.ensure_expense_folder(
        env.folders, env.settings.facturas_folder_id, expense, pending=False
    )
    await conn.execute("UPDATE expenses_expenses SET folder_id = %s WHERE id = %s", (folder_id, expense.id))
    got = await expenses.get(conn, expense.id)
    assert got is not None
    return got


async def _paid(conn: Conn, env: ExpensesEnv, expense: Expense) -> None:
    """Record a payment with its proof and upload the proof to the expense's folder."""
    _, staged = await api.add_payment(
        conn,
        GASTOS,
        env,
        person="ana",
        expense_id=expense.id,
        payment=NewPayment(Decimal("10.00"), "PEN", date(2026, 12, 3), ACCOUNT, "jpg", "out"),
        proof=b"proof",
        now=DEC,
    )
    if staged is not None:
        await drive.stage(env.data_dir, staged)
    await drive.sync_files(_tx(conn), env, expense.id)


async def _month(conn: Conn, env: ExpensesEnv) -> dict[str, Expense]:
    """Five December expenses: the hand folder holds 01, so they take 02 to 06; Beta is cancelled."""
    made = {n: await _open(conn, env, n) for n in ("Alfa", "Beta", "Gama", "Delta", "Epsilon")}
    await changes.cancel(conn, made["Beta"].id, actor="ana", now=DEC)
    return made


async def test_a_preview_names_each_number_and_writes_nothing(
    conn: Conn, env: ExpensesEnv, folders: FakeFolders
) -> None:
    """Hand folder 01 keeps its number; the trial one and the cancelled one take numbers above 900."""
    made = await _month(conn, env)
    assert [e.nn for e in made.values()] == [2, 3, 4, 5, 6]
    calls = len(folders.calls)

    plan = await month_renumber.plan(_tx(conn), env, 2026, 12, retire=(made["Alfa"].number,))

    by_old = {s.old_number: s for s in plan.steps}
    assert (by_old["G-2026-12-02"].number, by_old["G-2026-12-02"].retired) == ("G-2026-12-900", True)
    assert (by_old["G-2026-12-03"].number, by_old["G-2026-12-03"].retired) == ("G-2026-12-901", True)
    assert [by_old[f"G-2026-12-0{n}"].number for n in (4, 5, 6)] == [
        "G-2026-12-02",
        "G-2026-12-03",
        "G-2026-12-04",
    ]
    assert plan.hand_nns == (1,)
    assert plan.last_nn == 4
    assert [c for c in folders.calls[calls:] if c[0] in _WRITES] == []
    same = await expenses.get(conn, made["Gama"].id)
    assert same is not None
    assert same.number == "G-2026-12-04"


async def test_apply_numbers_the_month_and_the_next_expense_follows(
    conn: Conn, env: ExpensesEnv, folders: FakeFolders
) -> None:
    """Numbers, folder names and the counter change together; the next December expense is 05."""
    made = await _month(conn, env)

    await month_renumber.apply(_tx(conn), env, (2026, 12), (made["Alfa"].number,), now=DEC)

    after = {n: await expenses.get(conn, e.id) for n, e in made.items()}
    assert {n: (e.number, e.folder_name) for n, e in after.items() if e} == {
        "Alfa": ("G-2026-12-900", "900_Alfa"),
        "Beta": ("G-2026-12-901", "901_Beta"),
        "Gama": ("G-2026-12-02", "02_Gama"),
        "Delta": ("G-2026-12-03", "03_Delta"),
        "Epsilon": ("G-2026-12-04", "04_Epsilon"),
    }
    gama = after["Gama"]
    assert gama is not None
    assert gama.folder_id is not None
    assert folders.folder_of(gama.folder_id) is not None
    names_in_drive = {c.name for c in await folders.children(folders.folder_of(gama.folder_id) or "")}
    assert "01_Otro" in names_in_drive
    assert "02_Gama" in names_in_drive
    assert "03_Delta" in names_in_drive
    nxt = await _open(conn, env, "Zeta")
    assert nxt.number == "G-2026-12-05"


async def test_an_empty_cancelled_folder_goes_to_the_trash_only_when_empty(
    conn: Conn, env: ExpensesEnv, folders: FakeFolders
) -> None:
    """Beta is cancelled and empty: trashed. A cancelled folder that holds a file is renamed and kept."""
    made = await _month(conn, env)
    full = await _open(conn, env, "Eta")
    await changes.cancel(conn, full.id, actor="ana", now=DEC)
    assert full.folder_id is not None
    await folders.put_file(full.folder_id, "Factura_F001-1.pdf", b"x", "application/pdf")

    await month_renumber.apply(_tx(conn), env, (2026, 12), now=DEC)

    month_id = folders.mkdir("root/2026/12/Compras - Pagos")
    shown = {c.name for c in await folders.children(month_id)}
    assert not any(n.endswith("_Beta") for n in shown)
    assert any(n.endswith("_Eta") for n in shown)
    kept = await expenses.get(conn, full.id)
    assert kept is not None
    assert kept.nn >= names.RETIRED_FROM
    assert made["Beta"].folder_id is not None
    assert [c for c in folders.calls if c[0] == "trash_file"] == [("trash_file", (made["Beta"].folder_id,))]


async def test_a_run_that_stopped_is_finished_by_running_again(
    conn: Conn, env: ExpensesEnv, folders: FakeFolders
) -> None:
    """Drive fails after the database part: the same command finishes what is left and changes no number."""
    await _month(conn, env)
    folders.fail("rename_folder")

    with pytest.raises(StorageUnavailable):
        await month_renumber.apply(_tx(conn), env, (2026, 12), now=DEC)
    again = await month_renumber.plan(_tx(conn), env, 2026, 12)
    assert any(s.renames_drive for s in again.steps)
    await month_renumber.apply(_tx(conn), env, (2026, 12), now=DEC)

    done = await month_renumber.plan(_tx(conn), env, 2026, 12)
    assert not done.changed
    assert [s.number for s in done.steps if not s.retired] == [
        "G-2026-12-02",
        "G-2026-12-03",
        "G-2026-12-04",
        "G-2026-12-05",
    ]


async def test_retiring_a_number_that_is_not_open_is_refused(conn: Conn, env: ExpensesEnv) -> None:
    made = await _month(conn, env)

    with pytest.raises(month_renumber.RenumberRefused):
        await month_renumber.plan(_tx(conn), env, 2026, 12, retire=(made["Beta"].number,))
    with pytest.raises(month_renumber.RenumberRefused):
        await month_renumber.plan(_tx(conn), env, 2026, 12, retire=("G-2026-12-77",))


async def test_a_hand_suffix_on_a_complete_expense_goes_back_to_its_name(
    conn: Conn, env: ExpensesEnv, folders: FakeFolders
) -> None:
    """Invoice and proof are there but the folder says PENDIENTE COMPROBANTE: renamed to the database name."""
    expense = await _open(conn, env, "Gama")
    await _paid(conn, env, expense)
    await conn.execute(
        "UPDATE expenses_expenses SET invoice_state = 'filed', invoice_doc = 'F001-1', "
        "invoice_file_id = 'f1' WHERE id = %s",
        (expense.id,),
    )
    filed = await expenses.get(conn, expense.id)
    assert filed is not None
    assert filed.folder_id is not None
    await folders.rename_folder(filed.folder_id, f"{filed.folder_name} -- PENDIENTE COMPROBANTE")

    plan = await month_renumber.plan(_tx(conn), env, 2026, 12)

    step = plan.steps[0]
    assert step.old_nn == step.nn
    assert step.drive_name == f"{filed.folder_name} -- PENDIENTE COMPROBANTE"
    assert step.wanted_name == filed.folder_name
    await month_renumber.apply(_tx(conn), env, (2026, 12), now=DEC)
    assert (await month_renumber.plan(_tx(conn), env, 2026, 12)).changed is False


async def test_a_truly_pending_folder_is_left_alone(
    conn: Conn, env: ExpensesEnv, folders: FakeFolders
) -> None:
    """The vendor never sent the invoice: its PENDIENTE name is true and stays."""
    expense = await _open(conn, env, "Gama")
    assert expense.folder_id is not None
    await folders.rename_folder(expense.folder_id, f"{expense.folder_name} -- FACTURA PENDIENTE")

    plan = await month_renumber.plan(_tx(conn), env, 2026, 12)

    assert not plan.steps[0].renames_drive


async def _check(conn: Conn, month: str) -> tuple[int, int]:
    done = await month_done(
        conn,
        month,
        open_answers=[],
        account_firsts={},
        pending_mark=names.PENDING_MARK,
        photo_label="x",
    )
    return done.number_gaps.count, done.outdated_names.count


async def test_the_month_check_reports_gaps_until_the_month_is_renumbered(
    conn: Conn, env: ExpensesEnv
) -> None:
    """A cancelled expense holding 03 is a gap; after the renumber the month starts at its first number."""
    await conn.execute("DELETE FROM expenses_expenses")
    await _month(conn, env)
    # the hand folder holds 01 in Drive only; the database counts 02..06 live and one cancelled
    gaps, _ = await _check(conn, "2026-12")
    assert gaps >= 1

    await month_renumber.apply(_tx(conn), env, (2026, 12), now=DEC)

    after, _ = await _check(conn, "2026-12")
    # the renumber recorded the hand-made folder 01: it is no gap
    assert after == 0


async def test_the_month_check_reports_a_label_that_says_pending_though_the_papers_are_there(
    conn: Conn, env: ExpensesEnv
) -> None:
    expense = await _open(conn, env, "Gama")
    await _paid(conn, env, expense)
    await conn.execute(
        "UPDATE expenses_book_rows SET concept = concept || ' -- FACTURA PENDIENTE' WHERE expense_id = %s",
        (expense.id,),
    )
    assert (await _check(conn, "2026-12"))[1] == 0  # the invoice is still missing: the label is true

    await conn.execute(
        "UPDATE expenses_expenses SET invoice_state = 'filed', invoice_doc = 'F001-1', "
        "invoice_file_id = 'f1' WHERE id = %s",
        (expense.id,),
    )

    assert (await _check(conn, "2026-12"))[1] >= 1


async def test_the_same_retire_command_run_again_retires_nobody_else(
    conn: Conn, env: ExpensesEnv, folders: FakeFolders
) -> None:
    """After Drive failed, the same --retire run again must not retire the expense that took the number."""
    made = await _month(conn, env)
    trial = made["Alfa"].number
    folders.fail("rename_folder")
    with pytest.raises(StorageUnavailable):
        await month_renumber.apply(_tx(conn), env, (2026, 12), (trial,), now=DEC)

    await month_renumber.apply(_tx(conn), env, (2026, 12), (trial,), now=DEC)

    live = [e for e in [await expenses.get(conn, x.id) for x in made.values()] if e and e.nn < 900]
    assert sorted(e.nn for e in live) == [2, 3, 4]


async def test_retiring_a_number_an_earlier_run_retired_is_refused_when_another_expense_holds_it(
    conn: Conn, env: ExpensesEnv
) -> None:
    """A new request is not the same command run again: refuse it, retire nobody."""
    made = await _month(conn, env)
    trial = made["Alfa"].number
    await month_renumber.apply(_tx(conn), env, (2026, 12), (trial,), now=DEC)
    later = DEC.replace(hour=18)
    # Another expense takes the number later (as a hand fix or a later renumber would leave it).
    await conn.execute(
        "UPDATE expenses_expenses SET nn = 950, number = 'G-2026-12-950' WHERE id = %s", (made["Gama"].id,)
    )
    await conn.execute(
        "UPDATE expenses_expenses SET nn = 2, number = %s WHERE id = %s", (trial, made["Delta"].id)
    )
    holder = await expenses.get(conn, made["Delta"].id)
    assert holder is not None
    assert holder.number == trial

    with pytest.raises(month_renumber.RenumberRefused, match="holds it now"):
        await month_renumber.plan(_tx(conn), env, 2026, 12, retire=(trial,))
    with pytest.raises(month_renumber.RenumberRefused):
        await month_renumber.apply(_tx(conn), env, (2026, 12), (trial,), now=later.replace(hour=19))
    same = await expenses.get(conn, made["Delta"].id)
    assert same is not None
    assert same.nn == holder.nn


async def test_a_number_left_by_a_cancelled_expense_can_be_retired_by_name_later(
    conn: Conn, env: ExpensesEnv
) -> None:
    """Review: a cancelled expense leaving a number is not a retire request; the new holder can be named."""
    made = await _month(conn, env)
    await month_renumber.apply(_tx(conn), env, (2026, 12), now=DEC)
    holder = await expenses.get(conn, made["Gama"].id)
    assert holder is not None
    assert holder.number == made["Beta"].number

    await month_renumber.apply(_tx(conn), env, (2026, 12), (holder.number,), now=DEC.replace(hour=18))

    after = await expenses.get(conn, made["Gama"].id)
    assert after is not None
    assert after.nn >= names.RETIRED_FROM


async def test_the_same_retire_of_the_top_number_run_again_is_skipped(
    conn: Conn, env: ExpensesEnv, folders: FakeFolders
) -> None:
    """Nobody holds the retired top number after the first run: the re-run after a Drive failure skips it."""
    made = await _month(conn, env)
    top = made["Epsilon"].number
    folders.fail("rename_folder")
    with pytest.raises(StorageUnavailable):
        await month_renumber.apply(_tx(conn), env, (2026, 12), (top,), now=DEC)

    await month_renumber.apply(_tx(conn), env, (2026, 12), (top,), now=DEC)

    eps = await expenses.get(conn, made["Epsilon"].id)
    assert eps is not None
    assert eps.nn >= names.RETIRED_FROM


async def test_a_plan_is_refused_when_an_expense_changed_under_the_month_lock(
    conn: Conn, env: ExpensesEnv
) -> None:
    """The ids are the same, but a cancel (or a number) changed after the plan was read: write nothing."""
    made = await _month(conn, env)
    old = await month_renumber.plan(_tx(conn), env, 2026, 12)
    await changes.cancel(conn, made["Delta"].id, actor="ana", now=DEC)

    with pytest.raises(month_renumber.RenumberRefused, match="changed"):
        await month_renumber._renumber_db(_tx(conn), old, "t", DEC)
    same = await expenses.get(conn, made["Delta"].id)
    assert same is not None
    assert same.nn == made["Delta"].nn


async def test_a_folder_of_an_expense_of_another_month_is_not_a_hand_folder(
    conn: Conn, env: ExpensesEnv
) -> None:
    """A month folder that a database expense of another month owns keeps out of the hand numbers."""
    made = await _month(conn, env)
    assert made
    other = await _open(conn, env, "Ajena")
    await conn.execute(
        "UPDATE expenses_expenses SET month = 11, number = %s WHERE id = %s", ("G-2026-11-90", other.id)
    )

    plan = await month_renumber.plan(_tx(conn), env, 2026, 12)

    assert plan.hand_nns == (1,)


async def test_a_really_pending_folder_keeps_its_name_when_its_number_changes(
    conn: Conn, env: ExpensesEnv, folders: FakeFolders
) -> None:
    """Review: 03_Beta -- FACTURA PENDIENTE becomes 02_Beta -- FACTURA PENDIENTE, not 02_Beta."""
    made = await _month(conn, env)
    gama = made["Gama"]
    assert gama.folder_id is not None
    await folders.rename_folder(gama.folder_id, f"{gama.folder_name} -- FACTURA PENDIENTE")
    await changes.cancel(conn, made["Alfa"].id, actor="ana", now=DEC)

    plan = await month_renumber.plan(_tx(conn), env, 2026, 12)

    step = next(s for s in plan.steps if s.expense_id == gama.id)
    assert step.old_nn != step.nn
    assert step.wanted_name == f"{names.nn_text(step.nn)}_Gama -- FACTURA PENDIENTE"


async def test_a_hand_folder_with_the_number_of_an_expense_is_refused(conn: Conn, env: ExpensesEnv) -> None:
    """The database cannot move rows onto a number a hand-made folder shares: say so, write nothing."""
    made = await _month(conn, env)
    env.folders.mkdir(f"root/2026/12/Compras - Pagos/{names.nn_text(made['Gama'].nn)}_Mano")  # type: ignore[attr-defined]

    with pytest.raises(month_renumber.RenumberRefused):
        await month_renumber.apply(_tx(conn), env, (2026, 12), now=DEC)
    same = await expenses.get(conn, made["Gama"].id)
    assert same is not None
    assert same.nn == made["Gama"].nn


async def test_an_adopted_expense_cannot_be_retired(conn: Conn, env: ExpensesEnv) -> None:
    made = await _month(conn, env)
    await conn.execute("UPDATE expenses_expenses SET adopted = true WHERE id = %s", (made["Delta"].id,))

    with pytest.raises(month_renumber.RenumberRefused):
        await month_renumber.plan(_tx(conn), env, 2026, 12, retire=(made["Delta"].number,))


async def test_sin_factura_is_not_outdated_for_an_expense_that_needs_no_invoice(
    conn: Conn, env: ExpensesEnv
) -> None:
    """An expense without an invoice has the true label SIN FACTURA; only a filed invoice outdates it."""
    expense = await _open(conn, env, "Peaje")
    await _paid(conn, env, expense)
    await conn.execute(
        "UPDATE expenses_expenses SET invoice_state = 'not_applicable' WHERE id = %s", (expense.id,)
    )
    await conn.execute(
        "UPDATE expenses_book_rows SET concept = '(02_Peaje) -- SIN FACTURA' WHERE expense_id = %s",
        (expense.id,),
    )
    assert (await _check(conn, "2026-12"))[1] == 0

    await conn.execute(
        "UPDATE expenses_expenses SET invoice_state = 'filed', invoice_doc = 'F001-1', "
        "invoice_file_id = 'f1' WHERE id = %s",
        (expense.id,),
    )

    assert (await _check(conn, "2026-12"))[1] == 1


async def test_the_month_check_uses_the_first_retired_number() -> None:
    """The SQL of the month check writes 900; it must be the number the renumber retires from."""
    assert f"nn < {names.RETIRED_FROM}" in reconcile_month_done._LIVE_NNS_SQL


async def test_a_retired_trial_expense_is_no_wrong_month(conn: Conn, env: ExpensesEnv) -> None:
    """The trial expense paid in another month fails wrong_month until a renumber retires it."""
    trial = await _open(conn, env, "Prueba")
    await conn.execute("INSERT INTO expenses_months (year, month) VALUES (2026, 11) ON CONFLICT DO NOTHING")
    await _paid(conn, env, trial)
    await conn.execute(
        "UPDATE expenses_payments SET paid_on = '2026-11-16' WHERE expense_id = %s", (trial.id,)
    )

    async def wrong() -> int:
        done = await month_done(
            conn,
            "2026-11",
            open_answers=[],
            account_firsts={},
            pending_mark=names.PENDING_MARK,
            photo_label="x",
        )
        return done.wrong_month.count

    assert await wrong() == 1
    await month_renumber.apply(_tx(conn), env, (2026, 12), (trial.number,), now=DEC)
    assert await wrong() == 0
