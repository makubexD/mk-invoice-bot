"""Tests for the resends waiting for a sign-in (BR-D01)."""

from __future__ import annotations

from typing import Any
from uuid import uuid4

from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from invoicebot.store.flow_b import load_flow_data
from invoicebot.store.invoices import create_invoice
from invoicebot.store.resends import RESEND_AUTH_KEY, hold_resend_for_auth, release_resends


async def test_release_takes_only_the_accounts_resends_once(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-D01: a sign-in releases its own account's waiting resends, once, and leaves the others."""
    account, other = f"acct-{uuid4().hex}", f"acct-{uuid4().hex}"
    async with db_pool.connection() as conn, conn.transaction():
        mine = await create_invoice(conn, f"resend-{uuid4().hex}", "telegram")
        theirs = await create_invoice(conn, f"resend-{uuid4().hex}", "telegram")
        await hold_resend_for_auth(conn, mine, "resend_eml", "microsoft", account)
        await hold_resend_for_auth(conn, theirs, "resend_laptop", "microsoft", other)

        first = await release_resends(conn, "microsoft", account)
        second = await release_resends(conn, "microsoft", account)
        left_mine = await load_flow_data(conn, mine)
        left_theirs = await load_flow_data(conn, theirs)

    assert first == [(mine, "resend_eml")]
    assert second == []
    assert RESEND_AUTH_KEY not in left_mine
    assert left_theirs[RESEND_AUTH_KEY]["step"] == "resend_laptop"
