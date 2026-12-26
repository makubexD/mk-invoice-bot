"""The periodic expenses sync, against real Postgres and a fake Drive and sheet (R-G9, R-G15 to R-G17)."""

from __future__ import annotations

import asyncio
import re
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
import pytest_asyncio

from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    OWNER,
    CatalogChat,
    clean_catalog_chat,
)
from integration.expenses_db import add_party, category_id, clear_expenses
from integration.expenses_fakes import FakeFolders, FakeSheet
from integration.test_expenses_after import (
    ACCOUNT,
    CLEARED,
    FIRST_ROW,
    NOW,
    PENDING,
    TWINS,
    Pool,
    _file_invoice,
    _paid_expense,
    _World,
)
from invoicebot.channels.base import OutboundMessage
from invoicebot.kernel.storage import StorageRefused
from invoicebot.modules.expenses import after, api, drive, sync
from invoicebot.modules.expenses.records import Expense, ExpensesEnv, NewPayment
from invoicebot.store.ops_state import claim

pytestmark = pytest.mark.asyncio(loop_scope="session")


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def _no_expenses(db_pool: Pool) -> AsyncIterator[None]:
    async with db_pool.connection() as conn:
        await clear_expenses(conn)
        # K-033 goes out once a day per module (E-D505) and is not what these tests are about: its window
        # is taken here, so a run that fails says the same whichever test ran before it.
        await claim(conn, "K-033:expenses", timedelta(days=1))
    yield
    async with db_pool.connection() as conn:
        await clear_expenses(conn)


@pytest.fixture
def world(db_pool: Pool, tmp_path: Path) -> _World:
    return _World(db_pool, tmp_path, FakeFolders("root"), FakeSheet())


@dataclass
class _Synced:
    world: _World
    chat: CatalogChat
    env: ExpensesEnv

    async def run(self) -> list[OutboundMessage]:
        """Run the sync once and return what it queued."""
        return await self.world.run(self.chat, lambda task: sync.run(self.env, task))


async def _synced(world: _World) -> _Synced:
    chat = world.chat()
    return _Synced(world, chat, await world.env(chat))


def _rules(sent: list[OutboundMessage]) -> list[str | None]:
    return [message.rule_id for message in sent]


async def _second_expense(world: _World, env: ExpensesEnv) -> Expense:
    async with world.pool.connection() as conn:
        expense, staged = await api.create_expense(
            conn,
            {"admin"},
            env,
            person=OWNER,
            opened_at=NOW,
            party_id=await add_party(conn, "Ferreteria"),
            short_name="Ferreteria",
            category_id=await category_id(conn, "Combustible"),
            payment=NewPayment(Decimal("50.00"), "PEN", date(2026, 11, 14), ACCOUNT, "jpg"),
            proof=b"other",
            now=NOW,
        )
    assert staged is not None
    await drive.stage(env.data_dir, staged)
    return expense


def _proofs(world: _World, expense: Expense) -> dict[str, bytes]:
    path = f"root/2026/11/Compras - Pagos/{expense.folder_name} -- FACTURA PENDIENTE/Comprobantes"
    return world.folders.files_in(world.folders.mkdir(path))


async def test_a_run_finishes_what_the_message_could_not_and_a_second_writes_nothing(
    world: _World,
) -> None:
    """R-G9, R-G15: Drive down during the message, up at the run."""
    synced = await _synced(world)
    expense = await _paid_expense(world, synced.env)
    world.folders.fail("ensure_folder")
    job = after.after_message(synced.env, expense.id, person=OWNER, rewrite=False)
    await world.run(synced.chat, job)
    assert world.sheet.writes == []

    await synced.run()

    assert _proofs(world, expense) == {"Pago_01.jpg": b"proof"}
    assert await world.book_states() == [("present", PENDING)]
    calls = len(world.folders.calls)

    assert await synced.run() == []

    assert len(world.sheet.writes) == 1
    assert len(world.folders.calls) == calls


async def test_a_row_gone_in_a_rewrite_that_then_fails_is_reported_once(world: _World) -> None:
    """R-G16: the report comes from the database, so a failed run does not lose it."""
    synced = await _synced(world)
    expense = await _paid_expense(world, synced.env)
    await synced.run()
    del world.sheet.grid[("book-sheet-id", "2026")][FIRST_ROW]
    await _file_invoice(world, expense.id)
    async with world.pool.connection() as conn:
        # What a rewrite leaves when it marks the row and then loses the sheet.
        await conn.execute("UPDATE expenses_book_rows SET state = 'gone' WHERE origin = 'bot'")
    world.sheet.fail("read", times=5)

    first = await synced.run()
    second = await synced.run()

    assert _rules(first + second) == ["GA-021"]


async def test_two_identical_rows_are_asked_about_once(world: _World) -> None:
    """R-G16, D3: the creator is asked which row, and not again."""
    synced = await _synced(world)
    expense = await _paid_expense(world, synced.env)
    await synced.run()
    grid = world.sheet.grid[("book-sheet-id", "2026")]
    values = grid.pop(FIRST_ROW)
    for number in TWINS:
        grid[number] = list(values)
    await _file_invoice(world, expense.id)

    first = await synced.run()
    second = await synced.run()

    assert _rules(first) == ["GA-022"]
    assert second == []
    assert all(grid[number][2] == PENDING for number in TWINS)


async def test_a_run_rewrites_a_row_whose_concept_changed(world: _World) -> None:
    """R-G16: a rewrite the message missed happens at the run."""
    synced = await _synced(world)
    expense = await _paid_expense(world, synced.env)
    await synced.run()
    await _file_invoice(world, expense.id)

    await synced.run()

    assert world.sheet.grid[("book-sheet-id", "2026")][FIRST_ROW][2] == CLEARED


async def test_the_job_after_a_message_and_the_run_together_write_one_row(world: _World) -> None:
    """R-G15: both take the module's lock."""
    synced = await _synced(world)
    expense = await _paid_expense(world, synced.env)
    job = after.after_message(synced.env, expense.id, person=OWNER, rewrite=False)

    async def both(task: object) -> None:
        await asyncio.gather(job(task), sync.run(synced.env, task))  # type: ignore[arg-type]  # a TaskContext

    await world.run(synced.chat, both)

    assert len(world.sheet.writes) == 1


async def test_one_refused_folder_does_not_stop_the_rest(
    world: _World, caplog: pytest.LogCaptureFixture
) -> None:
    """R-G9: the other expense, the append and the owner's rows still run; the run says it is degraded."""

    class _Refusing(FakeFolders):
        async def ensure_folder(self, parent_id: str, name: str) -> str:
            if name.endswith("Grifo Sur -- FACTURA PENDIENTE"):
                raise StorageRefused("403")
            return await super().ensure_folder(parent_id, name)

    world.folders = _Refusing("root")
    synced = await _synced(world)
    await _paid_expense(world, synced.env)
    other = await _second_expense(world, synced.env)
    world.sheet.seed(
        "book-sheet-id", "2026", FIRST_ROW, ["BCP S/", "13/11/2026", "Sueldo", None, Decimal("10.00")]
    )

    await synced.run()

    # The run ends with TaskDegraded (a periodic task counts it, BR-O08); as a job here it is logged.
    assert [getattr(record, "error_type", None) for record in caplog.records].count("TaskDegraded") == 1
    assert re.search(r"refused \(StorageRefused at \w+\.py:\d+[^)]*\)", caplog.text)
    assert _proofs(world, other) == {"Pago_01.jpg": b"other"}
    assert [state for state, _ in await world.book_states()] == ["present", "present"]
    async with world.pool.connection() as conn:
        cur = await conn.execute("SELECT count(*) FROM expenses_book_rows WHERE origin = 'owner'")
        assert await cur.fetchone() == (1,)


async def test_a_run_with_drive_down_ends_degraded(world: _World, caplog: pytest.LogCaptureFixture) -> None:
    """BR-O08: what Drive could not take is left for the next run, and the run says so."""
    synced = await _synced(world)
    await _paid_expense(world, synced.env)
    world.folders.fail("ensure_folder")

    await synced.run()

    assert [getattr(record, "error_type", None) for record in caplog.records].count("TaskDegraded") == 1
    assert re.search(r"unavailable \(StorageUnavailable at \w+\.py:\d+[^)]*\)", caplog.text)


async def test_a_row_changed_before_the_read_back_is_held_and_told_once(world: _World) -> None:
    """R-G15: the next sync holds the changed row and sends GA-056 once with its values."""
    synced = await _synced(world)
    await _paid_expense(world, synced.env)
    world.sheet.after_write = lambda: world.sheet.seed(
        "book-sheet-id", "2026", FIRST_ROW, ["owner", "01/12/2026", "typed over"]
    )
    first = await synced.run()
    world.sheet.after_write = None
    second = await synced.run()
    third = await synced.run()

    assert first == []
    assert [(m.rule_id, m.profile_id) for m in second] == [("GA-056", OWNER)]
    assert f"La fila {FIRST_ROW} de la pestaña 2026" in second[0].text
    assert f"A BCP S/ · B 14/11/2026 · C {PENDING} · E S/ 1,200.00" in second[0].text
    assert third == []
    assert len(world.sheet.writes) == 1


async def test_a_row_changed_before_the_read_back_and_restored_sends_no_ga_056(world: _World) -> None:
    """R-G15: once the bot's values are back, the next sync confirms the row and sends no GA-056."""
    synced = await _synced(world)
    await _paid_expense(world, synced.env)
    world.sheet.after_write = lambda: world.sheet.seed(
        "book-sheet-id", "2026", FIRST_ROW, ["owner", "01/12/2026", "typed over"]
    )
    await synced.run()
    world.sheet.after_write = None
    world.sheet.seed(
        "book-sheet-id",
        "2026",
        FIRST_ROW,
        ["BCP S/", "14/11/2026", PENDING, None, Decimal("1200.00"), None, None],
    )

    second = await synced.run()

    assert "GA-056" not in _rules(second)
    assert await world.book_states() == [("present", PENDING)]
    assert len(world.sheet.writes) == 1


async def test_a_write_whose_read_back_fails_sends_no_ga_056(world: _World) -> None:
    """R-G15: a write that landed with its read-back down is confirmed next run, never reported held."""
    synced = await _synced(world)
    await _paid_expense(world, synced.env)
    world.sheet.after_write = lambda: world.sheet.fail("read")

    first = await synced.run()
    world.sheet.after_write = None
    second = await synced.run()

    assert "GA-056" not in _rules(first + second)
    assert await world.book_states() == [("present", PENDING)]
    assert len(world.sheet.writes) == 1
