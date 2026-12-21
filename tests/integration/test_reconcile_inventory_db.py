"""R-9.16: the reconcile inventory command against Postgres: upsert idempotence and CSV output."""

from __future__ import annotations

import csv
import io
from collections.abc import AsyncIterator, Callable
from typing import Any

import pytest
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from integration.expenses_fakes import FakeFolders
from invoicebot.erp_google.drive_walk import WalkedFile
from invoicebot.ops.reconcile_inventory import CSV_NAME, CsvExists, run_inventory

type Conn = AsyncConnection[Any]
type Pool = AsyncConnectionPool[Conn]

pytestmark = pytest.mark.asyncio(loop_scope="session")


def _walker(files: dict[str, tuple[WalkedFile, ...]]) -> Callable[[str], AsyncIterator[WalkedFile]]:
    """Return a fake walker yielding the files seeded for a root id."""

    async def walking(root_id: str) -> AsyncIterator[WalkedFile]:
        for found in files.get(root_id, ()):
            yield found

    return walking


async def test_reconcile_inventory_upserts_once_and_writes_one_line_per_file(db_pool: Pool) -> None:
    """R-9.16: reruns upsert by drive_id, and a rerun with the existing CSV is refused unwritten."""
    folders = FakeFolders("root")
    folders.mkdir("root/Empresa")
    folders.mkdir("root/Empresa/Facturas")
    facturas_2024 = folders.mkdir("root/Empresa/Facturas/2024")
    facturas_2025 = folders.mkdir("root/Empresa/Facturas/2025")
    eecc = folders.mkdir("root/Empresa/EECC")
    exportaciones = folders.mkdir("root/Empresa/Exportaciones")
    csv_folder = folders.mkdir("root/Privada")
    walker = _walker(
        {
            facturas_2024: (
                WalkedFile(
                    "reconcile-test-1",
                    "Factura_F005-3500.pdf",
                    "",
                    "2024-01-02T03:04:05.000Z",
                    1234,
                ),
                WalkedFile(
                    "reconcile-test-2",
                    "20000000001_01_F001-00000001.PDF",
                    "Lotes",
                    "2024-02-03T04:05:06.000Z",
                    2345,
                ),
            ),
            facturas_2025: (WalkedFile("reconcile-test-3", "FACTURA_E001-828.pdf", "", None, None),),
            eecc: (
                WalkedFile(
                    "reconcile-test-4",
                    "10000000006-31-EG01-001.pdf",
                    "",
                    "2024-03-04T05:06:07.000Z",
                    3456,
                ),
            ),
            exportaciones: (
                WalkedFile("reconcile-test-5", "scan 001.pdf", "", "2024-04-05T06:07:08.000Z", 4567),
            ),
        }
    )

    async with db_pool.connection() as conn:
        async with conn.transaction():
            await conn.execute("DELETE FROM reconcile_inventory WHERE drive_id LIKE 'reconcile-test-%'")
        first = await run_inventory(conn, folders, walker, csv_folder=csv_folder)
        second = await run_inventory(conn, folders, walker)
        with pytest.raises(CsvExists):
            await run_inventory(conn, folders, walker, csv_folder=csv_folder)
        async with conn.transaction():
            cur = await conn.execute(
                """
                SELECT drive_id, folder_path, supplier_ruc, serie_numero,
                       modified_at IS NOT NULL, size_bytes
                FROM reconcile_inventory
                WHERE drive_id LIKE 'reconcile-test-%'
                ORDER BY drive_id
                """
            )
            rows = await cur.fetchall()
            await conn.execute("DELETE FROM reconcile_inventory WHERE drive_id LIKE 'reconcile-test-%'")

    assert (
        first
        == second
        == {
            ("Facturas", "2024"): 2,
            ("Facturas", "2025"): 1,
            ("EECC", None): 1,
            ("Exportaciones", None): 1,
        }
    )
    assert rows == [
        ("reconcile-test-1", "Empresa/Facturas/2024", None, "F005-3500", True, 1234),
        (
            "reconcile-test-2",
            "Empresa/Facturas/2024/Lotes",
            "20000000001",
            "F001-00000001",
            True,
            2345,
        ),
        ("reconcile-test-3", "Empresa/Facturas/2025", None, "E001-828", False, None),
        ("reconcile-test-4", "Empresa/EECC", "10000000006", "EG01-001", True, 3456),
        ("reconcile-test-5", "Empresa/Exportaciones", None, None, True, 4567),
    ]
    data = folders.files_in(csv_folder)[CSV_NAME]
    lines = list(csv.reader(io.StringIO(data.decode("utf-8"))))
    assert len(lines) == 6
    assert all(call[0] in {"child", "put_file"} for call in folders.calls)
