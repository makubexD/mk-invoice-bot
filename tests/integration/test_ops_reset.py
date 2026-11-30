"""Integration tests for the reset operation, dry run and apply (D229)."""

from collections.abc import AsyncIterator
from pathlib import Path

import pytest
import pytest_asyncio
from psycopg.types.json import Jsonb

from invoicebot.ops.reset import HOST_FOLDERS, reset
from invoicebot.sinks.onedrive import GraphError
from invoicebot.store.db import Pool
from invoicebot.store.reset import ResetBusy, wipe

pytestmark = pytest.mark.asyncio(loop_scope="session")

FOLDER_A = "Facturas/2026-11/F001-1"
FOLDER_B = "Facturas/2026-11/F001-2"


class _FakeDrive:
    """A drive that records deletes and fails for one folder."""

    def __init__(self, failing: str | None = None) -> None:
        self.deleted: list[str] = []
        self._failing = failing

    async def delete(self, path: str) -> None:
        """Record the delete, or fail for the configured folder."""
        if path == self._failing:
            raise GraphError(500)
        self.deleted.append(path)


async def _clear(pool: Pool) -> None:
    """Release any lease and wipe every invoice row."""
    async with pool.connection() as conn, conn.transaction():
        await conn.execute("UPDATE jobs SET lease_until = NULL")
        await wipe(conn)


@pytest_asyncio.fixture(loop_scope="session")
async def clean_pool(db_pool: Pool) -> AsyncIterator[Pool]:
    """Yield the pool with no invoice rows before and after the test."""
    await _clear(db_pool)
    yield db_pool
    await _clear(db_pool)


async def _seed(pool: Pool, *, leased: bool = False) -> None:
    """Commit two invoices with drive folders, and one job (leased when asked)."""
    async with pool.connection() as conn, conn.transaction():
        ids = []
        for numero, folder in (("1", FOLDER_A), ("2", FOLDER_B)):
            cur = await conn.execute(
                "INSERT INTO invoices (profile_id, origin_channel, state, flow_id, serie, numero, "
                "flow_data_json) VALUES ('profile-reset', 'whatsapp', 'DONE', 'flow-x', 'F001', %s, %s) "
                "RETURNING id",
                (numero, Jsonb({"folder_path": folder})),
            )
            row = await cur.fetchone()
            assert row is not None
            ids.append(row[0])
        await conn.execute("INSERT INTO jobs (invoice_id, step) VALUES (%s, 'extract')", (ids[0],))
        if leased:
            await conn.execute("UPDATE jobs SET lease_until = now() + interval '1 hour'")


def _seed_host(data_dir: Path) -> list[Path]:
    """Create the four host folders with one file and one directory each; return the entries."""
    entries = []
    for name in HOST_FOLDERS:
        folder = data_dir / name
        folder.mkdir()
        file = folder / "a.txt"
        file.write_text("x")
        sub = folder / "sub"
        sub.mkdir()
        (sub / "b.txt").write_text("y")
        entries.extend([file, sub])
    return entries


async def _invoice_count(pool: Pool) -> int:
    """Return how many invoice rows exist."""
    async with pool.connection() as conn:
        cur = await conn.execute("SELECT count(*) FROM invoices")
        row = await cur.fetchone()
        assert row is not None
        return int(row[0])


async def test_dry_run_lists_everything_and_changes_nothing(clean_pool: Pool, tmp_path: Path) -> None:
    """D229: the dry run lists invoices, both folders and the host folders, and removes nothing."""
    await _seed(clean_pool)
    entries = _seed_host(tmp_path)
    drive = _FakeDrive()
    lines = await reset(clean_pool, tmp_path, drive, apply=False)
    assert lines[0] == "invoices: 2"
    assert f"drive: {FOLDER_A}" in lines
    assert f"drive: {FOLDER_B}" in lines
    for name in HOST_FOLDERS:
        assert f"host: {tmp_path / name}" in lines
    assert lines[-1] == "dry run: nothing changed"
    assert await _invoice_count(clean_pool) == 2
    assert drive.deleted == []
    assert all(entry.exists() for entry in entries)


async def test_apply_wipes_rows_deletes_folders_and_empties_host(clean_pool: Pool, tmp_path: Path) -> None:
    """D229: apply empties the tables, deletes both folders, reports the failed one, empties host folders."""
    await _seed(clean_pool)
    _seed_host(tmp_path)
    drive = _FakeDrive(failing=FOLDER_B)
    lines = await reset(clean_pool, tmp_path, drive, apply=True)
    assert await _invoice_count(clean_pool) == 0
    assert drive.deleted == [FOLDER_A]
    assert f"drive: failed {FOLDER_B}" in lines
    assert f"drive: deleted {FOLDER_A}" in lines
    for name in HOST_FOLDERS:
        assert (tmp_path / name).is_dir()
        assert list((tmp_path / name).iterdir()) == []


async def test_apply_unlinks_a_symlink_and_keeps_its_target(clean_pool: Pool, tmp_path: Path) -> None:
    """D229: a link in mail/ pointing outside data_dir is unlinked; its target survives."""
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("keep")
    _seed_host(data_dir)
    link = data_dir / "mail" / "link"
    link.symlink_to(outside, target_is_directory=True)
    await reset(clean_pool, data_dir, _FakeDrive(), apply=True)
    assert not link.is_symlink()
    assert (outside / "keep.txt").read_text() == "keep"


async def test_no_drive_dry_run_says_so_and_apply_still_wipes(clean_pool: Pool, tmp_path: Path) -> None:
    """D229: without a drive the dry run says none configured and apply still wipes rows and files."""
    await _seed(clean_pool)
    _seed_host(tmp_path)
    dry = await reset(clean_pool, tmp_path, None, apply=False)
    assert "drive: none configured" in dry
    assert not any(line.startswith("drive: Facturas") for line in dry)
    done = await reset(clean_pool, tmp_path, None, apply=True)
    assert "drive: none configured" in done
    assert await _invoice_count(clean_pool) == 0
    assert list((tmp_path / "mail").iterdir()) == []


async def test_apply_with_a_leased_job_raises_busy_and_removes_no_file(
    clean_pool: Pool, tmp_path: Path
) -> None:
    """D229: a leased job makes apply raise ResetBusy before any drive or host change."""
    await _seed(clean_pool, leased=True)
    entries = _seed_host(tmp_path)
    drive = _FakeDrive()
    with pytest.raises(ResetBusy):
        await reset(clean_pool, tmp_path, drive, apply=True)
    assert all(entry.exists() for entry in entries)
    assert drive.deleted == []
    assert await _invoice_count(clean_pool) == 2
