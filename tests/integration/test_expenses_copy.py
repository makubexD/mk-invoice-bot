"""The accountants' copy, written by the periodic sync against real Postgres and a fake sheet (R-G18)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import date
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import pytest
import pytest_asyncio

from integration.catalog_chat import clean_catalog_chat  # noqa: F401  autouse once imported
from integration.expenses_db import clear_expenses
from integration.expenses_fakes import FakeFolders, FakeSheet
from integration.test_expenses_after import Pool, _World
from invoicebot.kernel.storage import Cell
from invoicebot.modules.expenses import copy, sync
from invoicebot.modules.expenses.settings import CopySettings

pytestmark = pytest.mark.asyncio(loop_scope="session")

_AUDIT_SQL = "SELECT detail FROM k_audit WHERE module = 'expenses' AND action = 'copy_written' ORDER BY id"


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def _no_expenses(db_pool: Pool) -> AsyncIterator[None]:
    async with db_pool.connection() as conn:
        await clear_expenses(conn)
        await conn.execute("DELETE FROM k_audit WHERE module = 'expenses' AND action = 'copy_written'")
    yield
    async with db_pool.connection() as conn:
        await clear_expenses(conn)


async def _add_row(pool: Pool, concept: str, day: date, out: str = "10.00") -> None:
    """Add a present row to the database book (R-G39)."""
    async with pool.connection() as conn:
        await conn.execute(
            "INSERT INTO expenses_book_rows (origin, idem_key, sheet_code, row_date, date_text, concept, "
            "out_pen, state) VALUES ('owner', %s, 'BCA', %s, %s, %s, %s, 'present')",
            (uuid4().hex, day, day.strftime("%d/%m/%Y"), concept, Decimal(out)),
        )


class _Copied:
    """A book with a heading row and one owner row, and the sync that copies it."""

    def __init__(self, pool: Pool, tmp_path: Path) -> None:
        self.world = _World(pool, tmp_path, FakeFolders("root"), FakeSheet())
        self.chat = self.world.chat()

    async def run(self) -> None:
        env = await self.world.env(self.chat)
        await self.world.run(self.chat, lambda task: sync.run(env, task))

    async def run_archived(self) -> None:
        env = await self.world.env(self.chat)
        book = env.settings.book.model_copy(update={"old_book_archived": True})
        target = env.settings.accountants_copy
        await self.world.run(
            self.chat, lambda task: copy.refresh(task.transaction, env.sheets, book, target, task.now())
        )

    async def seed(self, row: int, *values: Cell) -> None:
        book = (await self.world.env(self.chat)).settings.book
        self.world.sheet.seed(book.spreadsheet_id, book.tab, row, values)

    async def drop(self, row: int) -> None:
        book = (await self.world.env(self.chat)).settings.book
        del self.world.sheet.grid[(book.spreadsheet_id, book.tab)][row]

    async def copy(self) -> dict[int, list[Cell]]:
        target = (await self.world.env(self.chat)).settings.accountants_copy
        return self.world.sheet.grid.get((target.spreadsheet_id, target.tab), {})

    async def audits(self) -> list[dict[str, str]]:
        async with self.world.pool.connection() as conn:
            return [row[0] for row in await (await conn.execute(_AUDIT_SQL)).fetchall()]


@pytest_asyncio.fixture(loop_scope="session")
async def copied(db_pool: Pool, tmp_path: Path) -> _Copied:
    copied = _Copied(db_pool, tmp_path)
    await copied.seed(1, "Gastos 2026")
    await copied.seed(7, None, None, "nota del dueno")
    return copied


async def test_the_first_run_copies_columns_a_to_m_and_hides_row_4(copied: _Copied) -> None:
    """R-G18: values from row 1, nothing past column M, no cell value in the audit row."""
    await copied.seed(8, *["x"] * 14)

    await copied.run()

    rows = await copied.copy()
    assert rows[1][0] == "Gastos 2026"
    assert rows[7][2] == "nota del dueno"
    assert rows[8] == ["x"] * 13
    assert [row for _, _, row in copied.world.sheet.hidden] == [4]
    [detail] = await copied.audits()
    assert list(detail) == ["digest"]


async def test_an_unchanged_book_is_not_copied_again(copied: _Copied) -> None:
    """R-G18: no change, no write."""
    await copied.run()
    (await copied.copy()).clear()

    await copied.run()

    assert await copied.copy() == {}
    assert len(await copied.audits()) == 1


async def test_an_owner_edit_is_copied(copied: _Copied) -> None:
    """R-G18: an owner change counts as a change."""
    await copied.run()
    await copied.seed(7, None, None, "otra nota")

    await copied.run()

    assert (await copied.copy())[7][2] == "otra nota"
    assert len(await copied.audits()) == 2


async def test_a_shorter_book_clears_the_extra_rows(copied: _Copied) -> None:
    """R-G18: rows beyond the book are cleared."""
    await copied.run()
    await copied.drop(7)

    await copied.run()

    assert list(await copied.copy()) == [1]


@pytest.mark.parametrize("method", ["replace_tab", "hide_row"])
async def test_a_failed_write_leaves_no_audit_row_and_is_retried(copied: _Copied, method: str) -> None:
    """R-G18: only a finished write is recorded."""
    copied.world.sheet.fail(method)

    await copied.run()

    assert await copied.audits() == []

    await copied.run()

    assert (await copied.copy())[1][0] == "Gastos 2026"
    assert len(await copied.audits()) == 1


async def test_a_copy_that_names_a_book_tab_writes_nothing(copied: _Copied) -> None:
    """R-G18, E-D092: after a year switch, a copy left on last year's tab does not wipe it."""
    await copied.run()
    env = await copied.world.env(copied.chat)
    old = env.settings.book
    new_year = old.model_copy(update={"tab": "2027"})
    target = CopySettings(spreadsheet_id=old.spreadsheet_id, tab=old.tab)

    await copied.world.run(
        copied.chat, lambda task: copy.refresh(task.transaction, env.sheets, new_year, target, task.now())
    )

    assert copied.world.sheet.grid[(old.spreadsheet_id, old.tab)][7][2] == "nota del dueno"


async def test_an_archived_book_copies_the_database_rows(copied: _Copied) -> None:
    """R-G39: with the flag on the copy is the header plus present database rows, not the old book's rows."""
    await _add_row(copied.world.pool, "Grifo Sur", date(2026, 11, 14), "120.00")

    await copied.run_archived()

    rows = await copied.copy()
    assert rows[1][0] == "Gastos 2026"
    assert rows[7] == [
        "BCA",
        "14/11/2026",
        "Grifo Sur",
        None,
        Decimal("120.00"),
        None,
        None,
        None,
        None,
        None,
        None,
        None,
        None,
    ]
    assert 8 not in rows
    assert len(await copied.audits()) == 1


async def test_an_archived_book_picks_up_a_row_added_later(copied: _Copied) -> None:
    """R-G39: a database row added after a copy is written appears in the next refresh."""
    await _add_row(copied.world.pool, "Uno", date(2026, 11, 14))
    await copied.run_archived()

    await _add_row(copied.world.pool, "Dos", date(2026, 11, 15))
    await copied.run_archived()

    rows = await copied.copy()
    assert [rows[7][2], rows[8][2]] == ["Uno", "Dos"]
    assert len(await copied.audits()) == 2
