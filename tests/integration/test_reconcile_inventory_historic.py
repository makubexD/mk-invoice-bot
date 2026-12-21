"""R-9.16: the historic flag of the reconcile inventory: cutoff, rerun flip and searches."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from typing import Any

import pytest
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from integration.expenses_fakes import FakeFolders
from invoicebot.erp_google.drive_walk import WalkedFile
from invoicebot.modules.expenses.mailbox_dry_run import InventoryEntry, load_inventory
from invoicebot.ops.reconcile_inventory import run_inventory

type Conn = AsyncConnection[Any]
type Pool = AsyncConnectionPool[Conn]

pytestmark = pytest.mark.asyncio(loop_scope="session")


def _walker(files: dict[str, tuple[WalkedFile, ...]]) -> Callable[[str], AsyncIterator[WalkedFile]]:
    """Return a fake walker yielding the files seeded for a root id."""

    async def walking(root_id: str) -> AsyncIterator[WalkedFile]:
        for found in files.get(root_id, ()):
            yield found

    return walking


def _folders() -> tuple[FakeFolders, str]:
    """Return fake folders with the old tree and the Facturas/2024 id."""
    folders = FakeFolders("root")
    folders.mkdir("root/Empresa")
    folders.mkdir("root/Empresa/Facturas")
    facturas_2024 = folders.mkdir("root/Empresa/Facturas/2024")
    folders.mkdir("root/Empresa/EECC")
    folders.mkdir("root/Empresa/Exportaciones")
    return folders, facturas_2024


async def _historic_of(conn: Conn, drive_ids: tuple[str, ...]) -> list[bool]:
    """Return the historic flag of the given drive ids, skipping missing rows."""
    cur = await conn.execute(
        "SELECT historic FROM reconcile_inventory WHERE drive_id = ANY(%s) ORDER BY drive_id",
        (list(drive_ids),),
    )
    return [row[0] for row in await cur.fetchall()]


async def _cleanup(conn: Conn) -> None:
    """Delete the rows the historic tests seeded."""
    async with conn.transaction():
        await conn.execute("DELETE FROM reconcile_inventory WHERE drive_id LIKE 'reconcile-historic-test-%'")


async def test_file_modified_before_cutoff_is_historic(db_pool: Pool) -> None:
    """R-9.16: a file modified before HISTORIC_BEFORE is stored with historic true."""
    folders, facturas_2024 = _folders()
    walker = _walker(
        {
            facturas_2024: (
                WalkedFile(
                    "reconcile-historic-test-1",
                    "Factura_F005-3500.pdf",
                    "",
                    "2026-10-22T12:00:00.000Z",
                    1234,
                ),
                # 04:59:59Z is still 23:59:59 on the 22nd in Lima: historic only if the cutoff is Lima midnight
                WalkedFile(
                    "reconcile-historic-test-2",
                    "Factura_F005-3501.pdf",
                    "",
                    "2026-10-23T04:59:59.000Z",
                    1234,
                ),
            ),
        }
    )
    async with db_pool.connection() as conn:
        await _cleanup(conn)
        try:
            await run_inventory(conn, folders, walker)
            assert await _historic_of(conn, ("reconcile-historic-test-1", "reconcile-historic-test-2")) == [
                True,
                True,
            ]
        finally:
            await _cleanup(conn)


async def test_file_at_cutoff_or_without_date_is_not_historic(db_pool: Pool) -> None:
    """R-9.16: a file modified at the cutoff and one with no date are stored historic false."""
    folders, facturas_2024 = _folders()
    walker = _walker(
        {
            facturas_2024: (
                WalkedFile(
                    "reconcile-historic-test-2",
                    "Factura_F005-3501.pdf",
                    "",
                    "2026-10-23T05:00:00.000Z",
                    1234,
                ),
                WalkedFile(
                    "reconcile-historic-test-3",
                    "FACTURA_E001-828.pdf",
                    "",
                    None,
                    None,
                ),
            ),
        }
    )
    async with db_pool.connection() as conn:
        await _cleanup(conn)
        try:
            await run_inventory(conn, folders, walker)
            assert await _historic_of(conn, ("reconcile-historic-test-2", "reconcile-historic-test-3")) == [
                False,
                False,
            ]
        finally:
            await _cleanup(conn)


async def test_rerun_across_cutoff_flips_the_historic_flag(db_pool: Pool) -> None:
    """R-9.16: a rerun for the same drive_id with a new modified_at updates the historic flag."""
    folders, facturas_2024 = _folders()
    drive_id = "reconcile-historic-test-4"
    recent = _walker(
        {
            facturas_2024: (
                WalkedFile(drive_id, "Factura_F005-3502.pdf", "", "2026-10-24T12:00:00.000Z", 1234),
            ),
        }
    )
    old = _walker(
        {
            facturas_2024: (
                WalkedFile(drive_id, "Factura_F005-3502.pdf", "", "2026-10-21T12:00:00.000Z", 1234),
            ),
        }
    )
    async with db_pool.connection() as conn:
        await _cleanup(conn)
        try:
            await run_inventory(conn, folders, recent)
            after_recent = await _historic_of(conn, (drive_id,))
            await run_inventory(conn, folders, old)
            after_old = await _historic_of(conn, (drive_id,))
            await run_inventory(conn, folders, recent)
            after_recent_again = await _historic_of(conn, (drive_id,))
        finally:
            await _cleanup(conn)
    assert after_recent == [False]
    assert after_old == [True]
    assert after_recent_again == [False]


async def test_historic_rows_count_in_totals_and_load_inventory(db_pool: Pool) -> None:
    """R-9.16: historic rows still count in the inventory totals and in load_inventory."""
    folders, facturas_2024 = _folders()
    walker = _walker(
        {
            facturas_2024: (
                WalkedFile(
                    "reconcile-historic-test-5",
                    "20000000001_01_F001-00000001.PDF",
                    "Lotes",
                    "2026-10-22T12:00:00.000Z",
                    2345,
                ),
            ),
        }
    )
    async with db_pool.connection() as conn:
        await _cleanup(conn)
        try:
            counts = await run_inventory(conn, folders, walker)
            inventory = await load_inventory(conn)
        finally:
            await _cleanup(conn)
    assert counts == {("Facturas", "2024"): 1}
    assert (
        InventoryEntry("20000000001", "F001-00000001", "20000000001_01_F001-00000001.PDF", 2345) in inventory
    )
