"""The store of changed ERP texts (admin spec R-A3, R-A4)."""

from datetime import UTC, datetime
from typing import Any

import pytest
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from invoicebot.kernel.text_store import StoredText, delete_text, save_text, stored_texts

pytestmark = [pytest.mark.asyncio(loop_scope="session"), pytest.mark.usefixtures("empty_texts")]

_WHEN = datetime(2026, 12, 7, 9, 0, tzinfo=UTC)

Pool = AsyncConnectionPool[AsyncConnection[Any]]


async def test_an_empty_table_reads_as_empty(db_pool: Pool) -> None:
    """R-A3: with nothing changed there are no stored texts."""
    async with db_pool.connection() as conn:
        assert await stored_texts(conn) == []


async def test_a_saved_text_is_read_back(db_pool: Pool) -> None:
    """R-A4: a changed text is stored with who changed it and when."""
    row = StoredText("AD-039", "Escribe algo.", "admin", _WHEN)
    async with db_pool.connection() as conn:
        await save_text(conn, row)
        assert await stored_texts(conn) == [row]


async def test_saving_again_replaces_the_row(db_pool: Pool) -> None:
    """R-A4: one row per id."""
    later = StoredText("AD-039", "Otra frase.", "second", datetime(2026, 12, 8, 9, 0, tzinfo=UTC))
    async with db_pool.connection() as conn:
        await save_text(conn, StoredText("AD-039", "Escribe algo.", "admin", _WHEN))
        await save_text(conn, later)
        assert await stored_texts(conn) == [later]


async def test_delete_says_whether_there_was_a_row(db_pool: Pool) -> None:
    """R-A4: "Original" removes the row; a second time there is nothing to remove."""
    async with db_pool.connection() as conn:
        await save_text(conn, StoredText("AD-039", "Escribe algo.", "admin", _WHEN))
        assert await delete_text(conn, "AD-039") is True
        assert await delete_text(conn, "AD-039") is False
