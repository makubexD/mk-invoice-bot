"""Integration tests for the reconcile inventory table (R-9.16)."""

from typing import Any

import pytest
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

pytestmark = pytest.mark.asyncio(loop_scope="session")

EXPECTED_COLUMNS = {
    "drive_id",
    "folder_path",
    "name",
    "modified_at",
    "size_bytes",
    "supplier_ruc",
    "serie_numero",
    "seen_at",
    "historic",
}


async def test_reconcile_inventory_has_its_columns(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-9.16: the reconcile_inventory table exists with the columns the inventory stores."""
    async with db_pool.connection() as conn, conn.cursor() as cur:
        await cur.execute(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_schema = 'public' AND table_name = %s",
            ("reconcile_inventory",),
        )
        columns = {row[0] for row in await cur.fetchall()}
    assert columns == EXPECTED_COLUMNS


async def test_reconcile_inventory_upserts_by_drive_id(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-9.16: inserting the same drive_id twice with ON CONFLICT DO UPDATE leaves one row."""
    async with db_pool.connection() as conn, conn.transaction():
        await conn.execute("DELETE FROM reconcile_inventory WHERE drive_id = 'drive-upsert'")
        await conn.execute(
            """
            INSERT INTO reconcile_inventory (drive_id, folder_path, name)
            VALUES ('drive-upsert', 'Empresa/Facturas/2025', 'Factura_F005-3500.pdf')
            ON CONFLICT (drive_id) DO UPDATE
            SET folder_path = EXCLUDED.folder_path, name = EXCLUDED.name,
                seen_at = now()
            """
        )
        await conn.execute(
            """
            INSERT INTO reconcile_inventory (drive_id, folder_path, name)
            VALUES ('drive-upsert', 'Empresa/Exportaciones', 'renamed.pdf')
            ON CONFLICT (drive_id) DO UPDATE
            SET folder_path = EXCLUDED.folder_path, name = EXCLUDED.name,
                seen_at = now()
            """
        )
        cur = await conn.execute(
            "SELECT folder_path, name FROM reconcile_inventory WHERE drive_id = 'drive-upsert'"
        )
        rows = await cur.fetchall()
        await conn.execute("DELETE FROM reconcile_inventory WHERE drive_id = 'drive-upsert'")
    assert rows == [("Empresa/Exportaciones", "renamed.pdf")]
