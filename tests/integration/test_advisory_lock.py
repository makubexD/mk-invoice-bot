"""R-9.16: the shared Postgres advisory lock the filing tool and the bot's book writers use."""

from __future__ import annotations

from typing import Any
from uuid import uuid4

import pytest
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from invoicebot.kernel.advisory import BOOK_FILING_LOCK, hold

type Conn = AsyncConnection[Any]
type Pool = AsyncConnectionPool[Conn]

pytestmark = pytest.mark.asyncio(loop_scope="session")


@pytest.fixture
def lock_name() -> str:
    """Return a lock name unique to the test, so tests never share a lock in the session database."""
    return f"test_{uuid4().hex}"


async def test_book_filing_lock_is_the_agreed_name() -> None:
    """R-9.16: the book filing lock has one home and one name."""
    assert BOOK_FILING_LOCK == "expenses_book_filing"


async def test_exclusive_first_holder_gets_true(db_pool: Pool, lock_name: str) -> None:
    """R-9.16: the first exclusive holder acquires the lock."""
    async with hold(db_pool, lock_name) as acquired:
        assert acquired is True


async def test_exclusive_second_holder_gets_false(db_pool: Pool, lock_name: str) -> None:
    """R-9.16: a second exclusive holder cannot take a lock already held exclusively."""
    async with hold(db_pool, lock_name) as first:
        assert first is True
        async with hold(db_pool, lock_name) as second:
            assert second is False


async def test_shared_holder_gets_false_while_exclusive_is_held(db_pool: Pool, lock_name: str) -> None:
    """R-9.16: a shared holder is refused while an exclusive holder holds the lock."""
    async with hold(db_pool, lock_name) as exclusive:
        assert exclusive is True
        async with hold(db_pool, lock_name, shared=True) as shared:
            assert shared is False


async def test_shared_holders_coexist(db_pool: Pool, lock_name: str) -> None:
    """R-9.16: a shared holder acquires beside another shared holder."""
    async with hold(db_pool, lock_name, shared=True) as first:
        assert first is True
        async with hold(db_pool, lock_name, shared=True) as second:
            assert second is True


async def test_exclusive_holder_gets_false_while_shared_is_held(db_pool: Pool, lock_name: str) -> None:
    """R-9.16: an exclusive holder is refused while a shared holder holds the lock."""
    async with hold(db_pool, lock_name, shared=True) as shared:
        assert shared is True
        async with hold(db_pool, lock_name) as exclusive:
            assert exclusive is False


async def test_lock_is_free_again_after_block_exits(db_pool: Pool, lock_name: str) -> None:
    """R-9.16: the lock is released when the block exits normally."""
    async with hold(db_pool, lock_name) as acquired:
        assert acquired is True
    async with hold(db_pool, lock_name) as again:
        assert again is True


async def test_lock_is_released_when_block_raises(db_pool: Pool, lock_name: str) -> None:
    """R-9.16: the lock is released when the block raises."""
    with pytest.raises(RuntimeError, match="boom"):
        async with hold(db_pool, lock_name) as acquired:
            assert acquired is True
            raise RuntimeError("boom")
    async with hold(db_pool, lock_name) as again:
        assert again is True


async def test_second_pool_connection_works_while_lock_is_held(db_pool: Pool, lock_name: str) -> None:
    """R-9.16: holding the lock keeps only one connection, so the pool still serves another."""
    async with hold(db_pool, lock_name) as acquired:
        assert acquired is True
        async with db_pool.connection() as conn:
            cursor = await conn.execute("SELECT 1")
            row = await cursor.fetchone()
        assert row == (1,)
