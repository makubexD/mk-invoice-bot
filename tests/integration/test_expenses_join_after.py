"""R-G74, R-G16: after a join commits, the regular sync finishes the sheet; Drive files stay (R-G10)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import timedelta
from pathlib import Path

import pytest
import pytest_asyncio

from integration.catalog_chat import OWNER, clean_catalog_chat  # noqa: F401  autouse once imported
from integration.expenses_db import clear_expenses
from integration.expenses_fakes import FakeFolders, FakeSheet
from integration.test_expenses_after import FIRST_ROW, NOW, Pool, _file_invoice, _paid_expense, _World
from integration.test_expenses_sync import _second_expense, _Synced, _synced
from invoicebot.modules.expenses import api, expenses
from invoicebot.modules.expenses.names import PENDING_MARK, PHOTO_LABEL
from invoicebot.ops.reconcile_month_done import month_done
from invoicebot.store.ops_state import claim

pytestmark = pytest.mark.asyncio(loop_scope="session")


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def _no_expenses(db_pool: Pool) -> AsyncIterator[None]:
    async with db_pool.connection() as conn:
        await clear_expenses(conn)
        await claim(conn, "K-033:expenses", timedelta(days=1))
    yield
    async with db_pool.connection() as conn:
        await clear_expenses(conn)


@pytest.fixture
def world(db_pool: Pool, tmp_path: Path) -> _World:
    return _World(db_pool, tmp_path, FakeFolders("root"), FakeSheet())


async def _two(world: _World) -> tuple[_Synced, int, int]:
    """Two paid expenses of one vendor, both rows on the sheet; return the sync and the two ids."""
    synced = await _synced(world)
    first = await _paid_expense(world, synced.env)
    await synced.run()
    second = await _second_expense(world, synced.env)
    async with world.pool.connection() as conn:
        await conn.execute(
            "UPDATE expenses_expenses SET party_id = %s WHERE id = %s", (first.party_id, second.id)
        )
    await synced.run()
    return synced, first.id, second.id


async def _join(world: _World, first_id: int, second_id: int) -> None:
    async with world.pool.connection() as conn:
        await api.join_expenses(
            conn, {"admin"}, person=OWNER, expense_id=first_id, other_id=second_id, now=NOW
        )


async def _folder_of(world: _World, expense_id: int) -> str:
    async with world.pool.connection() as conn:
        expense = await expenses.get(conn, expense_id)
    assert expense is not None
    return expense.folder_name


def _concepts(world: _World) -> list[str]:
    grid = world.sheet.grid[("book-sheet-id", "2026")]
    return [str(grid[row][2]) for row in sorted(grid) if row >= FIRST_ROW]


async def test_one_sync_pass_rewrites_the_moved_row_and_a_second_changes_nothing(world: _World) -> None:
    """R-G74, R-G16: the moved row names the kept folder and keeps its place."""
    synced, first_id, second_id = await _two(world)
    await _join(world, first_id, second_id)
    kept = await _folder_of(world, first_id)
    assert not all(kept in concept for concept in _concepts(world))

    await synced.run()

    assert len(_concepts(world)) == 2
    assert all(kept in concept for concept in _concepts(world))
    writes = len(world.sheet.writes)
    await synced.run()
    assert len(world.sheet.writes) == writes


async def test_a_proof_already_saved_keeps_its_drive_id_and_name(world: _World) -> None:
    """R-G10: the document moved, the Drive file did not."""
    _, first_id, second_id = await _two(world)
    async with world.pool.connection() as conn:
        before = {d.id: (d.file_id, d.file_name) for d in await expenses.documents(conn, second_id)}

    await _join(world, first_id, second_id)

    async with world.pool.connection() as conn:
        moved = {d.id: (d.file_id, d.file_name) for d in await expenses.documents(conn, first_id)}
    proofs = {k: v for k, v in before.items() if v[0] is not None}
    assert proofs
    assert all(moved[k] == v for k, v in proofs.items())


async def test_sheet_down_leaves_the_row_for_the_next_pass(world: _World) -> None:
    """R-G74: a pass that cannot rewrite leaves the join as it is, and the next pass finishes it."""
    synced, first_id, second_id = await _two(world)
    await _join(world, first_id, second_id)
    kept = await _folder_of(world, first_id)
    world.sheet.fail("read")

    await synced.run()
    assert not all(kept in concept for concept in _concepts(world))

    await synced.run()
    assert all(kept in concept for concept in _concepts(world))


async def test_the_month_check_stops_counting_the_moved_row_once_the_kept_expense_has_its_invoice(
    world: _World,
) -> None:
    """R-G74: a bank line on the closed expense's row no longer lacks a document."""
    _, first_id, second_id = await _two(world)
    await _file_invoice(world, first_id)
    async with world.pool.connection() as conn:
        cur = await conn.execute("SELECT id FROM expenses_book_rows WHERE expense_id = %s", (second_id,))
        [(row_id,)] = await cur.fetchall()
        await conn.execute(
            "INSERT INTO bank_lines (account_code, year, month, nn, day, description, direction, amount, "
            "book_row_id) VALUES ('BA-PEN', 2026, 11, 1, '2026-11-14', 'pago', 'out', 50.00, %s)",
            (row_id,),
        )
        before = await month_done(
            conn,
            "2026-11",
            open_answers=(),
            pending_mark=PENDING_MARK,
            photo_label=PHOTO_LABEL,
            account_firsts={},
        )
    assert before.without_document.count == 1

    await _join(world, first_id, second_id)

    async with world.pool.connection() as conn:
        after = await month_done(
            conn,
            "2026-11",
            open_answers=(),
            pending_mark=PENDING_MARK,
            photo_label=PHOTO_LABEL,
            account_firsts={},
        )
    assert after.without_document.count == 0
