"""A very long cell in the owner's book must not stop the sync (the book index hashes the concept)."""

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from integration.catalog_db import clear_catalog
from integration.expenses_db import clear_expenses
from integration.expenses_fakes import FakeSheet
from invoicebot.modules.expenses import book_owner
from invoicebot.modules.expenses.settings import BookSettings

pytestmark = pytest.mark.asyncio(loop_scope="session")

Pool = AsyncConnectionPool[AsyncConnection[Any]]

NOW = datetime(2026, 12, 2, 9, 0, tzinfo=UTC)
BOOK = BookSettings(spreadsheet_id="book-sheet-id", tab="2026", first_row=7)


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def _clean(db_pool: Pool) -> None:
    async with db_pool.connection() as conn:
        await clear_expenses(conn)
        await clear_catalog(conn)


async def test_a_5000_character_concept_does_not_stop_the_sync(db_pool: Pool) -> None:
    sheet = FakeSheet()
    long_text = "".join(f"{n:04x}" for n in range(1250))
    sheet.seed(
        "book-sheet-id", "2026", 7, ["BCP S/", "01/12/2026", long_text, Decimal("10.00"), None, None, None]
    )
    sheet.seed(
        "book-sheet-id", "2026", 8, ["BCP S/", "02/12/2026", "Normal", Decimal("5.00"), None, None, None]
    )
    synced = await book_owner.sync_owner_rows(db_pool.connection, sheet, BOOK, NOW)
    assert synced.added == 2
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT length(concept) FROM expenses_book_rows ORDER BY id")
        assert [r[0] for r in await cur.fetchall()] == [5000, 6]


async def test_a_5000_character_date_and_sheet_cell_does_not_stop_the_sync(db_pool: Pool) -> None:
    sheet = FakeSheet()
    long_text = "".join(f"{n:04x}" for n in range(1250))
    sheet.seed(
        "book-sheet-id", "2026", 7, [long_text, long_text, "Normal", Decimal("10.00"), None, None, None]
    )
    synced = await book_owner.sync_owner_rows(db_pool.connection, sheet, BOOK, NOW)
    assert synced.added == 1
