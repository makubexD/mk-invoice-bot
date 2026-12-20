"""R-TX12: the expense categories "Impuestos" and "Bancos" replace "Impuestos y bancos"."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from integration.catalog_db import EXPENSES_GROUP
from invoicebot.modules.catalog import parties

pytestmark = pytest.mark.asyncio(loop_scope="session")

Pool = AsyncConnectionPool[AsyncConnection[Any]]
Conn = AsyncConnection[Any]


@pytest_asyncio.fixture(loop_scope="session")
async def conn(db_pool: Pool) -> AsyncIterator[Conn]:
    """Yield a connection whose writes are all rolled back."""
    async with db_pool.connection() as connection, connection.transaction(force_rollback=True):
        yield connection


async def test_tax_categories_split_replaces_old_one(conn: Conn) -> None:
    """R-TX12: expenses offer Impuestos and Bancos, and hide Impuestos y bancos without deleting it."""
    names = {c.name for c in await parties.categories(conn, purpose="expenses")}

    cur = await conn.execute(
        "SELECT c.hidden_at FROM catalog_categories c JOIN catalog_groups g ON g.id = c.group_id"
        " WHERE c.name = 'Impuestos y bancos' AND g.name = %s",
        (EXPENSES_GROUP,),
    )
    old = await cur.fetchone()

    assert {"Impuestos", "Bancos"} <= names
    assert "Impuestos y bancos" not in names
    assert old is not None
    assert old[0] is not None
