"""A hold is released only by its own holder (a stale answer must not free another module's hold)."""

from __future__ import annotations

import pytest

from invoicebot.kernel import line_holds
from invoicebot.store.db import Pool

pytestmark = pytest.mark.asyncio(loop_scope="session")

_KEY: line_holds.LineKey = ("TEST-LH", 2026, 12, 1)


async def test_another_holders_release_leaves_the_hold_and_the_own_one_frees_it(db_pool: Pool) -> None:
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM k_line_holds WHERE account_code = 'TEST-LH'")
        assert await line_holds.hold(conn, _KEY, "tax")

        await line_holds.release(conn, _KEY, "expenses_refund")
        assert _KEY in await line_holds.held(conn)
        assert _KEY in await line_holds.held_by(conn, "tax")
        assert _KEY not in await line_holds.held_by(conn, "expenses_refund")

        await line_holds.release(conn, _KEY, "tax")
        assert _KEY not in await line_holds.held(conn)
