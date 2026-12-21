"""H-1221: reading, applying and reporting the history import against Postgres."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from invoicebot.ops.reconcile_history import (
    DUPLICATE_NUMBER,
    NO_SHIPMENT_FOLDER,
    Conflict,
    Counts,
    HistoryPlan,
    InventoryRow,
    QuoteRecord,
    ShipmentRecord,
    plan_history,
    render_report,
    run_history,
)

type Conn = AsyncConnection[Any]
type Pool = AsyncConnectionPool[Conn]

pytestmark = pytest.mark.asyncio(loop_scope="session")

EARLIER = datetime(2026, 2, 1, 12, 0, tzinfo=UTC)
LATER = datetime(2026, 2, 10, 12, 0, tzinfo=UTC)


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
    folder_path: str = "Exportaciones/2026/Cliente A",
    name: str = "documento.pdf",
    modified_at: datetime = EARLIER,
    historic: bool = True,
) -> None:
    """Insert one reconcile_inventory row directly."""
    await conn.execute(
        """
        INSERT INTO reconcile_inventory (drive_id, folder_path, name, modified_at, historic)
        VALUES (%s, %s, %s, %s, %s)
        """,
        (drive_id, folder_path, name, modified_at, historic),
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


async def test_dry_run_writes_nothing(db_pool: Pool) -> None:
    """H-1221: a dry run leaves both history tables empty."""
    async with db_pool.connection() as conn:
        await _clean(conn)
        try:
            async with conn.transaction():
                await _seed(conn, "reconcile-history-test-1", name="Prof 7.pdf")
            async with conn.transaction():
                plan = await run_history(conn, apply=False)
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
                    folder_path="Exportaciones/2026/Cliente B",
                    name="otro.pdf",
                    modified_at=LATER,
                )
            async with conn.transaction():
                plan = await run_history(conn, apply=True)
            assert await _table_counts(conn) == (1, 2)
            assert await _quote_numbers(conn) == ["Prof7"]
            assert await _shipment_folders(conn) == [
                "Exportaciones/2026/Cliente A",
                "Exportaciones/2026/Cliente B",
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
                first = await run_history(conn, apply=True)
            counts_after_first = await _table_counts(conn)
            async with conn.transaction():
                second = await run_history(conn, apply=True)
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
                await run_history(conn, apply=True)
            async with conn.transaction():
                await _seed(conn, "reconcile-history-test-2", name="Prof 8.pdf")
            async with conn.transaction():
                await run_history(conn, apply=True)
            assert await _quote_numbers(conn) == ["Prof7", "Prof8"]
            assert await _table_counts(conn) == (2, 1)
        finally:
            await _clean(conn)


async def test_conflict_row_is_never_inserted(db_pool: Pool) -> None:
    """H-1221: a conflict row and a non-historic row are never inserted on apply."""
    async with db_pool.connection() as conn:
        await _clean(conn)
        try:
            async with conn.transaction():
                await _seed(conn, "reconcile-history-test-1", folder_path="Exportaciones/2026")
                await _seed(conn, "reconcile-history-test-2", name="Prof 9.pdf", historic=False)
            async with conn.transaction():
                plan = await run_history(conn, apply=True)
            assert plan.conflicts == (
                Conflict(drive_id="reconcile-history-test-1", reason=NO_SHIPMENT_FOLDER),
            )
            assert await _table_counts(conn) == (0, 0)
        finally:
            await _clean(conn)


async def test_apply_leaves_sales_and_exports_row_counts_unchanged(db_pool: Pool) -> None:
    """H-1221: an apply leaves the sales_quotes and exports_operations row counts unchanged."""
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
                await run_history(conn, apply=True)
            cur = await conn.execute(
                "SELECT (SELECT count(*) FROM sales_quotes), (SELECT count(*) FROM exports_operations)"
            )
            after = await cur.fetchone()
        finally:
            await _clean(conn)
    assert after == before


async def test_report_shows_counts_only() -> None:
    """H-1221: the report holds counts only, with no names or paths."""
    rows = [
        InventoryRow("a", "Exportaciones/2026/Cliente A", "Prof 7.pdf", EARLIER, True),
        InventoryRow("b", "Exportaciones/2026/Cliente A", "prof-007.pdf", LATER, True),
    ]
    plan = plan_history(rows)
    assert plan == HistoryPlan(
        quotes=(
            QuoteRecord(
                number="Prof7",
                source_drive_id="a",
                folder_path="Exportaciones/2026/Cliente A",
                file_name="Prof 7.pdf",
                document_date=EARLIER.date(),
            ),
        ),
        shipments=(
            ShipmentRecord(
                source_folder="Exportaciones/2026/Cliente A",
                year="2026",
                file_count=1,
                first_date=EARLIER.date(),
                last_date=EARLIER.date(),
            ),
        ),
        conflicts=(Conflict(drive_id="b", reason=DUPLICATE_NUMBER),),
    )

    report = render_report(plan, Counts(quotes=1, shipments=0))

    assert report == (
        "quotes: 1\n"
        "shipments: 1\n"
        "quotes already exist: 1\n"
        "shipments already exist: 0\n"
        "conflicts: 1\n"
        "  duplicate number: 1"
    )
    assert "Prof" not in report
    assert "Exportaciones" not in report
    assert "Cliente" not in report
    assert "pdf" not in report
