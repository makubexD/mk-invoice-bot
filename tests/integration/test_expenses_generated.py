"""The generated book against real Postgres and a fake sheet (R-G37, E-D263)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import date
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import pytest
import pytest_asyncio

from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    clean_catalog_chat,
)
from integration.expenses_db import clear_expenses
from integration.expenses_fakes import FakeFolders, FakeSheet
from integration.test_expenses_after import NOW, Pool, _World
from invoicebot.kernel.storage import Cell, StorageUnavailable
from invoicebot.modules.expenses import generated, sync

pytestmark = pytest.mark.asyncio(loop_scope="session")

_FILE = "generated-file"


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def _no_expenses(db_pool: Pool) -> AsyncIterator[None]:
    async with db_pool.connection() as conn:
        await clear_expenses(conn)
    yield
    async with db_pool.connection() as conn:
        await clear_expenses(conn)


@pytest.fixture
def sheet() -> FakeSheet:
    return FakeSheet()


async def _row(pool: Pool, concept: str, day: date | None, out: str = "10.00") -> None:
    async with pool.connection() as conn:
        await conn.execute(
            "INSERT INTO expenses_book_rows (origin, idem_key, sheet_code, row_date, date_text, concept, "
            "out_pen, state) VALUES ('owner', %s, 'BCA', %s, %s, %s, %s, 'present')",
            (uuid4().hex, day, day.isoformat() if day else "sin fecha", concept, Decimal(out)),
        )


async def _refresh(pool: Pool, sheet: FakeSheet) -> None:
    await generated.refresh(pool.connection, sheet, _FILE, NOW)


def _tab(sheet: FakeSheet, tab: str) -> list[list[Cell]]:
    return [row for _, row in sorted(sheet.grid[(_FILE, tab)].items())]


def _concepts(sheet: FakeSheet, tab: str) -> list[Cell]:
    rows = _tab(sheet, tab)
    return [row[2] for row in rows[rows.index([]) + 2 :]]


def _totals(sheet: FakeSheet, tab: str) -> list[list[Cell]]:
    rows = _tab(sheet, tab)
    return rows[1 : rows.index([])]


async def test_refresh_two_years_writes_each_tab_and_todos_with_totals(
    db_pool: Pool, sheet: FakeSheet
) -> None:
    """R-G37: one tab per year and Todos, rows in date then entry order, totals per bank and currency."""
    await _row(db_pool, "b", date(2025, 3, 2), "5.00")
    await _row(db_pool, "c", date(2026, 1, 9))
    await _row(db_pool, "a", date(2025, 3, 1), "2.50")

    await _refresh(db_pool, sheet)

    assert _concepts(sheet, "2025") == ["a", "b"]
    assert _concepts(sheet, "2026") == ["c"]
    assert _concepts(sheet, "Todos") == ["a", "b", "c"]
    zero = Decimal(0)
    assert _totals(sheet, "2025") == [
        ["BCA", "PEN", zero, Decimal("7.50")],
        ["BCA", "USD", zero, zero],
    ]
    assert _totals(sheet, "Todos")[0] == ["BCA", "PEN", zero, Decimal("17.50")]


async def test_refresh_undated_row_is_only_in_todos(db_pool: Pool, sheet: FakeSheet) -> None:
    """E-D263: a row with no date belongs to no year."""
    await _row(db_pool, "dated", date(2026, 1, 9))
    await _row(db_pool, "undated", None)

    await _refresh(db_pool, sheet)

    assert await sheet.tabs(_FILE) == ["Todos", "2026"]
    assert _concepts(sheet, "2026") == ["dated"]
    assert _concepts(sheet, "Todos") == ["dated", "undated"]


async def test_refresh_mistyped_year_gets_no_tab(db_pool: Pool, sheet: FakeSheet) -> None:
    """E-D263: a year before 2000 or after next year is only in Todos."""
    await _row(db_pool, "old", date(207, 1, 9))
    await _row(db_pool, "far", date(2062, 1, 9))

    await _refresh(db_pool, sheet)

    assert await sheet.tabs(_FILE) == ["Todos"]
    assert _concepts(sheet, "Todos") == ["old", "far"]


async def test_refresh_unchanged_data_writes_nothing(db_pool: Pool, sheet: FakeSheet) -> None:
    """R-G37: an unchanged tab is not written again."""
    await _row(db_pool, "a", date(2026, 1, 9))
    await _refresh(db_pool, sheet)
    for method in ("tabs", "add_tab", "replace_tab"):
        sheet.fail(method)

    await _refresh(db_pool, sheet)


async def test_refresh_foreign_non_empty_tab_is_left_alone(db_pool: Pool, sheet: FakeSheet) -> None:
    """E-D263: a tab with data the bot did not write is never overwritten; the others are written."""
    sheet.seed(_FILE, "2026", 1, ["mine"])
    await _row(db_pool, "a", date(2026, 1, 9))

    await _refresh(db_pool, sheet)
    await _refresh(db_pool, sheet)

    assert _tab(sheet, "2026") == [["mine"]]
    assert _concepts(sheet, "Todos") == ["a"]


async def test_refresh_failed_first_write_is_retried(db_pool: Pool, sheet: FakeSheet) -> None:
    """E-D263: the claim is kept, so a half-written tab is still the bot's."""
    await _row(db_pool, "a", date(2026, 1, 9))
    sheet.fail("replace_tab")
    with pytest.raises(StorageUnavailable):
        await _refresh(db_pool, sheet)
    sheet.seed(_FILE, "Todos", 1, ["half"])

    await _refresh(db_pool, sheet)

    assert _concepts(sheet, "Todos") == ["a"]


async def test_refresh_gone_row_leaves_and_emptied_year_keeps_headings(
    db_pool: Pool, sheet: FakeSheet
) -> None:
    """E-D263: a gone row leaves its tabs; a year left with no rows keeps its headings."""
    await _row(db_pool, "old", date(2025, 3, 1))
    await _row(db_pool, "kept", date(2026, 1, 9))
    await _refresh(db_pool, sheet)
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE expenses_book_rows SET state = 'gone' WHERE concept = 'old'")

    await _refresh(db_pool, sheet)

    assert _concepts(sheet, "Todos") == ["kept"]
    assert _concepts(sheet, "2025") == []
    assert _totals(sheet, "2025") == []
    assert _tab(sheet, "2025")[-1][:3] == ["Banco", "Fecha", "Concepto"]


@pytest.mark.parametrize("target", [None, _FILE])
async def test_sync_writes_the_generated_book_only_when_configured(
    db_pool: Pool, tmp_path: Path, target: str | None
) -> None:
    """R-G37: with no generated_book the sync writes no generated tab."""
    world = _World(db_pool, tmp_path, FakeFolders("root"), FakeSheet())
    chat = world.chat()
    env = await world.env(chat)
    env = replace(env, settings=env.settings.model_copy(update={"generated_book": target}))
    await _row(db_pool, "a", date(2026, 1, 9))

    await world.run(chat, lambda task: sync.run(env, task))

    assert ("Todos" in {tab for _, tab in world.sheet.grid}) is (target is not None)
