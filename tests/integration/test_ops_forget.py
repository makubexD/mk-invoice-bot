"""Integration tests for the forget operation (D196)."""

from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from psycopg import AsyncConnection
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

from invoicebot.channels.base import InboundMessage
from invoicebot.channels.buttons import button_id
from invoicebot.ops.forget import HELD_LINE, ForgetRefused, ForgetRequest, forget
from invoicebot.pipeline.actions import SEND_ACTION, handle_press
from invoicebot.pipeline.edits import answer_field
from invoicebot.sinks.onedrive import GraphError
from invoicebot.store.invoices import pending_row, set_pending_row

pytestmark = pytest.mark.asyncio(loop_scope="session")

FOLDER = "/Reembolsos/2026-11/F014-15828"
UNKNOWN_ID = 1_999_999_998


class FakeDrive:
    """A drive that records deletes and can fail them."""

    def __init__(self, error: Exception | None = None) -> None:
        self.deleted: list[str] = []
        self._error = error

    async def delete(self, path: str) -> None:
        """Record the path, or raise the configured error."""
        if self._error is not None:
            raise self._error
        self.deleted.append(path)


async def _seed(
    pool: AsyncConnectionPool[AsyncConnection[Any]],
    data_dir: Path,
    *,
    state: str = "DONE",
    folder: str | None = FOLDER,
    local_path: str | None = None,
    batch_state: str | None = None,
) -> tuple[int, str, list[Path]]:
    """Insert an invoice with a key, a file row and host files; return its id, key and files.

    ``batch_state`` also inserts a batch in that state and puts the invoice on it.
    """
    key = f"20000000001-F014-{uuid4().hex}"
    async with pool.connection() as conn:
        batch_id = None
        if batch_state is not None:
            cur = await conn.execute(
                "INSERT INTO batches (flow_id, state) VALUES ('work_microsoft', %s) RETURNING id",
                (batch_state,),
            )
            batch_row = await cur.fetchone()
            assert batch_row is not None
            batch_id = int(batch_row[0])
        cur = await conn.execute(
            """
            INSERT INTO invoices (profile_id, origin_channel, state, flow_id, serie, numero, natural_key,
                                  flow_data_json, batch_id)
            VALUES (%s, 'whatsapp', %s, 'work_microsoft', 'F014', '15828', %s, %s, %s)
            RETURNING id
            """,
            (
                f"profile-{uuid4().hex}",
                state,
                key,
                Jsonb({"folder_path": folder} if folder else {}),
                batch_id,
            ),
        )
        row = await cur.fetchone()
        assert row is not None
        invoice_id = int(row[0])
        photo = local_path or f"tmp/{invoice_id}/photo.jpg"
        await conn.execute(
            "INSERT INTO files (invoice_id, kind, local_path, sha256, size) "
            "VALUES (%s, 'photo', %s, 'ab', 1)",
            (invoice_id, photo),
        )
    files = [
        data_dir / "tmp" / str(invoice_id) / "photo.jpg",
        data_dir / "captchas" / str(invoice_id) / "ask.png",
        data_dir / "mail" / str(invoice_id) / "review.pdf",
        data_dir / "mail" / f"{invoice_id}.eml",
        data_dir / "docs" / str(invoice_id) / "a.pdf",
    ]
    for path in files:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x")
    return invoice_id, key, files


async def _row(pool: AsyncConnectionPool[AsyncConnection[Any]], invoice_id: int) -> tuple[Any, ...] | None:
    """Return the invoice's ``(natural_key, files count)`` or ``None`` when the invoice is gone."""
    async with pool.connection() as conn:
        cur = await conn.execute(
            "SELECT natural_key, (SELECT count(*) FROM files WHERE invoice_id = i.id) "
            "FROM invoices i WHERE id = %s",
            (invoice_id,),
        )
        return await cur.fetchone()


async def test_dry_run_changes_nothing(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D196: a dry run reports the plan, deletes nothing and keeps the row, key and files."""
    invoice_id, key, files = await _seed(db_pool, tmp_path)
    drive = FakeDrive()
    lines = await forget(db_pool, tmp_path, drive, ForgetRequest(invoice_id, True, True, False))
    assert lines[0] == f"invoice {invoice_id} (F014-15828, DONE, flow work_microsoft)"
    assert f"drive: would delete {FOLDER}" in lines
    assert "files: would remove 5" in lines
    assert "database: would purge" in lines
    assert lines[-1] == "dry run: nothing changed"
    assert drive.deleted == []
    assert await _row(db_pool, invoice_id) == (key, 1)
    assert all(p.exists() for p in files)


async def test_apply_without_flags_releases_key(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D196: apply alone releases the key and keeps the row, the folder and the files."""
    invoice_id, _, files = await _seed(db_pool, tmp_path)
    drive = FakeDrive()
    lines = await forget(db_pool, tmp_path, drive, ForgetRequest(invoice_id, False, False, True))
    assert lines[1:] == ["drive: kept", "files: kept", "database: key released"]
    assert drive.deleted == []
    assert await _row(db_pool, invoice_id) == (None, 1)
    assert all(p.exists() for p in files)


async def test_apply_drive_deletes_folder_once(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D196: apply with drive deletes the folder once and releases the key."""
    invoice_id, _, files = await _seed(db_pool, tmp_path)
    drive = FakeDrive()
    lines = await forget(db_pool, tmp_path, drive, ForgetRequest(invoice_id, True, False, True))
    assert drive.deleted == [FOLDER]
    assert f"drive: deleted {FOLDER}" in lines
    assert lines[-1] == "database: key released"
    assert await _row(db_pool, invoice_id) == (None, 1)
    assert all(p.exists() for p in files)


async def test_apply_drive_purge_removes_everything(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D196, D206, D228: apply with drive and purge deletes the folder, host files, captchas, docs, rows."""
    invoice_id, _, files = await _seed(db_pool, tmp_path)
    drive = FakeDrive()
    lines = await forget(db_pool, tmp_path, drive, ForgetRequest(invoice_id, True, True, True))
    assert drive.deleted == [FOLDER]
    assert "files: removed 5" in lines
    assert lines[-1] == "database: purged (files 1, invoices 1)"
    assert await _row(db_pool, invoice_id) is None
    assert not any(p.exists() for p in files)


async def test_non_terminal_invoice_is_refused(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D196: an unfinished invoice is refused, naming /cancelar, and nothing changes."""
    invoice_id, key, files = await _seed(db_pool, tmp_path, state="CONFIRMING")
    drive = FakeDrive()
    with pytest.raises(ForgetRefused, match="/cancelar"):
        await forget(db_pool, tmp_path, drive, ForgetRequest(invoice_id, True, True, True))
    assert drive.deleted == []
    assert await _row(db_pool, invoice_id) == (key, 1)
    assert all(p.exists() for p in files)


async def test_missing_invoice_is_refused(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D196: an unknown invoice id is refused."""
    with pytest.raises(ForgetRefused, match="does not exist"):
        await forget(db_pool, tmp_path, None, ForgetRequest(UNKNOWN_ID, False, False, True))


@pytest.mark.parametrize("case", ["no_drive", "no_folder"])
async def test_drive_flag_without_drive_or_folder_is_refused(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path, case: str
) -> None:
    """D196: --drive with no drive, or with no folder_path, is refused before any change."""
    invoice_id, key, files = await _seed(db_pool, tmp_path, folder=None if case == "no_folder" else FOLDER)
    drive = None if case == "no_drive" else FakeDrive()
    with pytest.raises(ForgetRefused):
        await forget(db_pool, tmp_path, drive, ForgetRequest(invoice_id, True, True, True))
    assert await _row(db_pool, invoice_id) == (key, 1)
    assert all(p.exists() for p in files)


async def test_drive_failure_propagates_and_changes_nothing(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D196: a GraphError from the drive propagates; the row, key and files are unchanged."""
    invoice_id, key, files = await _seed(db_pool, tmp_path)
    with pytest.raises(GraphError):
        await forget(
            db_pool, tmp_path, FakeDrive(GraphError(500)), ForgetRequest(invoice_id, True, True, True)
        )
    assert await _row(db_pool, invoice_id) == (key, 1)
    assert all(p.exists() for p in files)


async def test_local_path_outside_data_dir_is_skipped(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D196: a files.local_path outside the data directory is not removed and the report says so."""
    data_dir = tmp_path / "data"
    outside = tmp_path / "outside.jpg"
    outside.write_bytes(b"x")
    invoice_id, _, _ = await _seed(db_pool, data_dir, local_path=str(outside))
    lines = await forget(db_pool, data_dir, None, ForgetRequest(invoice_id, False, True, True))
    assert outside.exists()
    assert f"files: skipped outside data dir: {outside}" in lines
    assert await _row(db_pool, invoice_id) is None


@pytest.mark.parametrize("case", ["root", "subdirectory"])
async def test_local_path_naming_a_directory_is_never_removed(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path, case: str
) -> None:
    """D196: a files.local_path equal to the data dir or naming a directory is skipped and survives."""
    data_dir = tmp_path / "data"
    tokens = data_dir / "tokens"
    tokens.mkdir(parents=True)
    (tokens / "secret").write_bytes(b"x")
    recorded = str(data_dir) if case == "root" else str(tokens)
    invoice_id, _, _ = await _seed(db_pool, data_dir, local_path=recorded)
    lines = await forget(db_pool, data_dir, None, ForgetRequest(invoice_id, False, True, True))
    assert (tokens / "secret").exists()
    assert data_dir.is_dir()
    assert any(line.startswith("files: skipped") and recorded in line for line in lines)
    assert await _row(db_pool, invoice_id) is None


async def test_state_change_after_the_drive_delete_is_refused_with_done_lines(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D196: an invoice leaving its terminal state during the drive delete is refused; done keeps the line."""
    invoice_id, key, files = await _seed(db_pool, tmp_path)

    class RacingDrive(FakeDrive):
        async def delete(self, path: str) -> None:
            """Delete, then move the invoice out of its terminal state."""
            await super().delete(path)
            async with db_pool.connection() as conn:
                await conn.execute("UPDATE invoices SET state = 'RECEIVED' WHERE id = %s", (invoice_id,))

    with pytest.raises(ForgetRefused, match="not finished") as refused:
        await forget(db_pool, tmp_path, RacingDrive(), ForgetRequest(invoice_id, True, True, True))
    assert refused.value.done == (f"drive: deleted {FOLDER}",)
    assert await _row(db_pool, invoice_id) == (key, 1)
    assert all(p.exists() for p in files)


async def test_purge_of_a_paid_invoice_is_refused_but_release_works(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D196: --purge on an invoice in a payment is refused and changes nothing; releasing its key works."""
    invoice_id, key, files = await _seed(db_pool, tmp_path)
    async with db_pool.connection() as conn:
        cur = await conn.execute(
            "INSERT INTO payments (flow_id, profile_id, paid_on, amount) "
            "VALUES ('work_microsoft', %s, '2026-11-01', 10) RETURNING id",
            (f"profile-{uuid4().hex}",),
        )
        row = await cur.fetchone()
        assert row is not None
        await conn.execute("UPDATE invoices SET payment_id = %s WHERE id = %s", (row[0], invoice_id))
    with pytest.raises(ForgetRefused, match="payment"):
        await forget(db_pool, tmp_path, None, ForgetRequest(invoice_id, False, True, True))
    assert await _row(db_pool, invoice_id) == (key, 1)
    assert all(p.exists() for p in files)
    await forget(db_pool, tmp_path, None, ForgetRequest(invoice_id, False, False, True))
    assert await _row(db_pool, invoice_id) == (None, 1)


async def _batch_count(pool: AsyncConnectionPool[AsyncConnection[Any]], invoice_id: int) -> int:
    """Return how many batches the invoice's ``batch_id`` still points at (0 once it is gone)."""
    async with pool.connection() as conn:
        cur = await conn.execute(
            "SELECT count(*) FROM batches WHERE id = (SELECT batch_id FROM invoices WHERE id = %s)",
            (invoice_id,),
        )
        row = await cur.fetchone()
        assert row is not None
        return int(row[0])


async def test_held_dry_run_reports_and_changes_nothing(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D204: a dry run on a held invoice says it will be cancelled and changes nothing."""
    invoice_id, key, _ = await _seed(db_pool, tmp_path, state="BATCHED", batch_state="review")
    lines = await forget(db_pool, tmp_path, None, ForgetRequest(invoice_id, False, False, False))
    assert HELD_LINE in lines
    assert lines[-1] == "dry run: nothing changed"
    assert await _row(db_pool, invoice_id) == (key, 1)
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT state FROM invoices WHERE id = %s", (invoice_id,))
        assert await cur.fetchone() == ("BATCHED",)


async def test_held_apply_cancels_and_releases_key(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D204: --yes on a held invoice sets it CANCELLED with BR-D23 and releases its key."""
    invoice_id, _, _ = await _seed(db_pool, tmp_path, state="BATCHED", batch_state="review")
    lines = await forget(db_pool, tmp_path, None, ForgetRequest(invoice_id, False, False, True))
    assert lines[-1] == "database: key released"
    assert await _row(db_pool, invoice_id) == (None, 1)
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT state, rule_id FROM invoices WHERE id = %s", (invoice_id,))
        assert await cur.fetchone() == ("CANCELLED", "BR-D23")


async def test_held_purge_removes_rows_and_unused_batch(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D204: --purge --yes on a held invoice deletes its rows and its now-unused batch."""
    invoice_id, _, files = await _seed(db_pool, tmp_path, state="BATCHED", batch_state="review")
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT batch_id FROM invoices WHERE id = %s", (invoice_id,))
        row = await cur.fetchone()
        assert row is not None
        batch_id = row[0]
    await forget(db_pool, tmp_path, None, ForgetRequest(invoice_id, False, True, True))
    assert await _row(db_pool, invoice_id) is None
    assert not any(p.exists() for p in files)
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT count(*) FROM batches WHERE id = %s", (batch_id,))
        assert await cur.fetchone() == (0,)


async def test_batched_on_prepared_batch_is_still_refused(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D204: a BATCHED invoice on a prepared batch is refused, as before, and nothing changes."""
    invoice_id, key, _ = await _seed(db_pool, tmp_path, state="BATCHED", batch_state="prepared")
    with pytest.raises(ForgetRefused, match="not held for review"):
        await forget(db_pool, tmp_path, None, ForgetRequest(invoice_id, False, False, True))
    assert await _row(db_pool, invoice_id) == (key, 1)
    assert await _batch_count(db_pool, invoice_id) == 1


async def test_held_race_to_delivering_is_refused_and_not_cancelled(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D204: a held invoice that [Enviar] moves to DELIVERING mid-delete is refused, not cancelled."""
    invoice_id, key, _ = await _seed(db_pool, tmp_path, state="BATCHED", batch_state="review")

    class RacingDrive(FakeDrive):
        async def delete(self, path: str) -> None:
            """Delete, then let [Enviar] win the race."""
            await super().delete(path)
            async with db_pool.connection() as conn:
                await conn.execute("UPDATE invoices SET state = 'DELIVERING' WHERE id = %s", (invoice_id,))

    with pytest.raises(ForgetRefused, match="not finished") as refused:
        await forget(db_pool, tmp_path, RacingDrive(), ForgetRequest(invoice_id, True, False, True))
    assert refused.value.done == (f"drive: deleted {FOLDER}",)
    assert await _row(db_pool, invoice_id) == (key, 1)
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT state FROM invoices WHERE id = %s", (invoice_id,))
        assert await cur.fetchone() == ("DELIVERING",)


async def test_enviar_after_forgetting_a_held_invoice_is_stale(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D204, BR-S02: [Enviar] on a forgotten held invoice answers BR-S02 and queues no delivery."""
    invoice_id, _, _ = await _seed(db_pool, tmp_path, state="BATCHED", batch_state="review")
    await forget(db_pool, tmp_path, None, ForgetRequest(invoice_id, False, False, True))
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT profile_id FROM invoices WHERE id = %s", (invoice_id,))
        row = await cur.fetchone()
    assert row is not None
    press = InboundMessage(
        channel="whatsapp",
        external_id=f"ext-{uuid4().hex}",
        profile_id=row[0],
        sender_role="owner",
        button_id=button_id(invoice_id, SEND_ACTION),
        received_at=datetime.now(UTC),
    )
    async with db_pool.connection() as conn, conn.transaction():
        result = await handle_press(conn, press, frozenset(), None, answer_field)
    assert result.invoice_id is None
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT state FROM invoices WHERE id = %s", (invoice_id,))
        assert await cur.fetchone() == ("CANCELLED",)
        cur = await conn.execute(
            "SELECT count(*) FROM jobs WHERE invoice_id = %s AND step = 'deliver'", (invoice_id,)
        )
        assert await cur.fetchone() == (0,)
        cur = await conn.execute(
            "SELECT payload_json->>'rule_id' FROM outbox WHERE invoice_id = %s", (invoice_id,)
        )
        assert await cur.fetchall() == [("BR-S02",)]


def _keep_case_photo(data_dir: Path, invoice_id: int) -> Path:
    """Write the invoice's kept photo, as the bot keeps it (R-2.16)."""
    photo = data_dir / "learning" / str(invoice_id) / "photo.jpg"
    photo.parent.mkdir(parents=True)
    photo.write_bytes(b"x")
    return photo


async def test_purge_removes_only_the_invoices_learning_case(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-2.16: purge removes the invoice's kept case and leaves another invoice's photo."""
    first, _, _ = await _seed(db_pool, tmp_path)
    second, _, _ = await _seed(db_pool, tmp_path)
    removed, kept = _keep_case_photo(tmp_path, first), _keep_case_photo(tmp_path, second)

    lines = await forget(db_pool, tmp_path, FakeDrive(), ForgetRequest(first, False, True, True))

    assert "files: removed 6" in lines
    assert not removed.parent.exists()
    assert kept.exists()


def _keep_captured_copy(data_dir: Path, invoice_id: int) -> Path:
    """Write Gastos's copy of the invoice's PDF, as Gastos keeps it (R-G61)."""
    copy = data_dir / "expenses" / "captured" / f"{invoice_id}.pdf"
    copy.parent.mkdir(parents=True, exist_ok=True)
    copy.write_bytes(b"x")
    return copy


async def test_dry_run_counts_the_copy_gastos_kept_and_leaves_it(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-G61: a dry run counts Gastos's copy of the receipt among the files and removes nothing."""
    invoice_id, _, _ = await _seed(db_pool, tmp_path)
    copy = _keep_captured_copy(tmp_path, invoice_id)

    lines = await forget(db_pool, tmp_path, FakeDrive(), ForgetRequest(invoice_id, False, True, False))

    assert "files: would remove 6" in lines
    assert copy.exists()


async def test_purge_removes_only_the_invoices_copy_in_gastos(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-G61: purge removes Gastos's copy of the receipt and leaves another receipt's copy."""
    first, _, _ = await _seed(db_pool, tmp_path)
    second, _, _ = await _seed(db_pool, tmp_path)
    removed, kept = _keep_captured_copy(tmp_path, first), _keep_captured_copy(tmp_path, second)

    lines = await forget(db_pool, tmp_path, FakeDrive(), ForgetRequest(first, False, True, True))

    assert "files: removed 6" in lines
    assert not removed.exists()
    assert kept.exists()


async def test_purge_removes_a_half_written_copy_in_gastos(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-G61: purge also removes the copy Gastos was still writing of the receipt's PDF."""
    invoice_id, _, _ = await _seed(db_pool, tmp_path)
    copy = _keep_captured_copy(tmp_path, invoice_id)
    part = copy.with_name(f"{invoice_id}.pdf.part")
    part.write_bytes(b"half")

    await forget(db_pool, tmp_path, FakeDrive(), ForgetRequest(invoice_id, False, True, True))

    assert not copy.exists()
    assert not part.exists()


async def test_apply_without_purge_keeps_the_learning_photo(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-2.16: apply without purge leaves the kept photo."""
    invoice_id, _, _ = await _seed(db_pool, tmp_path)
    photo = _keep_case_photo(tmp_path, invoice_id)

    await forget(db_pool, tmp_path, FakeDrive(), ForgetRequest(invoice_id, False, False, True))

    assert photo.exists()


async def test_purge_is_refused_while_a_job_runs(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-2.16: a running job would write the kept files again, so --purge waits for it."""
    invoice_id, _, _ = await _seed(db_pool, tmp_path)
    async with db_pool.connection() as conn:
        await conn.execute(
            "INSERT INTO jobs (invoice_id, step, lease_until) "
            "VALUES (%s, 'extract', now() + interval '1 minute')",
            (invoice_id,),
        )

    with pytest.raises(ForgetRefused, match="job running"):
        await forget(db_pool, tmp_path, None, ForgetRequest(invoice_id, False, True, True))

    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM jobs WHERE invoice_id = %s", (invoice_id,))


async def _file_early_row(pool: AsyncConnectionPool[AsyncConnection[Any]], invoice_id: int) -> str:
    """Record a row filed before the PDF and return the report line a purge prints for it."""
    key = f"early-{uuid4().hex}"
    async with pool.connection() as conn:
        await set_pending_row(conn, invoice_id, (key, "personal_google"))
    return (
        f"sheet: the early row with Clave {key} in flow personal_google stays; "
        "remove it and its Drive files by hand"
    )


@pytest.mark.parametrize("apply", [False, True], ids=["dry-run", "apply"])
async def test_purge_names_the_early_row_it_leaves(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path, apply: bool
) -> None:
    """D251: the purge report names the Sheet row the operator has to remove by hand."""
    invoice_id, _, _ = await _seed(db_pool, tmp_path)
    line = await _file_early_row(db_pool, invoice_id)

    lines = await forget(db_pool, tmp_path, None, ForgetRequest(invoice_id, False, True, apply))

    assert line in lines


async def test_purge_with_no_early_row_names_none(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D251: no pending row, no line."""
    invoice_id, _, _ = await _seed(db_pool, tmp_path)

    lines = await forget(db_pool, tmp_path, None, ForgetRequest(invoice_id, False, True, True))

    assert not any(line.startswith("sheet:") for line in lines)


async def test_key_release_keeps_the_early_row_and_says_nothing(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D251: without --purge the record of the row stays, so no line is due."""
    invoice_id, _, _ = await _seed(db_pool, tmp_path)
    await _file_early_row(db_pool, invoice_id)

    lines = await forget(db_pool, tmp_path, None, ForgetRequest(invoice_id, False, False, True))

    assert not any(line.startswith("sheet:") for line in lines)
    async with db_pool.connection() as conn:
        assert await pending_row(conn, invoice_id) is not None


async def test_purge_of_a_resent_receipt_warns_off_the_new_row(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D251: the row a live resend now owns is never offered for removal."""
    invoice_id, _, _ = await _seed(db_pool, tmp_path, state="FAILED")
    await _file_early_row(db_pool, invoice_id)
    resend, resend_key, _ = await _seed(db_pool, tmp_path)
    async with db_pool.connection() as conn:
        await set_pending_row(conn, invoice_id, (resend_key, "personal_google"))

    lines = await forget(db_pool, tmp_path, None, ForgetRequest(invoice_id, False, True, False))

    [line] = [line for line in lines if line.startswith("sheet:")]
    assert line.startswith(f"sheet: invoice {resend} now holds Clave {resend_key}")
    assert "remove it" not in line
