"""Migration 0100: the Drive files capture uploaded and the moves Gastos owes (D265, E-D882)."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from psycopg import AsyncConnection, errors
from psycopg_pool import AsyncConnectionPool

from integration.test_invoices_store import _run_alembic

pytestmark = pytest.mark.asyncio(loop_scope="session")

Pool = AsyncConnectionPool[AsyncConnection[Any]]

_INVOICE = (
    "INSERT INTO invoices (profile_id, origin_channel, state) VALUES ('yo', 'telegram', 'DONE') RETURNING id"
)
_FILE = (
    "INSERT INTO capture_drive_files (invoice_id, kind, position, account, file_id, name, sha256, folder_id) "
    "VALUES (%s, %s, %s, 'invoices_a', 'f1', '2026-11-05_x', 'abc', 'dir')"
)


async def _names(db_pool: Pool, query: str) -> set[str]:
    async with db_pool.connection() as conn:
        cur = await conn.execute(query)
        return {row[0] for row in await cur.fetchall()}


async def _invoice(db_pool: Pool) -> int:
    async with db_pool.connection() as conn:
        cur = await conn.execute(_INVOICE)
        row = await cur.fetchone()
    assert row is not None
    return int(row[0])


async def test_upgrade_creates_the_tables_and_the_column(db_pool: Pool) -> None:
    """E-D882: the head holds both tables and ``pending_move``; a document has no move column."""
    tables = await _names(db_pool, "SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
    docs = await _names(
        db_pool,
        "SELECT column_name FROM information_schema.columns WHERE table_name = 'expenses_documents'",
    )
    captured = await _names(
        db_pool,
        "SELECT column_name FROM information_schema.columns WHERE table_name = 'expenses_captured'",
    )

    assert {"capture_drive_files", "expenses_foreign_moved"} <= tables
    assert "move_from_id" not in docs
    assert "pending_move" in captured


async def test_a_drive_file_row_round_trips_and_its_key_is_unique(db_pool: Pool) -> None:
    """D265: one row per (receipt, kind, position); a kind outside photo, pdf, xml is refused."""
    invoice = await _invoice(db_pool)
    async with db_pool.connection() as conn:
        await conn.execute(_FILE, (invoice, "pdf", 0))
        cur = await conn.execute(
            "SELECT account, file_id, folder_id FROM capture_drive_files WHERE invoice_id = %s", (invoice,)
        )
        row = await cur.fetchone()
    assert row == ("invoices_a", "f1", "dir")
    with pytest.raises(errors.UniqueViolation):
        async with db_pool.connection() as conn:
            await conn.execute(_FILE, (invoice, "pdf", 0))
    with pytest.raises(errors.CheckViolation):
        async with db_pool.connection() as conn:
            await conn.execute(_FILE, (invoice, "zip", 0))


async def test_deleting_an_invoice_takes_its_drive_file_rows(db_pool: Pool) -> None:
    """D265: a previous image, which does not know the table, can still delete (forget) an invoice."""
    invoice = await _invoice(db_pool)
    async with db_pool.connection() as conn:
        await conn.execute(_FILE, (invoice, "pdf", 0))
        await conn.execute("DELETE FROM invoices WHERE id = %s", (invoice,))
        cur = await conn.execute("SELECT count(*) FROM capture_drive_files WHERE invoice_id = %s", (invoice,))
        assert await cur.fetchone() == (0,)


async def test_default_of_the_new_column(db_pool: Pool) -> None:
    """E-D882: ``pending_move`` is false unless set."""
    async with db_pool.connection() as conn:
        cur = await conn.execute(
            "SELECT column_default, is_nullable FROM information_schema.columns "
            "WHERE table_name = 'expenses_captured' AND column_name = 'pending_move'"
        )
        pending = await cur.fetchone()
    assert pending == ("false", "NO")


async def test_downgrade_drops_them_and_upgrade_restores(db_pool: Pool) -> None:
    """D265, E-D882: downgrading to 0099 removes the tables and the column; the head brings them back."""
    try:
        await asyncio.to_thread(_run_alembic, db_pool.conninfo, "0099", downgrade=True)
        tables = await _names(db_pool, "SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
        columns = await _names(
            db_pool,
            "SELECT column_name FROM information_schema.columns WHERE table_name = 'expenses_captured'",
        )
    finally:
        await asyncio.to_thread(_run_alembic, db_pool.conninfo, "head")
    assert not ({"capture_drive_files", "expenses_foreign_moved"} & tables)
    assert "pending_move" not in columns
