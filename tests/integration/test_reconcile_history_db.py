"""H-1221: reading, applying and reporting the history import against Postgres."""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any

import pytest
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from invoicebot.ops.reconcile_history import (
    NO_SHIPMENT_FOLDER,
    Conflict,
    HistoryPlan,
    apply_plan,
    load_rows,
    plan_history,
)
from invoicebot.ops.reconcile_inventory import (
    _UPSERT,
    COMPANY_FOLDER,
    EXPORTACIONES_FOLDER,
    HISTORIC_BEFORE,
)

type Conn = AsyncConnection[Any]
type Pool = AsyncConnectionPool[Conn]

pytestmark = pytest.mark.asyncio(loop_scope="session")

EARLIER = datetime(2026, 2, 1, 12, 0, tzinfo=UTC)
LATER = datetime(2026, 2, 10, 12, 0, tzinfo=UTC)
#: Modified after ``HISTORIC_BEFORE``, so the inventory marks the row non-historic.
NON_HISTORIC = datetime(2027, 1, 1, 12, 0, tzinfo=UTC)
PREFIX = f"{COMPANY_FOLDER}/{EXPORTACIONES_FOLDER}"
DEFAULT_FOLDER = f"{PREFIX}/2026/Cliente A"


async def _clean(conn: Conn) -> None:
    """Delete the seeded inventory rows and the history tables."""
    async with conn.transaction():
        await conn.execute("DELETE FROM reconcile_inventory WHERE drive_id LIKE 'reconcile-history-test-%'")
        await conn.execute("DELETE FROM history_quotes")
        await conn.execute("DELETE FROM history_shipments")


async def _seed(
    conn: Conn,
    drive_id: str,
    *,
    folder_path: str = DEFAULT_FOLDER,
    name: str = "documento.pdf",
    modified_at: datetime = EARLIER,
) -> None:
    """Insert one reconcile_inventory row through the inventory's own upsert SQL."""
    await conn.execute(
        _UPSERT,
        (
            drive_id,
            folder_path,
            name,
            modified_at,
            None,
            None,
            None,
            modified_at,
            modified_at,
            HISTORIC_BEFORE,
        ),
    )


async def _table_counts(conn: Conn) -> tuple[int, int]:
    """Return the row counts of history_quotes and history_shipments."""
    cur = await conn.execute(
        "SELECT (SELECT count(*) FROM history_quotes), (SELECT count(*) FROM history_shipments)"
    )
    row = await cur.fetchone()
    return (0, 0) if row is None else (int(row[0]), int(row[1]))


async def _quote_numbers(conn: Conn) -> list[str]:
    """Return the stored history quotation numbers in order."""
    cur = await conn.execute("SELECT number FROM history_quotes ORDER BY number")
    return [row[0] for row in await cur.fetchall()]


async def _shipment_folders(conn: Conn) -> list[str]:
    """Return the stored history shipment folders in order."""
    cur = await conn.execute("SELECT source_folder FROM history_shipments ORDER BY source_folder")
    return [row[0] for row in await cur.fetchall()]


async def _load_and_apply(conn: Conn) -> HistoryPlan:
    """Read, plan and apply the history import on ``conn``."""
    plan = plan_history(await load_rows(conn))
    await apply_plan(conn, plan)
    return plan


async def test_dry_run_writes_nothing(db_pool: Pool) -> None:
    """H-1221: a dry run leaves both history tables empty."""
    async with db_pool.connection() as conn:
        await _clean(conn)
        try:
            async with conn.transaction():
                await _seed(conn, "reconcile-history-test-1", name="Prof 7.pdf")
            plan = plan_history(await load_rows(conn))
            assert await _table_counts(conn) == (0, 0)
            assert len(plan.quotes) == 1
            assert len(plan.shipments) == 1
        finally:
            await _clean(conn)


async def test_apply_creates_the_planned_counts(db_pool: Pool) -> None:
    """H-1221: apply creates the planned history quotations and shipments."""
    async with db_pool.connection() as conn:
        await _clean(conn)
        try:
            async with conn.transaction():
                await _seed(conn, "reconcile-history-test-1", name="Prof 7.pdf")
                await _seed(conn, "reconcile-history-test-2", name="documento.pdf")
                await _seed(
                    conn,
                    "reconcile-history-test-3",
                    folder_path=f"{PREFIX}/2026/Cliente B",
                    name="otro.pdf",
                    modified_at=LATER,
                )
            async with conn.transaction():
                plan = await _load_and_apply(conn)
            assert await _table_counts(conn) == (1, 2)
            assert await _quote_numbers(conn) == ["Prof7"]
            assert await _shipment_folders(conn) == [
                f"{PREFIX}/2026/Cliente A",
                f"{PREFIX}/2026/Cliente B",
            ]
            assert len(plan.quotes) == 1
            assert len(plan.shipments) == 2
        finally:
            await _clean(conn)


async def test_apply_twice_leaves_the_same_counts(db_pool: Pool) -> None:
    """H-1221: applying twice leaves the same counts in both history tables."""
    async with db_pool.connection() as conn:
        await _clean(conn)
        try:
            async with conn.transaction():
                await _seed(conn, "reconcile-history-test-1", name="Prof 7.pdf")
            async with conn.transaction():
                first = await _load_and_apply(conn)
            counts_after_first = await _table_counts(conn)
            async with conn.transaction():
                second = await _load_and_apply(conn)
            assert await _table_counts(conn) == counts_after_first == (1, 1)
            assert second == first
        finally:
            await _clean(conn)


async def test_rerun_after_a_new_inventory_row_adds_only_the_new_one(db_pool: Pool) -> None:
    """H-1221: a re-run after a new inventory row adds only the new quotation."""
    async with db_pool.connection() as conn:
        await _clean(conn)
        try:
            async with conn.transaction():
                await _seed(conn, "reconcile-history-test-1", name="Prof 7.pdf")
            async with conn.transaction():
                await _load_and_apply(conn)
            async with conn.transaction():
                await _seed(conn, "reconcile-history-test-2", name="Prof 8.pdf")
            async with conn.transaction():
                await _load_and_apply(conn)
            assert await _quote_numbers(conn) == ["Prof7", "Prof8"]
            assert await _table_counts(conn) == (2, 1)
        finally:
            await _clean(conn)


async def test_rerun_updates_an_imported_shipment_folder(db_pool: Pool) -> None:
    """H-1221: a new historic file in an imported shipment folder updates its count and last_date."""
    async with db_pool.connection() as conn:
        await _clean(conn)
        try:
            async with conn.transaction():
                await _seed(conn, "reconcile-history-test-1")
            async with conn.transaction():
                await _load_and_apply(conn)
            async with conn.transaction():
                await _seed(conn, "reconcile-history-test-2", modified_at=LATER)
            async with conn.transaction():
                await _load_and_apply(conn)
            cur = await conn.execute(
                "SELECT source_folder, file_count, first_date, last_date FROM history_shipments"
            )
            rows = await cur.fetchall()
            assert rows == [(f"{PREFIX}/2026/Cliente A", 2, date(2026, 2, 1), date(2026, 2, 10))]
            assert await _table_counts(conn) == (0, 1)
        finally:
            await _clean(conn)


async def test_conflict_row_is_never_inserted(db_pool: Pool) -> None:
    """H-1221: a conflict row and a non-historic row are never inserted on apply."""
    async with db_pool.connection() as conn:
        await _clean(conn)
        try:
            async with conn.transaction():
                await _seed(conn, "reconcile-history-test-1", folder_path=f"{PREFIX}/2026")
                await _seed(
                    conn,
                    "reconcile-history-test-2",
                    name="Prof 9.pdf",
                    modified_at=NON_HISTORIC,
                )
            async with conn.transaction():
                plan = await _load_and_apply(conn)
            assert plan.conflicts == (
                Conflict(drive_id="reconcile-history-test-1", reason=NO_SHIPMENT_FOLDER),
            )
            assert await _table_counts(conn) == (0, 0)
        finally:
            await _clean(conn)


async def test_load_rows_prefix_filter_excludes_lookalike_folders(db_pool: Pool) -> None:
    """H-1221: load_rows returns only the rows under the exact Empresa/Exportaciones prefix."""
    async with db_pool.connection() as conn:
        await _clean(conn)
        try:
            async with conn.transaction():
                await _seed(
                    conn,
                    "reconcile-history-test-1",
                    folder_path=f"{COMPANY_FOLDER}/Facturas/2026",
                )
                await _seed(
                    conn,
                    "reconcile-history-test-2",
                    folder_path=f"{COMPANY_FOLDER}/{EXPORTACIONES_FOLDER}X/2026/A",
                )
                await _seed(
                    conn,
                    "reconcile-history-test-3",
                    folder_path=f"{COMPANY_FOLDER}/{EXPORTACIONES_FOLDER}/2026/Cliente A",
                )
            rows = await load_rows(conn)
            assert [row.drive_id for row in rows] == ["reconcile-history-test-3"]
        finally:
            await _clean(conn)


async def test_apply_leaves_sales_and_exports_row_counts_unchanged(db_pool: Pool) -> None:
    """H-1221: an apply leaves sales_quotes and exports_operations untouched; it never writes them."""
    async with db_pool.connection() as conn:
        await _clean(conn)
        try:
            async with conn.transaction():
                await _seed(conn, "reconcile-history-test-1", name="Prof 7.pdf")
            cur = await conn.execute(
                "SELECT (SELECT count(*) FROM sales_quotes), (SELECT count(*) FROM exports_operations)"
            )
            before = await cur.fetchone()
            async with conn.transaction():
                await _load_and_apply(conn)
            cur = await conn.execute(
                "SELECT (SELECT count(*) FROM sales_quotes), (SELECT count(*) FROM exports_operations)"
            )
            after = await cur.fetchone()
        finally:
            await _clean(conn)
    assert after == before
