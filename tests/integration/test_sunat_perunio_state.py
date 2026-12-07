"""Integration tests for Perunio's state in ``kv`` (R-S13, E-D020)."""

from collections.abc import AsyncIterator
from typing import Any

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from invoicebot.store import kv
from invoicebot.sunat.perunio_state import (
    SKIP_KEY,
    clear_low_notice,
    low_notice,
    set_low_notice,
    skip,
    skipped,
    unskip,
)

pytestmark = pytest.mark.asyncio(loop_scope="session")


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def empty_kv(db_pool: AsyncConnectionPool[AsyncConnection[Any]]) -> AsyncIterator[None]:
    """Start each test from an empty ``kv`` table."""
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM kv")
    yield


async def test_skip_twice_sets_it_once_and_keeps_the_first_kind(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-S13: the first block sets the flag; a later one neither sets it again nor changes its kind."""
    async with db_pool.connection() as conn:
        first = await skip(conn, "quota")
        second = await skip(conn, "auth")
        kind = await skipped(conn)

    assert (first, second, kind) == (True, False, "quota")


async def test_unskip_clears_the_flag_once(db_pool: AsyncConnectionPool[AsyncConnection[Any]]) -> None:
    """R-S13: unskip says it cleared a flag, then the flag is gone and a second unskip says False."""
    async with db_pool.connection() as conn:
        await skip(conn, "changed")
        first = await unskip(conn)
        kind = await skipped(conn)
        second = await unskip(conn)

    assert (first, kind, second) == (True, None, False)


async def test_skipped_with_a_malformed_value_raises(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-S13: a stored value that is no skip record raises ValueError, for the caller to map."""
    async with db_pool.connection() as conn:
        await kv.put(conn, SKIP_KEY, '{"kind": "weird"}', None)
        with pytest.raises(ValueError, match="malformed"):
            await skipped(conn)
        await kv.put(conn, SKIP_KEY, "not json", None)
        with pytest.raises(ValueError, match="Expecting"):
            await skipped(conn)


async def test_low_notice_is_set_read_and_cleared(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-S13: the low-credit marker holds the reading that sent the notice until it is cleared."""
    async with db_pool.connection() as conn:
        before = await low_notice(conn)
        await set_low_notice(conn, 18)
        during = await low_notice(conn)
        await clear_low_notice(conn)
        after = await low_notice(conn)

    assert (before, during, after) == (None, 18, None)
