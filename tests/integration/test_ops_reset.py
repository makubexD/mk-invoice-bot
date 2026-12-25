"""Integration tests for the reset operation, dry run and apply (D229)."""

import asyncio
import logging
from collections.abc import AsyncIterator, Mapping
from pathlib import Path
from typing import Any

import httpx
import pytest
import pytest_asyncio
from psycopg.types.json import Jsonb

from invoicebot.ops.reset import HOST_FOLDERS, MAX_PARTIAL_FOLDERS, BackgroundReset, reset
from invoicebot.pipeline.chat_docs import DOCS_DIRECTORY
from invoicebot.pipeline.outgoing import Addressee, queue_message
from invoicebot.rules.messages_es import (
    RESET_BUSY,
    RESET_DONE,
    RESET_PARTIAL,
    RESET_PARTIAL_MORE,
    RESET_UNAVAILABLE,
)
from invoicebot.sinks.base import Drive
from invoicebot.sinks.onedrive import GraphError
from invoicebot.store.db import Pool
from invoicebot.store.reset import ResetBusy, wipe

pytestmark = pytest.mark.asyncio(loop_scope="session")

FOLDER_A = "Facturas/2026-11/F001-1"
FOLDER_B = "Facturas/2026-11/F001-2"
FOLDER_C = "Facturas/2026-11/F001-3"
#: More failed folders than RESET_PARTIAL lists, so two are only counted.
MANY_FOLDERS = tuple(f"Facturas/2026-11/F002-{n:02d}" for n in range(1, MAX_PARTIAL_FOLDERS + 3))
ASKER = Addressee("whatsapp", "profile-reset-asker")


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


class _ErrorDrive:
    """A drive that raises a given error for some folders and records the deletes of the others."""

    def __init__(self, errors: Mapping[str, Exception]) -> None:
        self.deleted: list[str] = []
        self._errors = errors

    async def delete(self, path: str) -> None:
        """Raise the folder's error, or record the delete."""
        if path in self._errors:
            raise self._errors[path]
        self.deleted.append(path)


async def _seed_folders(pool: Pool, folders: tuple[str, ...]) -> None:
    """Commit one invoice per drive folder."""
    async with pool.connection() as conn, conn.transaction():
        for numero, folder in enumerate(folders, start=1):
            await conn.execute(
                "INSERT INTO invoices (profile_id, origin_channel, state, flow_id, serie, numero, "
                "flow_data_json) VALUES ('profile-reset', 'whatsapp', 'DONE', 'flow-x', 'F002', %s, %s)",
                (str(numero), Jsonb({"folder_path": folder})),
            )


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
    """Create each host folder with one file and one directory; return the entries."""
    entries = []
    for name in HOST_FOLDERS:
        folder = data_dir / name
        folder.mkdir(parents=True)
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


async def test_apply_empties_the_copies_gastos_kept_and_not_its_staged_files(
    clean_pool: Pool, tmp_path: Path
) -> None:
    """R-G61: a reset removes Gastos's copies of receipts; a file waiting to go to Drive is not capture's."""
    await _seed(clean_pool)
    copy = tmp_path / "expenses" / "captured" / "7.pdf"
    staged = tmp_path / "expenses" / "staging" / "7.pdf"
    for path in (copy, staged):
        path.parent.mkdir(parents=True)
        path.write_bytes(b"x")

    assert f"host: {copy.parent}" in await reset(clean_pool, tmp_path, _FakeDrive(), apply=False)
    assert copy.exists()

    await reset(clean_pool, tmp_path, _FakeDrive(), apply=True)

    assert copy.parent.is_dir()
    assert not copy.exists()
    assert staged.exists()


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


async def test_apply_reports_transport_and_path_errors_as_failed_and_goes_on(
    clean_pool: Pool, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """D229: a connect error and a refused path fail their folders; the rest and the host still go."""
    await _seed_folders(clean_pool, (FOLDER_A, FOLDER_B, FOLDER_C))
    _seed_host(tmp_path)
    drive = _ErrorDrive({FOLDER_A: httpx.ConnectError("down"), FOLDER_B: ValueError("bad path")})
    with caplog.at_level(logging.WARNING, logger="invoicebot.ops.reset"):
        lines = await reset(clean_pool, tmp_path, drive, apply=True)
    assert f"drive: failed {FOLDER_A}" in lines
    assert f"drive: failed {FOLDER_B}" in lines
    assert drive.deleted == [FOLDER_C]
    for name in HOST_FOLDERS:
        assert list((tmp_path / name).iterdir()) == []
    warnings = [record.getMessage() for record in caplog.records if record.levelno == logging.WARNING]
    assert warnings == ["reset: 2 drive folders not deleted (ConnectError, ValueError)"]


async def test_apply_leaves_a_symlinked_host_folder_and_its_target_alone(
    clean_pool: Pool, tmp_path: Path
) -> None:
    """D229: a docs folder that is a link outside data_dir is not followed; its target's files survive."""
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("keep")
    for name in HOST_FOLDERS:
        if name != DOCS_DIRECTORY:
            (data_dir / name).mkdir(parents=True)
    (data_dir / DOCS_DIRECTORY).symlink_to(outside, target_is_directory=True)
    lines = await reset(clean_pool, data_dir, _FakeDrive(), apply=True)
    assert (data_dir / DOCS_DIRECTORY).is_symlink()
    assert (outside / "keep.txt").read_text() == "keep"
    assert not any(str(data_dir / DOCS_DIRECTORY) in line for line in lines)


async def test_apply_does_not_reach_the_copies_through_a_linked_parent(
    clean_pool: Pool, tmp_path: Path
) -> None:
    """D229, R-G61: with ``expenses`` a link outside data_dir, the copies folder behind it is left alone."""
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    outside = tmp_path / "outside"
    (outside / "captured").mkdir(parents=True)
    (outside / "captured" / "keep.pdf").write_bytes(b"keep")
    (data_dir / "expenses").symlink_to(outside, target_is_directory=True)

    lines = await reset(clean_pool, data_dir, _FakeDrive(), apply=True)

    assert (outside / "captured" / "keep.pdf").exists()
    assert not any("captured" in line for line in lines)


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


class _BrokenDrive:
    """A drive whose delete fails in a way the reset does not expect."""

    async def delete(self, path: str) -> None:
        """Raise an error outside the drive's own."""
        raise RuntimeError("boom")


async def _clear_replies(pool: Pool) -> None:
    """Delete the outbox rows queued for the asker."""
    async with pool.connection() as conn, conn.transaction():
        await conn.execute('DELETE FROM outbox WHERE "to" = %s', (ASKER.profile_id,))


@pytest_asyncio.fixture(loop_scope="session")
async def asker_pool(clean_pool: Pool) -> AsyncIterator[Pool]:
    """Yield the clean pool with no outbox row for the asker before and after the test."""
    await _clear_replies(clean_pool)
    yield clean_pool
    await _clear_replies(clean_pool)


async def _replies(pool: Pool) -> list[str]:
    """Return the texts queued for the asker, oldest first."""
    async with pool.connection() as conn:
        cur = await conn.execute(
            "SELECT channel, payload_json->>'text' FROM outbox WHERE \"to\" = %s ORDER BY id",
            (ASKER.profile_id,),
        )
        rows = await cur.fetchall()
    assert {channel for channel, _ in rows} <= {ASKER.channel}
    return [str(text) for _, text in rows]


def _background(pool: Pool, data_dir: Path, drive: Drive | None) -> BackgroundReset:
    """Build a background reset over ``pool`` with the real outbox function."""
    return BackgroundReset(pool, data_dir, drive, queue_message)


async def test_background_start_wipes_the_rows_and_queues_done(asker_pool: Pool, tmp_path: Path) -> None:
    """D229: start then waiting wipes the rows and queues RESET_DONE for the addressee."""
    await _seed(asker_pool)
    drive = _FakeDrive()
    background = _background(asker_pool, tmp_path, drive)
    background.start(ASKER)
    await background.wait()
    assert await _invoice_count(asker_pool) == 0
    assert drive.deleted == [FOLDER_A, FOLDER_B]
    assert await _replies(asker_pool) == [RESET_DONE.format(count=2)]


async def test_background_logs_its_start_and_its_counts(
    asker_pool: Pool, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """D229: a reset logs that it started and, when it ends, how much it removed, with no names."""
    await _seed(asker_pool)
    background = _background(asker_pool, tmp_path, _FakeDrive())
    with caplog.at_level(logging.INFO, logger="invoicebot.ops.reset"):
        background.start(ASKER)
        await background.wait()
    started = [r for r in caplog.records if r.getMessage() == "reset started"]
    [ended] = [r for r in caplog.records if r.getMessage() == "reset ended"]
    assert [r.__dict__["profile_id"] for r in started] == [ASKER.profile_id]
    assert (ended.__dict__["invoices"], ended.__dict__["drive_folders"], ended.__dict__["drive_failed"]) == (
        2,
        2,
        0,
    )
    assert ended.__dict__["profile_id"] == ASKER.profile_id


async def test_background_with_a_leased_job_logs_that_it_was_refused(
    asker_pool: Pool, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """D229: a reset that finds another running says so in the log and never logs an end."""
    await _seed(asker_pool, leased=True)
    background = _background(asker_pool, tmp_path, _FakeDrive())
    with caplog.at_level(logging.INFO, logger="invoicebot.ops.reset"):
        background.start(ASKER)
        await background.wait()
    messages = [r.getMessage() for r in caplog.records if r.name == "invoicebot.ops.reset"]
    assert messages == ["reset started", "reset refused: another one runs"]


async def test_background_with_a_leased_job_queues_busy(asker_pool: Pool, tmp_path: Path) -> None:
    """D229: a leased job makes the background reset queue RESET_BUSY and remove nothing."""
    await _seed(asker_pool, leased=True)
    drive = _FakeDrive()
    background = _background(asker_pool, tmp_path, drive)
    background.start(ASKER)
    await background.wait()
    assert await _invoice_count(asker_pool) == 2
    assert drive.deleted == []
    assert await _replies(asker_pool) == [RESET_BUSY]


async def test_background_with_a_failing_folder_queues_partial(asker_pool: Pool, tmp_path: Path) -> None:
    """D229: a folder that failed to delete is listed in the RESET_PARTIAL answer."""
    await _seed(asker_pool)
    background = _background(asker_pool, tmp_path, _FakeDrive(failing=FOLDER_B))
    background.start(ASKER)
    await background.wait()
    assert await _invoice_count(asker_pool) == 0
    assert await _replies(asker_pool) == [RESET_PARTIAL.format(failed=FOLDER_B)]


async def test_background_without_a_drive_queues_partial_with_every_folder(
    asker_pool: Pool, tmp_path: Path
) -> None:
    """D229: with no drive the folders stay, so RESET_PARTIAL lists them all, comma-separated."""
    await _seed(asker_pool)
    background = _background(asker_pool, tmp_path, None)
    background.start(ASKER)
    await background.wait()
    assert await _replies(asker_pool) == [RESET_PARTIAL.format(failed=f"{FOLDER_A}, {FOLDER_B}")]


async def test_background_second_start_while_running_returns_false(asker_pool: Pool, tmp_path: Path) -> None:
    """D229: a second start while the first runs returns False and queues nothing; the reset runs once."""
    await _seed(asker_pool)
    drive = _FakeDrive()
    background = _background(asker_pool, tmp_path, drive)
    assert background.start(ASKER) is True
    assert background.start(ASKER) is False
    await background.wait()
    assert drive.deleted == [FOLDER_A, FOLDER_B]
    assert await _replies(asker_pool) == [RESET_DONE.format(count=2)]
    assert background.start(ASKER) is True
    await background.wait()
    assert await _replies(asker_pool) == [RESET_DONE.format(count=2), RESET_DONE.format(count=0)]


async def test_background_partial_lists_at_most_ten_folders_then_counts_the_rest(
    asker_pool: Pool, tmp_path: Path
) -> None:
    """D229: with 12 failed folders RESET_PARTIAL lists the first 10 and ends with "y 2 más"."""
    await _seed_folders(asker_pool, MANY_FOLDERS)
    background = _background(asker_pool, tmp_path, None)
    background.start(ASKER)
    await background.wait()
    [text] = await _replies(asker_pool)
    listed = ", ".join(MANY_FOLDERS[:MAX_PARTIAL_FOLDERS])
    assert text == RESET_PARTIAL.format(failed=listed) + RESET_PARTIAL_MORE.format(more=2)
    assert text.endswith(" y 2 más")
    assert MANY_FOLDERS[-1] not in text


async def test_background_unexpected_error_queues_unavailable(asker_pool: Pool, tmp_path: Path) -> None:
    """D229: an error the reset does not expect is answered RESET_UNAVAILABLE."""
    await _seed(asker_pool)
    background = _background(asker_pool, tmp_path, _BrokenDrive())
    background.start(ASKER)
    await background.wait()
    assert await _replies(asker_pool) == [RESET_UNAVAILABLE]


class _LeakyDrive:
    """A drive whose unexpected error text carries a phone number."""

    async def delete(self, path: str) -> None:
        """Raise an error outside the drive's own."""
        raise RuntimeError("sin acceso para +51999888777")


async def test_background_unexpected_error_logs_no_error_text(
    asker_pool: Pool, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """R-9.12: the log line for a failed reset names the error class, not its text."""
    await _seed(asker_pool)
    background = _background(asker_pool, tmp_path, _LeakyDrive())
    with caplog.at_level(logging.ERROR, logger="invoicebot.ops.reset"):
        background.start(ASKER)
        await background.wait()
    assert "RuntimeError" in caplog.text
    assert "+51999888777" not in caplog.text


async def test_background_answer_that_cannot_be_queued_logs_no_error_text(
    asker_pool: Pool, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """R-9.12: the log line for an answer that failed to queue names the error class, not its text."""

    async def leaky_queue(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("sin cola para +51999888777")

    await _seed(asker_pool)
    background = BackgroundReset(asker_pool, tmp_path, None, leaky_queue)
    with caplog.at_level(logging.ERROR, logger="invoicebot.ops.reset"):
        background.start(ASKER)
        await background.wait()
        await asyncio.sleep(0)
    assert "RuntimeError" in caplog.text
    assert "+51999888777" not in caplog.text


async def test_background_preview_counts_the_invoices(asker_pool: Pool, tmp_path: Path) -> None:
    """D229: preview returns the invoice count and changes nothing."""
    await _seed(asker_pool)
    background = _background(asker_pool, tmp_path, _FakeDrive())
    assert await background.preview() == 2
    assert await _invoice_count(asker_pool) == 2
