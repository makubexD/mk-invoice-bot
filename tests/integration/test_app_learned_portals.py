"""Integration tests for the pool-backed learned portals lookup of the composition root (D219)."""

from collections.abc import AsyncIterator
from typing import Any

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from invoicebot.app import PoolLearnedPortals
from invoicebot.config.models import Portal
from invoicebot.store.learned_portals import APPROVED, REJECTED, TRIAL, WORKED, save

pytestmark = pytest.mark.asyncio(loop_scope="session")

#: From tests/synthetic_rucs.txt; no real RUC may appear here.
RUC = 20000000010
ENTRY = Portal(
    key="learned-test",
    adapter="generic",
    url="https://portal.example.test/consulta",
    status="active",
    fields={"serie": "#serie"},
    submit="#go",
)


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def clean_portals(db_pool: AsyncConnectionPool[AsyncConnection[Any]]) -> AsyncIterator[None]:
    """Start each test from an empty learned_portals table."""
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM learned_portals")
    yield


@pytest.mark.parametrize("state", [TRIAL, WORKED, APPROVED])
async def test_pool_learned_portals_returns_a_usable_entry(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], state: str
) -> None:
    """D219: an entry in any state but rejected is returned for its RUC."""
    async with db_pool.connection() as conn:
        await save(conn, RUC, 1, ENTRY, state)

    assert await PoolLearnedPortals(db_pool).portal_for(str(RUC)) == ENTRY


async def test_pool_learned_portals_ignores_a_rejected_entry(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D219: a rejected entry is not used."""
    async with db_pool.connection() as conn:
        await save(conn, RUC, 1, ENTRY, REJECTED)

    assert await PoolLearnedPortals(db_pool).portal_for(str(RUC)) is None


@pytest.mark.parametrize("ruc", [str(RUC), "not-a-ruc"])
async def test_pool_learned_portals_without_a_row_is_none(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], ruc: str
) -> None:
    """D219: no row, or a RUC that is not numeric, gives no entry."""
    assert await PoolLearnedPortals(db_pool).portal_for(ruc) is None
