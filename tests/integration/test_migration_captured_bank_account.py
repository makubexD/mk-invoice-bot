"""Migration 0103: the account a person said paid a captured receipt, and the told mark reset (R-G76)."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from integration.test_invoices_store import _run_alembic

pytestmark = pytest.mark.asyncio(loop_scope="session")

Pool = AsyncConnectionPool[AsyncConnection[Any]]

_INVOICE = (
    "INSERT INTO invoices (profile_id, origin_channel, state) VALUES ('yo', 'telegram', 'DONE') RETURNING id"
)
_ROW = (
    "INSERT INTO expenses_captured (capture_id, state, sender, ruc, issuer_name, kind, doc, total, "
    "currency, issued_on, told) VALUES (%s, %s, 'yo', '20000000001', 'X', 'factura', 'F001-1', 10, "
    "'PEN', '2026-12-05', %s)"
)


async def _told(db_pool: Pool, invoice_id: int) -> str | None:
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT told FROM expenses_captured WHERE capture_id = %s", (invoice_id,))
        row = await cur.fetchone()
    assert row is not None
    return row[0]


async def test_upgrade_clears_told_of_waiting_receipts_with_the_cash_button_only(db_pool: Pool) -> None:
    """R-G76: a waiting receipt told GA-623 is told again, with the bank button; others keep their mark."""
    ids = []
    try:
        await asyncio.to_thread(_run_alembic, db_pool.conninfo, "0102", downgrade=True)
        async with db_pool.connection() as conn:
            for state, told in (("waiting", "GA-623"), ("waiting", "GA-636"), ("done", "GA-623")):
                cur = await conn.execute(_INVOICE)
                found = await cur.fetchone()
                assert found is not None
                ids.append(int(found[0]))
                await conn.execute(_ROW, (ids[-1], state, told))
    finally:
        await asyncio.to_thread(_run_alembic, db_pool.conninfo, "head")
    try:
        told = [await _told(db_pool, invoice_id) for invoice_id in ids]
    finally:
        async with db_pool.connection() as conn:
            await conn.execute("DELETE FROM expenses_captured WHERE capture_id = ANY(%s)", (ids,))
            await conn.execute("DELETE FROM invoices WHERE id = ANY(%s)", (ids,))

    assert told == [None, "GA-636", "GA-623"]
