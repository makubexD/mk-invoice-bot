"""Integration tests for the daily housekeeping task (R-9.7, S12.4)."""

import asyncio
import json
import os
import re
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from invoicebot.channels.base import SAMPLES_DIRECTORY
from invoicebot.fetchers.perunio import PAID_DIRECTORY
from invoicebot.ops.housekeeping import housekeep
from invoicebot.pipeline.review import RULE_REVIEW
from invoicebot.states import BATCHED, CANCELLED, DONE, FAILED, FETCHING_DOCS, WAITING_CAPTCHA

pytestmark = pytest.mark.asyncio(loop_scope="session")

#: An invoice id no identity sequence has reached in the test database.
UNKNOWN_ID = 1_999_999_999
#: A lease that ended an hour ago, and one that ends in an hour.
EXPIRED_LEASE_S = -3600
LIVE_LEASE_S = 3600
#: The chat-documents retention the tests pass in (D206).
RETENTION_DAYS = 30
#: The flows whose invoices can be resent (R-7.8).
RESEND_FLOWS = frozenset({"folder-flow"})


async def _insert_invoice(conn: AsyncConnection[Any], state: str) -> int:
    """Insert an invoice in ``state`` and return its id."""
    cur = await conn.execute(
        "INSERT INTO invoices (profile_id, origin_channel, state) VALUES (%s, 'whatsapp', %s) RETURNING id",
        (f"profile-{uuid4().hex}", state),
    )
    row = await cur.fetchone()
    assert row is not None
    return int(row[0])


async def _insert_job(conn: AsyncConnection[Any], invoice_id: int, lease_s: int) -> int:
    """Insert a job for ``invoice_id`` whose lease ends ``lease_s`` from now, and return its id."""
    cur = await conn.execute(
        """
        INSERT INTO jobs (invoice_id, step, lease_until)
        VALUES (%s, 'fetch', now() + make_interval(secs => %s))
        RETURNING id
        """,
        (invoice_id, lease_s),
    )
    row = await cur.fetchone()
    assert row is not None
    return int(row[0])


async def _job_exists(conn: AsyncConnection[Any], job_id: int) -> bool:
    """Report whether the jobs table still has ``job_id``."""
    cur = await conn.execute("SELECT 1 FROM jobs WHERE id = %s", (job_id,))
    return await cur.fetchone() is not None


async def _delete_invoices(pool: AsyncConnectionPool[AsyncConnection[Any]], invoice_ids: list[int]) -> None:
    """Delete the jobs and invoices this file created."""
    async with pool.connection() as conn, conn.transaction():
        await conn.execute("DELETE FROM jobs WHERE invoice_id = ANY(%s)", (invoice_ids,))
        await conn.execute("DELETE FROM files WHERE invoice_id = ANY(%s)", (invoice_ids,))
        await conn.execute("DELETE FROM invoices WHERE id = ANY(%s)", (invoice_ids,))


async def test_housekeep_holds_an_invoice_that_leaves_failed(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-9.7 housekeeping waits for an uncommitted state change, then removes the folder.

    A FAILED invoice retried into FETCHING keeps its tmp folder while that change
    is uncommitted; once the change rolls back, the folder goes.
    """
    async with db_pool.connection() as conn, conn.transaction():
        invoice_id = await _insert_invoice(conn, FAILED)
    tmp = tmp_path / "tmp"
    folder = tmp / str(invoice_id)
    folder.mkdir(parents=True)
    blocker = await db_pool.getconn()
    try:
        async with blocker.transaction(force_rollback=True):
            await blocker.execute("UPDATE invoices SET state = %s WHERE id = %s", (FETCHING_DOCS, invoice_id))
            with pytest.raises(TimeoutError):
                async with asyncio.timeout(1):
                    await housekeep(db_pool, tmp_path, RETENTION_DAYS, RESEND_FLOWS)
            assert folder.is_dir()
    finally:
        await blocker.rollback()
        await db_pool.putconn(blocker)
    try:
        await housekeep(db_pool, tmp_path, RETENTION_DAYS, RESEND_FLOWS)

        assert not folder.exists()
    finally:
        await _delete_invoices(db_pool, [invoice_id])


async def test_housekeep_removes_tmp_folders_of_terminal_and_unknown_invoices(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-9.7 a DONE invoice's tmp folder goes, an active one stays.

    An unknown invoice id's folder goes too, and a non-digit name stays.
    """
    async with db_pool.connection() as conn, conn.transaction():
        done_id = await _insert_invoice(conn, DONE)
        active_id = await _insert_invoice(conn, FETCHING_DOCS)
    tmp = tmp_path / "tmp"
    done_dir = tmp / str(done_id)
    active_dir = tmp / str(active_id)
    unknown_dir = tmp / str(UNKNOWN_ID)
    other_dir = tmp / "not-an-invoice"
    for folder in (done_dir, active_dir, unknown_dir, other_dir):
        folder.mkdir(parents=True)
    try:
        await housekeep(db_pool, tmp_path, RETENTION_DAYS, RESEND_FLOWS)

        assert not done_dir.exists()
        assert active_dir.is_dir()
        assert not unknown_dir.exists()
        assert other_dir.is_dir()
    finally:
        await _delete_invoices(db_pool, [done_id, active_id])


async def test_housekeep_keeps_the_folders_of_a_failed_key_invoice(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """E-D075: a FAILED key invoice keeps its paid PDF; DONE, CANCELLED and other FAILED ones do not."""
    clave = json.dumps({"clave": {"ruc": "20000000001"}})
    async with db_pool.connection() as conn, conn.transaction():
        kept_id = await _insert_invoice(conn, FAILED)
        done_id = await _insert_invoice(conn, DONE)
        cancelled_id = await _insert_invoice(conn, CANCELLED)
        plain_id = await _insert_invoice(conn, FAILED)
        await conn.execute(
            "UPDATE invoices SET flow_data_json = %s::jsonb WHERE id = ANY(%s)",
            (clave, [kept_id, done_id, cancelled_id]),
        )
    paid = tmp_path / "tmp" / str(kept_id) / "perunio-paid" / "paid.pdf"
    typed = tmp_path / "tmp" / str(kept_id) / "clave" / "typed.pdf"
    for file in (paid, typed):
        file.parent.mkdir(parents=True)
        file.write_bytes(b"%PDF-")
    gone = [tmp_path / "tmp" / str(invoice_id) for invoice_id in (done_id, cancelled_id, plain_id)]
    for folder in gone:
        folder.mkdir()
    try:
        await housekeep(db_pool, tmp_path, RETENTION_DAYS, RESEND_FLOWS)

        assert paid.is_file()
        assert typed.is_file()
        assert [folder for folder in gone if folder.exists()] == []
    finally:
        await _delete_invoices(db_pool, [kept_id, done_id, cancelled_id, plain_id])


async def test_housekeep_removes_the_captcha_folder_of_a_cancelled_invoice(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D209, D228: a CANCELLED invoice's captchas folder goes; one still WAITING_CAPTCHA stays."""
    async with db_pool.connection() as conn, conn.transaction():
        cancelled_id = await _insert_invoice(conn, CANCELLED)
        waiting_id = await _insert_invoice(conn, WAITING_CAPTCHA)
    cancelled_dir = tmp_path / "captchas" / str(cancelled_id)
    waiting_dir = tmp_path / "captchas" / str(waiting_id)
    for folder in (cancelled_dir, waiting_dir):
        folder.mkdir(parents=True)
        (folder / "ask.png").write_bytes(b"x")
    try:
        await housekeep(db_pool, tmp_path, RETENTION_DAYS, RESEND_FLOWS)

        assert not cancelled_dir.exists()
        assert (waiting_dir / "ask.png").is_file()
    finally:
        await _delete_invoices(db_pool, [cancelled_id, waiting_id])


async def test_housekeep_does_not_wait_for_a_running_invoice(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-9.7: a running invoice's locked row does not hold housekeeping; a DONE folder still goes."""
    async with db_pool.connection() as conn, conn.transaction():
        done_id = await _insert_invoice(conn, DONE)
        active_id = await _insert_invoice(conn, FETCHING_DOCS)
    tmp = tmp_path / "tmp"
    done_dir = tmp / str(done_id)
    active_dir = tmp / str(active_id)
    for folder in (done_dir, active_dir):
        folder.mkdir(parents=True)
    blocker = await db_pool.getconn()
    try:
        async with blocker.transaction(force_rollback=True):
            await blocker.execute("SELECT 1 FROM invoices WHERE id = %s FOR UPDATE", (active_id,))
            async with asyncio.timeout(5):
                await housekeep(db_pool, tmp_path, RETENTION_DAYS, RESEND_FLOWS)

            assert not done_dir.exists()
            assert active_dir.is_dir()
    finally:
        await blocker.rollback()
        await db_pool.putconn(blocker)
        await _delete_invoices(db_pool, [done_id, active_id])


@pytest.mark.parametrize("name", ["\u00b2", "9" * 20, f"9000000000000001-{'a' * 32}"])
async def test_housekeep_skips_a_name_that_is_not_an_invoice_id(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path, name: str
) -> None:
    """R-9.7: a non-ASCII digit, an id past bigint or a media download folder (D234) is left alone."""
    odd = tmp_path / "tmp" / name
    unknown_dir = tmp_path / "tmp" / str(UNKNOWN_ID)
    for folder in (odd, unknown_dir):
        folder.mkdir(parents=True)

    await housekeep(db_pool, tmp_path, RETENTION_DAYS, RESEND_FLOWS)

    assert odd.is_dir()
    assert not unknown_dir.exists()


async def test_housekeep_skips_a_folder_it_cannot_remove(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-9.7: a folder whose removal fails is kept, and the next stale folder still goes."""
    tmp = tmp_path / "tmp"
    stuck = tmp / str(UNKNOWN_ID)
    locked = stuck / "locked"
    locked.mkdir(parents=True)
    (locked / "file").write_text("x", encoding="utf-8")
    locked.chmod(0o500)
    other = tmp / str(UNKNOWN_ID + 1)
    other.mkdir()
    try:
        await housekeep(db_pool, tmp_path, RETENTION_DAYS, RESEND_FLOWS)

        assert stuck.is_dir()
        assert not other.exists()
    finally:
        locked.chmod(0o700)


async def test_housekeep_skips_a_symlink_named_like_an_invoice(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-9.7: a digit-named symlink in tmp is left alone and its target is untouched."""
    target = tmp_path / "outside"
    target.mkdir()
    (target / "keep.txt").write_text("keep", encoding="utf-8")
    tmp = tmp_path / "tmp"
    tmp.mkdir()
    link = tmp / str(UNKNOWN_ID)
    link.symlink_to(target, target_is_directory=True)

    await housekeep(db_pool, tmp_path, RETENTION_DAYS, RESEND_FLOWS)

    assert link.is_symlink()
    assert (target / "keep.txt").is_file()


async def test_housekeep_deletes_expired_jobs_of_terminal_invoices_only(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """S12.4 a CANCELLED invoice's expired-lease job goes; a live lease and an active invoice stay."""
    async with db_pool.connection() as conn, conn.transaction():
        cancelled_id = await _insert_invoice(conn, CANCELLED)
        active_id = await _insert_invoice(conn, FETCHING_DOCS)
        expired_job = await _insert_job(conn, cancelled_id, EXPIRED_LEASE_S)
        live_job = await _insert_job(conn, cancelled_id, LIVE_LEASE_S)
        active_job = await _insert_job(conn, active_id, EXPIRED_LEASE_S)
    try:
        await housekeep(db_pool, tmp_path, RETENTION_DAYS, RESEND_FLOWS)

        async with db_pool.connection() as conn:
            assert not await _job_exists(conn, expired_job)
            assert await _job_exists(conn, live_job)
            assert await _job_exists(conn, active_job)
    finally:
        await _delete_invoices(db_pool, [cancelled_id, active_id])


async def _mail_case(
    pool: AsyncConnectionPool[AsyncConnection[Any]], state: str, *, pending_review: bool = False
) -> int:
    """Insert an invoice in ``state`` (with a pending review document row on request) and return its id."""
    async with pool.connection() as conn, conn.transaction():
        invoice_id = await _insert_invoice(conn, state)
        if pending_review:
            await conn.execute(
                """
                INSERT INTO outbox (channel, "to", invoice_id, payload_json, state)
                VALUES ('console', 'x', %s, %s::jsonb, 'pending')
                """,
                (invoice_id, json.dumps({"document": "a.pdf", "rule_id": RULE_REVIEW})),
            )
    return invoice_id


async def _cleanup_mail(pool: AsyncConnectionPool[AsyncConnection[Any]], invoice_id: int) -> None:
    """Delete the outbox rows and the invoice a mail test created."""
    async with pool.connection() as conn, conn.transaction():
        await conn.execute("DELETE FROM outbox WHERE invoice_id = %s", (invoice_id,))
    await _delete_invoices(pool, [invoice_id])


@pytest.mark.parametrize(
    ("state", "pending_review", "kept"),
    [(DONE, False, False), (BATCHED, False, True), (DONE, True, True)],
)
async def test_housekeep_mail_dir_follows_state_and_pending_review(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
    tmp_path: Path,
    state: str,
    pending_review: bool,
    kept: bool,
) -> None:
    """R-9.7, D195: a mail dir goes when terminal, stays when held or a review document waits."""
    invoice_id = await _mail_case(db_pool, state, pending_review=pending_review)
    folder = tmp_path / "mail" / str(invoice_id)
    folder.mkdir(parents=True)
    try:
        await housekeep(db_pool, tmp_path, RETENTION_DAYS, RESEND_FLOWS)

        assert folder.exists() is kept
    finally:
        await _cleanup_mail(db_pool, invoice_id)


async def test_housekeep_leaves_a_mail_eml_draft_file(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-9.7, D195: the dry-run ``mail/<id>.eml`` of a DONE invoice is a file and stays."""
    invoice_id = await _mail_case(db_pool, DONE)
    draft = tmp_path / "mail" / f"{invoice_id}.eml"
    draft.parent.mkdir(parents=True)
    draft.write_text("draft")
    try:
        await housekeep(db_pool, tmp_path, RETENTION_DAYS, RESEND_FLOWS)

        assert draft.is_file()
    finally:
        await _cleanup_mail(db_pool, invoice_id)


async def test_housekeep_removes_the_mail_dir_of_an_unknown_invoice(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-9.7, D195: a mail dir named for an invoice no row has is removed."""
    folder = tmp_path / "mail" / str(UNKNOWN_ID)
    folder.mkdir(parents=True)

    await housekeep(db_pool, tmp_path, RETENTION_DAYS, RESEND_FLOWS)

    assert not folder.exists()


async def _docs_folder_of(
    pool: AsyncConnectionPool[AsyncConnection[Any]], root: Path, state: str, age_days: int
) -> tuple[int, Path]:
    """Insert an invoice in ``state`` last changed ``age_days`` ago and make its docs folder."""
    async with pool.connection() as conn, conn.transaction():
        invoice_id = await _insert_invoice(conn, state)
        await conn.execute(
            "UPDATE invoices SET updated_at = now() - make_interval(days => %s) WHERE id = %s",
            (age_days, invoice_id),
        )
    folder = root / "docs" / str(invoice_id)
    folder.mkdir(parents=True)
    (folder / "factura.pdf").write_bytes(b"%PDF")
    return invoice_id, folder


@pytest.mark.parametrize(
    ("state", "age_days", "removed"),
    [(DONE, 31, True), (DONE, 1, False), (FETCHING_DOCS, 31, False)],
    ids=["old-terminal", "recent-terminal", "non-terminal"],
)
async def test_housekeep_docs_folder_follows_the_retention(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
    tmp_path: Path,
    state: str,
    age_days: int,
    removed: bool,
) -> None:
    """D206: a terminal invoice's docs folder goes once past retention; others stay."""
    invoice_id, folder = await _docs_folder_of(db_pool, tmp_path, state, age_days)
    try:
        await housekeep(db_pool, tmp_path, RETENTION_DAYS, RESEND_FLOWS)

        assert folder.exists() is not removed
    finally:
        await _delete_invoices(db_pool, [invoice_id])


async def test_housekeep_removes_a_docs_folder_with_no_invoice(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D206: a docs folder whose invoice no longer exists is removed whatever its age."""
    folder = tmp_path / "docs" / str(UNKNOWN_ID)
    folder.mkdir(parents=True)

    await housekeep(db_pool, tmp_path, RETENTION_DAYS, RESEND_FLOWS)

    assert not folder.exists()


async def test_housekeep_keeps_a_docs_folder_while_its_documents_wait_to_send(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D206, BR-D24: an old terminal invoice's docs folder stays while a BR-D24 document row is pending."""
    invoice_id, folder = await _docs_folder_of(db_pool, tmp_path, DONE, 31)
    async with db_pool.connection() as conn, conn.transaction():
        await conn.execute(
            """
            INSERT INTO outbox (channel, "to", invoice_id, payload_json, state)
            VALUES ('console', 'x', %s, %s::jsonb, 'pending')
            """,
            (invoice_id, json.dumps({"document": "factura.pdf", "rule_id": "BR-D24"})),
        )
    try:
        await housekeep(db_pool, tmp_path, RETENTION_DAYS, RESEND_FLOWS)

        assert folder.exists()
    finally:
        await _cleanup_mail(db_pool, invoice_id)


@pytest.mark.parametrize(
    ("state", "flow", "key", "kept"),
    [
        (DONE, "folder-flow", True, True),
        (DONE, "drive-flow", True, False),
        (CANCELLED, "folder-flow", True, False),
        (DONE, "folder-flow", False, False),
    ],
    ids=["folder-flow", "other-flow", "cancelled", "key-released"],
)
async def test_housekeep_keeps_only_what_a_resend_reads(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
    tmp_path: Path,
    state: str,
    flow: str,
    key: bool,
    kept: bool,
) -> None:
    """R-7.8, R-9.7: only a resendable invoice keeps its PDF and XML; the rest of its folder goes."""
    folder_files: list[Path] = []
    async with db_pool.connection() as conn, conn.transaction():
        invoice_id = await _insert_invoice(conn, state)
        await conn.execute(
            "UPDATE invoices SET flow_id = %s, natural_key = %s WHERE id = %s",
            (flow, f"key-{uuid4().hex}" if key else None, invoice_id),
        )
        folder = tmp_path / "tmp" / str(invoice_id)
        (folder / "run").mkdir(parents=True)
        (folder / "photo.jpg").write_bytes(b"photo")
        (folder / "run" / "other.bin").write_bytes(b"scratch")
        for kind, path in (("pdf", folder / "run" / "f.pdf"), ("xml", folder / "f.xml")):
            path.write_bytes(kind.encode())
            folder_files.append(path)
            await conn.execute(
                "INSERT INTO files (invoice_id, kind, local_path, sha256, size) VALUES (%s, %s, %s, 'x', 3)",
                (invoice_id, kind, str(path)),
            )
    try:
        await housekeep(db_pool, tmp_path, RETENTION_DAYS, RESEND_FLOWS)

        left = sorted(p for p in folder.rglob("*") if p.is_file())
        assert left == (sorted(folder_files) if kept else [])
        assert folder.exists() is kept
    finally:
        await _delete_invoices(db_pool, [invoice_id])


@pytest.mark.parametrize(
    ("state", "age_days", "subfolder", "removed"),
    [
        (CANCELLED, 1, "perunio-paid", False),
        (CANCELLED, 31, "perunio-paid", True),
        (CANCELLED, 1, "other", True),
        (DONE, 1, "perunio-paid", True),
        (FAILED, 1, "perunio-paid", False),
        (FAILED, 31, "perunio-paid", True),
        (FAILED, 1, "other", True),
    ],
    ids=[
        "cancelled-recent-paid",
        "cancelled-old-paid",
        "cancelled-unpaid",
        "done-paid",
        "failed-recent-paid",
        "failed-old-paid",
        "failed-unpaid",
    ],
)
async def test_housekeep_keeps_an_ended_invoices_paid_files_for_30_days(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
    tmp_path: Path,
    state: str,
    age_days: int,
    subfolder: str,
    removed: bool,
) -> None:
    """E-D077, E-D111: only a recently cancelled or failed invoice's tmp folder with paid files stays."""
    invoice_id, _docs = await _docs_folder_of(db_pool, tmp_path, state, age_days)
    folder = tmp_path / "tmp" / str(invoice_id)
    (folder / subfolder).mkdir(parents=True)
    try:
        await housekeep(db_pool, tmp_path, RETENTION_DAYS, RESEND_FLOWS)

        assert folder.exists() is not removed
    finally:
        await _delete_invoices(db_pool, [invoice_id])


@pytest.mark.parametrize("state", [CANCELLED, FAILED])
async def test_housekeep_keeps_only_the_paid_files_of_an_ended_invoice(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path, state: str
) -> None:
    """E-D110, E-D111: uploads, run folders and links go; the paid file stays as it was."""
    invoice_id, _docs = await _docs_folder_of(db_pool, tmp_path, state, 1)
    folder = tmp_path / "tmp" / str(invoice_id)
    kept = folder / PAID_DIRECTORY / "20000000001-01-F001-1" / "pdf"
    kept.parent.mkdir(parents=True)
    kept.write_bytes(b"%PDF-1.4 paid")
    (folder / "photo.jpg").write_bytes(b"upload")
    (folder / "1-ab").mkdir()
    (folder / "1-ab" / "copy.pdf").write_bytes(b"copy")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "file").write_bytes(b"untouched")
    (folder / "link").symlink_to(outside, target_is_directory=True)
    try:
        await housekeep(db_pool, tmp_path, RETENTION_DAYS, RESEND_FLOWS)

        assert [entry.name for entry in folder.iterdir()] == [PAID_DIRECTORY]
        assert kept.read_bytes() == b"%PDF-1.4 paid"
        assert (outside / "file").read_bytes() == b"untouched"
    finally:
        await _delete_invoices(db_pool, [invoice_id])


async def test_housekeep_counts_an_entry_it_cannot_remove(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """E-D110: one entry that cannot go is warned about, and the others still go."""
    invoice_id, _docs = await _docs_folder_of(db_pool, tmp_path, CANCELLED, 1)
    folder = tmp_path / "tmp" / str(invoice_id)
    (folder / PAID_DIRECTORY).mkdir(parents=True)
    (folder / "photo.jpg").write_bytes(b"upload")
    locked = folder / "locked"
    locked.mkdir()
    (locked / "file").write_bytes(b"stuck")
    locked.chmod(0o500)
    try:
        await housekeep(db_pool, tmp_path, RETENTION_DAYS, RESEND_FLOWS)

        assert sorted(entry.name for entry in folder.iterdir()) == ["locked", PAID_DIRECTORY]
        [record] = [r for r in caplog.records if r.message == "folders not removed"]
        assert record.__dict__["dirs"] == 1
        assert record.__dict__["error_type"] == "PermissionError"
        assert re.search(r"\w+\.py:\d+", record.__dict__["where"])
        assert "locked" not in caplog.text
    finally:
        locked.chmod(0o700)
        await _delete_invoices(db_pool, [invoice_id])


async def test_housekeep_removes_only_old_samples(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-E49: a sample older than two days goes; a new one may still be waiting to send."""
    folder = tmp_path / SAMPLES_DIRECTORY
    folder.mkdir()
    old, new = folder / "old.pdf", folder / "new.pdf"
    old.write_bytes(b"x")
    new.write_bytes(b"x")
    three_days_ago = old.stat().st_mtime - 3 * 24 * 3600
    os.utime(old, (three_days_ago, three_days_ago))

    await housekeep(db_pool, tmp_path, RETENTION_DAYS, RESEND_FLOWS)

    assert [path.name for path in folder.iterdir()] == ["new.pdf"]


async def test_housekeep_samples_survive_a_file_that_cannot_be_removed(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """R-E49: a sample that cannot be removed is counted and logged; housekeeping goes on."""
    folder = tmp_path / SAMPLES_DIRECTORY
    stuck = folder / "stuck"
    stuck.mkdir(parents=True)
    (stuck / "file").write_bytes(b"x")
    old = folder / "old.pdf"
    old.write_bytes(b"x")
    three_days_ago = old.stat().st_mtime - 3 * 24 * 3600
    for path in (stuck, old):
        os.utime(path, (three_days_ago, three_days_ago))

    await housekeep(db_pool, tmp_path, RETENTION_DAYS, RESEND_FLOWS)

    assert sorted(path.name for path in folder.iterdir()) == ["stuck"]
    [record] = [r for r in caplog.records if r.message == "folders not removed"]
    assert record.__dict__["dirs"] == 1
    assert record.__dict__["error_type"] in {"PermissionError", "IsADirectoryError", "OSError"}
    assert re.search(r"\w+\.py:\d+", record.__dict__["where"])
