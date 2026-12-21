"""R-9.16: the reconcile exceptions run against Postgres: findings, statements and CSV."""

from __future__ import annotations

import csv
import io
from dataclasses import dataclass
from typing import Any

import pytest
from psycopg import AsyncConnection
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

from invoicebot.modules.expenses.reconcile_compare import CsvExists
from invoicebot.modules.expenses.reconcile_exceptions import ACTIONS, CSV_NAME, run_exceptions
from invoicebot.text import escape_formula

type Conn = AsyncConnection[Any]
type Pool = AsyncConnectionPool[Conn]

pytestmark = pytest.mark.asyncio(loop_scope="session")

CSV_FOLDER = "csv-folder-id"
PREFIX = "reconcile-exceptions-test-"


@dataclass(frozen=True)
class _Entry:
    id: str


class _Folders:
    """A Drive folder fake recording ``child`` and ``put_file`` calls."""

    def __init__(self, existing: dict[tuple[str, str], str] | None = None) -> None:
        self._existing = dict(existing or {})
        self.calls: list[tuple[str, ...]] = []
        self.files: dict[tuple[str, str], bytes] = {}

    async def child(self, parent_id: str, name: str) -> _Entry | None:
        """Return the seeded or previously put entry called ``name``, or None."""
        self.calls.append(("child", parent_id, name))
        if (parent_id, name) in self._existing:
            return _Entry(self._existing[(parent_id, name)])
        if (parent_id, name) in self.files:
            return _Entry(f"{parent_id}/{name}")
        return None

    async def put_file(self, folder_id: str, name: str, data: bytes, mime: str) -> str:
        """Record the uploaded file and return a synthetic id."""
        self.calls.append(("put_file", folder_id, name, mime))
        self.files[(folder_id, name)] = data
        return f"{folder_id}/{name}"


async def _seed(conn: Conn) -> None:
    """Seed two months of findings plus EECC, unparsed and out-of-folder inventory rows."""
    findings = [
        ("2025-01", "orphan_row", {"parsed_doc": "F001-999"}),
        ("2025-03", "only_db", {"concept": "Flete"}),
        ("2024-12", "only_sheet", {"concept": "Fuera de rango"}),
    ]
    for month, kind, detail in findings:
        await conn.execute(
            "INSERT INTO reconcile_compare (month, kind, detail) VALUES (%s, %s, %s)",
            (month, kind, Jsonb(detail)),
        )
    inventory = [
        (f"{PREFIX}bcp-01", "Empresa/EECC/BCP", "BCP_2025-01.pdf"),
        (f"{PREFIX}bcp-03", "Empresa/EECC/BCP", "BCP_2025-03.pdf"),
        (f"{PREFIX}ibk-unparsed", "Empresa/EECC", "IBK_estado.pdf"),
        (f"{PREFIX}facturas", "Empresa/Facturas/2025", "BCP_2025-02.pdf"),
    ]
    for drive_id, folder_path, name in inventory:
        await conn.execute(
            "INSERT INTO reconcile_inventory (drive_id, folder_path, name) VALUES (%s, %s, %s)",
            (drive_id, folder_path, name),
        )


async def _clear(conn: Conn) -> None:
    await conn.execute("DELETE FROM reconcile_compare WHERE month IN ('2024-12', '2025-01', '2025-03')")
    await conn.execute("DELETE FROM reconcile_inventory WHERE drive_id LIKE %s", (f"{PREFIX}%",))


async def _snapshot(conn: Conn) -> tuple[list[tuple[Any, ...]], list[tuple[Any, ...]]]:
    cur = await conn.execute(
        "SELECT month, kind, detail FROM reconcile_compare "
        "WHERE month IN ('2024-12', '2025-01', '2025-03') ORDER BY month, kind"
    )
    findings = list(await cur.fetchall())
    cur = await conn.execute(
        "SELECT drive_id, folder_path, name FROM reconcile_inventory "
        "WHERE drive_id LIKE %s ORDER BY drive_id",
        (f"{PREFIX}%",),
    )
    return findings, list(await cur.fetchall())


async def test_run_exceptions_writes_csv_and_reports_counts(db_pool: Pool) -> None:
    """R-9.16: the CSV lists findings, unparsed statements and missing months; tables stay unchanged."""
    folders = _Folders()
    async with db_pool.connection() as conn:
        async with conn.transaction():
            await _clear(conn)
            await _seed(conn)
        before = await _snapshot(conn)
        totals = await run_exceptions(conn, folders, CSV_FOLDER, escape_formula, "2025-01", "2025-03")
        after = await _snapshot(conn)
        async with conn.transaction():
            await _clear(conn)

    assert totals["orphan_row"] == 1
    assert totals["only_db"] == 1
    assert totals["only_sheet"] == 0
    assert totals["missing_statement"] == 4
    assert totals["unparsed_statement"] == 1
    assert after == before
    assert folders.calls == [
        ("child", CSV_FOLDER, CSV_NAME),
        ("put_file", CSV_FOLDER, CSV_NAME, "text/csv"),
    ]
    parsed = list(csv.reader(io.StringIO(folders.files[(CSV_FOLDER, CSV_NAME)].decode("utf-8"))))
    assert parsed[0] == ["kind", "month", "reference", "action"]
    rows = parsed[1:]
    assert [row for row in rows if row[0] == "unparsed_statement"] == [
        ["unparsed_statement", "", f"{PREFIX}ibk-unparsed", ACTIONS["unparsed_statement"]]
    ]
    assert sorted((row[1], row[2]) for row in rows if row[0] == "missing_statement") == [
        ("2025-01", "ibk"),
        ("2025-02", "bcp"),
        ("2025-02", "ibk"),
        ("2025-03", "ibk"),
    ]
    assert all(f"{PREFIX}facturas" not in row[2] for row in rows)
    assert not any("BCP_2025-02.pdf" in cell for row in rows for cell in row)
    assert all(row[3] == ACTIONS[row[0]] for row in rows)


async def test_run_exceptions_refuses_an_existing_csv(db_pool: Pool) -> None:
    """R-9.16: an existing reconcile_exceptions.csv raises CsvExists and puts nothing."""
    folders = _Folders({(CSV_FOLDER, CSV_NAME): "existing-id"})
    async with db_pool.connection() as conn:
        with pytest.raises(CsvExists, match="already exists"):
            await run_exceptions(conn, folders, CSV_FOLDER, escape_formula, "2025-01", "2025-03")

    assert not any(call[0] == "put_file" for call in folders.calls)
    assert folders.files == {}
