"""Integration tests for the daily backup (R-9.11, R-9.16, S12.3, D119)."""

import asyncio
import io
import logging
import subprocess
import tarfile
from dataclasses import replace
from datetime import date
from pathlib import Path
from urllib.parse import urlsplit

import httpx
import msal
import pyrage
import pytest
import pytest_asyncio
import requests
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from invoicebot.ops import backup as backup_module
from invoicebot.ops.backup import BackupError, BackupJob, run_backup
from invoicebot.sinks.onedrive import GraphError, GraphTransient

pytestmark = pytest.mark.asyncio(loop_scope="session")

#: The local date the artifacts are named after.
TODAY = date(2026, 11, 16)
#: A cap no artifact in these tests reaches.
MAX_BYTES = 100_000_000
TARGET = "/backups/ops"
#: The runtime age identity's file name, as deploy/docker-compose.yml mounts it beside the config.
IDENTITY_NAME = "age-identity.txt"


class FakeDrive:
    """An in-memory Drive that keeps uploads, or fails every upload with ``error``."""

    def __init__(self, error: Exception | None = None) -> None:
        self.uploads: dict[str, bytes] = {}
        self.error = error

    async def upload(self, path: str, data: bytes) -> None:
        """Keep the bytes at ``path``, or raise the configured error."""
        if self.error is not None:
            raise self.error
        self.uploads[path] = data

    async def download(self, path: str, max_bytes: int) -> bytes:
        """Return what was uploaded at ``path``."""
        return self.uploads[path]


class RetryingFakeDrive(FakeDrive):
    """A Drive that raises given errors in order and counts every upload call."""

    def __init__(self, errors: tuple[Exception, ...]) -> None:
        super().__init__()
        self.errors = list(errors)
        self.calls = 0

    async def upload(self, path: str, data: bytes) -> None:
        """Count the call, raise the next queued error, or keep the bytes."""
        self.calls += 1
        if self.errors:
            raise self.errors.pop(0)
        await super().upload(path, data)


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def migrated_database(db_pool: AsyncConnectionPool[AsyncConnection[object]]) -> None:
    """Depend on the session fixture that resets and migrates the database pg_dump reads."""


@pytest.fixture
def identity() -> pyrage.x25519.Identity:
    """Return a throwaway age identity the backup encrypts to (D119)."""
    return pyrage.x25519.Identity.generate()


@pytest.fixture
def drive() -> FakeDrive:
    """Return an empty in-memory Drive."""
    return FakeDrive()


@pytest.fixture
def config_dir(tmp_path: Path) -> Path:
    """Return a config directory with one kept file, a secrets, an age and an identity file."""
    directory = tmp_path / "config"
    directory.mkdir()
    (directory / "example.yaml").write_text("ops: {}\n")
    (directory / "secrets.yaml").write_text("token: synthetic\n")
    (directory / "store.age").write_text("ciphertext\n")
    (directory / IDENTITY_NAME).write_text("AGE-SECRET-KEY-SYNTHETIC\n")
    return directory


@pytest.fixture
def job(config_dir: Path, identity: pyrage.x25519.Identity, test_database_url: str) -> BackupJob:
    """Return a backup job pointed at the test database and the throwaway recipient."""
    return BackupJob(
        cmd=("pg_dump",),
        database_url=test_database_url,
        config_dir=config_dir,
        excluded_paths=(config_dir / IDENTITY_NAME,),
        recipient=str(identity.to_public()),
        target=TARGET,
        max_bytes=MAX_BYTES,
    )


async def test_backup_dump_restores_invoices_without_kv_data(
    job: BackupJob, identity: pyrage.x25519.Identity, tmp_path: Path
) -> None:
    """R-9.11: the uploaded dump decrypts and lists invoices with no kv data."""
    drive = FakeDrive()
    await run_backup(job, drive, TODAY)

    dump = pyrage.decrypt(drive.uploads[f"{TARGET}/db-{TODAY.isoformat()}.dump.age"], [identity])
    archive = tmp_path / "db.dump"
    archive.write_bytes(dump)
    completed = await asyncio.to_thread(
        subprocess.run,
        ["pg_restore", "--list", str(archive)],
        check=True,
        capture_output=True,
        text=True,
    )
    listing = completed.stdout

    assert "TABLE public invoices" in listing
    assert "TABLE DATA public kv" not in listing


async def test_backup_config_tarball_skips_secrets_and_age_files(
    job: BackupJob, identity: pyrage.x25519.Identity
) -> None:
    """R-9.11: the uploaded config tarball keeps example.yaml and no secrets, age or identity file."""
    drive = FakeDrive()
    await run_backup(job, drive, TODAY)

    data = pyrage.decrypt(drive.uploads[f"{TARGET}/config-{TODAY.isoformat()}.tar.age"], [identity])
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive:
        names = archive.getnames()

    assert names == ["example.yaml"]


async def test_backup_returns_the_uploaded_payload_sizes(job: BackupJob, drive: FakeDrive) -> None:
    """R-9.11: run_backup returns the sizes of the two uploaded encrypted payloads."""
    sizes = await run_backup(job, drive, TODAY)

    dump_path = f"{TARGET}/db-{TODAY.isoformat()}.dump.age"
    config_path = f"{TARGET}/config-{TODAY.isoformat()}.tar.age"
    assert sizes.dump_bytes == len(drive.uploads[dump_path])
    assert sizes.config_bytes == len(drive.uploads[config_path])


async def test_backup_dump_over_cap_raises_too_large_and_uploads_nothing(
    job: BackupJob, drive: FakeDrive
) -> None:
    """R-9.11: a dump over max_bytes fails as too_large and uploads nothing."""
    with pytest.raises(BackupError) as raised:
        await run_backup(replace(job, max_bytes=1), drive, TODAY)

    assert raised.value.reason == "too_large"
    assert drive.uploads == {}


async def test_backup_config_over_cap_raises_too_large(job: BackupJob, drive: FakeDrive) -> None:
    """R-9.11: a config tarball over max_bytes fails as too_large."""
    with pytest.raises(BackupError) as raised:
        await run_backup(replace(job, cmd=("true",), max_bytes=1), drive, TODAY)

    assert raised.value.reason == "too_large"
    assert drive.uploads == {}


@pytest.mark.parametrize(
    ("stderr", "cause"),
    [
        (
            "pg_dump: error: connection to server failed: FATAL: password authentication failed for user",
            "auth",
        ),
        ("pg_dump: error: connection refused", "unreachable"),
        ("pg_dump: error: could not connect to server", "unreachable"),
        ('pg_dump: error: FATAL: role "bot" does not exist', "auth"),
        ('pg_dump: error: database "shop" does not exist', "missing"),
        ("something nobody foresaw", "other"),
    ],
)
async def test_backup_dump_failure_logs_a_short_cause_never_the_text(
    job: BackupJob, drive: FakeDrive, caplog: pytest.LogCaptureFixture, stderr: str, cause: str
) -> None:
    """R-9.16: a failed pg_dump logs its exit code and a word from a short list, not what it printed."""
    failing = replace(job, cmd=("sh", "-c", f"echo '{stderr} secret-host' >&2; exit 3", "pg_dump"))
    with caplog.at_level(logging.WARNING, logger="invoicebot.ops.backup"), pytest.raises(BackupError):
        await run_backup(failing, drive, TODAY)
    [record] = [r for r in caplog.records if r.getMessage() == "backup dump failed"]
    assert (record.__dict__["exit_code"], record.__dict__["cause"]) == (3, cause)
    assert "secret-host" not in caplog.text


async def test_backup_upload_failure_raises_upload(job: BackupJob, caplog: pytest.LogCaptureFixture) -> None:
    """R-9.11, R-9.16: a Drive that refuses the upload fails the backup as upload, logged by class."""
    with pytest.raises(BackupError) as raised:
        await run_backup(job, FakeDrive(error=RuntimeError("drive down")), TODAY)

    assert raised.value.reason == "upload"
    [record] = [r for r in caplog.records if r.getMessage() == "backup stage failed"]
    assert (record.reason, record.error_type) == ("upload", "RuntimeError")
    assert "drive down" not in caplog.text


async def test_backup_never_logs_or_raises_the_database_password(
    job: BackupJob, drive: FakeDrive, caplog: pytest.LogCaptureFixture
) -> None:
    """R-9.16: the database password is in no log record and in no error message."""
    parts = urlsplit(job.database_url)
    sentinel = "synthetic-not-a-real-credential"
    failing = parts._replace(
        netloc=f"{parts.username}:{sentinel}@{parts.hostname}:{parts.port}",
        path="/missing_backup_db",
    ).geturl()
    caplog.set_level(logging.DEBUG)

    with pytest.raises(BackupError) as raised:
        await run_backup(replace(job, database_url=failing), drive, TODAY)

    assert raised.value.reason == "dump"
    assert sentinel not in caplog.text
    assert sentinel not in str(raised.value)


async def test_backup_retries_upload_after_read_timeout(
    job: BackupJob, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-9.11: a timeout on the first upload is retried and both files are uploaded."""
    monkeypatch.setattr(backup_module, "UPLOAD_RETRY_PAUSES_S", (0, 0))
    drive = RetryingFakeDrive((httpx.ReadTimeout("timed out"),))
    sizes = await run_backup(job, drive, TODAY)

    assert drive.calls == 3
    assert set(drive.uploads) == {
        f"{TARGET}/db-{TODAY.isoformat()}.dump.age",
        f"{TARGET}/config-{TODAY.isoformat()}.tar.age",
    }
    assert sizes.dump_bytes > 0


async def test_backup_retries_upload_after_transient_graph_error(
    job: BackupJob, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-9.11: a GraphTransient 503 on the first upload is retried and both files are uploaded."""
    monkeypatch.setattr(backup_module, "UPLOAD_RETRY_PAUSES_S", (0, 0))
    drive = RetryingFakeDrive((GraphTransient(503),))
    await run_backup(job, drive, TODAY)

    assert drive.calls == 3
    assert set(drive.uploads) == {
        f"{TARGET}/db-{TODAY.isoformat()}.dump.age",
        f"{TARGET}/config-{TODAY.isoformat()}.tar.age",
    }


async def test_backup_retries_upload_after_a_token_fetch_timeout(
    job: BackupJob, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-9.11: a ``requests`` timeout from the token fetch is retried too."""
    monkeypatch.setattr(backup_module, "UPLOAD_RETRY_PAUSES_S", (0, 0))
    drive = RetryingFakeDrive((requests.exceptions.ReadTimeout("timed out"),))
    await run_backup(job, drive, TODAY)

    assert drive.calls == 3


async def test_backup_retries_upload_after_a_token_fetch_service_error(
    job: BackupJob, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-9.11: an MsalServiceError 503 from the token fetch is retried too."""
    monkeypatch.setattr(backup_module, "UPLOAD_RETRY_PAUSES_S", (0, 0))
    error = msal.exceptions.MsalServiceError("HTTP Error: 503", error=None, error_description=None)
    drive = RetryingFakeDrive((error,))
    await run_backup(job, drive, TODAY)

    assert drive.calls == 3


async def test_backup_upload_gives_up_after_three_timeouts(
    job: BackupJob, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-9.11: every upload timing out fails as upload after three attempts and uploads nothing."""
    monkeypatch.setattr(backup_module, "UPLOAD_RETRY_PAUSES_S", (0, 0))
    errors = tuple(httpx.ReadTimeout("timed out") for _ in range(3))
    drive = RetryingFakeDrive(errors)
    with pytest.raises(BackupError) as raised:
        await run_backup(job, drive, TODAY)

    assert raised.value.reason == "upload"
    assert drive.calls == 3
    assert drive.uploads == {}


async def test_backup_upload_does_not_retry_a_value_error(
    job: BackupJob, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-9.11: a ValueError is final, failing as upload on the first attempt."""
    monkeypatch.setattr(backup_module, "UPLOAD_RETRY_PAUSES_S", (0, 0))
    drive = RetryingFakeDrive((ValueError("synthetic 429 at tenant discovery"),))
    with pytest.raises(BackupError) as raised:
        await run_backup(job, drive, TODAY)

    assert raised.value.reason == "upload"
    assert drive.calls == 1


async def test_backup_upload_does_not_retry_a_graph_400(
    job: BackupJob, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-9.11: a GraphError 400 is final, failing as upload on the first attempt."""
    monkeypatch.setattr(backup_module, "UPLOAD_RETRY_PAUSES_S", (0, 0))
    drive = RetryingFakeDrive((GraphError(400),))
    with pytest.raises(BackupError) as raised:
        await run_backup(job, drive, TODAY)

    assert raised.value.reason == "upload"
    assert drive.calls == 1
