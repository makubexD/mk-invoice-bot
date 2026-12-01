"""The area ``catalogo`` in the kernel's tables: its grant and a cover of it (R-C1, R-K11).

"Permisos" and invites are proved in ``test_erp_admin_channels.py``, beside its chat harness.
"""

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg.errors import CheckViolation
from psycopg_pool import AsyncConnectionPool

from invoicebot.kernel import store

NOW = datetime(2026, 12, 1, 15, 0, tzinfo=UTC)
OWNER = "yo"
SENDER = "luis"


@pytest_asyncio.fixture(loop_scope="session", autouse=True)
async def _no_grants(db_pool: AsyncConnectionPool[AsyncConnection[Any]]) -> None:
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM k_grants")


async def test_a_catalogo_grant_is_stored_and_an_unknown_area_is_not(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-C1: the widened CHECK takes ``catalogo`` and still refuses an area nobody defined."""
    async with db_pool.connection() as conn:
        await store.grant(conn, SENDER, "catalogo", OWNER, NOW)
        assert await store.own_areas(conn, SENDER) == frozenset({"catalogo"})
        with pytest.raises(CheckViolation):
            async with conn.transaction():
                await store.grant(conn, SENDER, "finanzas", OWNER, NOW)


async def test_a_cover_passes_catalogo_on_and_ends_it(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-C1, R-K23: ``catalogo`` is a business area, so a cover lends it and takes it back."""
    async with db_pool.connection() as conn:
        cover = store.Cover(SENDER, OWNER, frozenset({"catalogo"}), NOW + timedelta(days=1))
        await store.add_cover(conn, cover, OWNER, NOW)
        assert await store.granted_areas(conn, SENDER, NOW) == frozenset({"catalogo"})

        later = NOW + timedelta(hours=1)
        await store.end_cover(conn, SENDER, OWNER, later)

        assert await store.granted_areas(conn, SENDER, later) == frozenset()
