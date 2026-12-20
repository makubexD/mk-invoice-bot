"""The daily backup: dump Postgres, tar the config, encrypt both, upload (S12.3, R-9.11, D119).

``pg_dump`` runs with the connection details in the child's environment only, so
neither the URL nor the password appears on the command line, in an exception or
in a log record (R-9.16). The dump is read into memory because :meth:`Drive.upload`
takes bytes; a dump over the cap fails the run (D119). Every failure raises
:class:`BackupError` whose ``reason`` names the stage for BR-O04.
"""

from __future__ import annotations

import asyncio
import fnmatch
import io
import logging
import os
import tarfile
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Literal
from urllib.parse import parse_qsl, unquote, urlsplit

import httpx
import msal
import pyrage  # type: ignore[import-untyped]  # pyrage ships no type information

from invoicebot.logging import error_where
from invoicebot.sinks.base import Drive
from invoicebot.sinks.onedrive import GraphTransient

logger = logging.getLogger(__name__)

#: How long ``pg_dump`` may run before the backup fails (D119).
DUMP_TIMEOUT_S = 600

#: Size of each dump chunk read, so the cap is checked while it streams (D119).
CHUNK_BYTES = 1 << 20

#: Pauses between upload attempts after a timeout, connection error, 429 or 5xx;
#: three attempts per file (R-9.11).
UPLOAD_RETRY_PAUSES_S = (60, 300)

#: The dump options D119 names: a custom-format archive without the rebuildable caches.
DUMP_OPTIONS = ("--format=custom", "--exclude-table-data=kv", "--exclude-table-data=padron")

#: Config files never put in the tarball: the age secrets and encrypted stores (R-9.9, D119).
EXCLUDED_NAMES = ("secrets*", "*.age")

#: The ``ops_state`` key stamped by each backup that uploaded, and how old it may get (BR-O04).
BACKUP_OK_KEY = "backup_ok"
#: A daily run plus room for the tasks claimed before it, so a late night is not told as a stop.
BACKUP_STALE_AFTER = timedelta(hours=30)

#: The rule id and rate-limit key of the backup-failure alert, and the key of the stopped-backup one.
RULE_BACKUP_ALERT = "BR-O04"
STALE_BACKUP_KEY = f"{RULE_BACKUP_ALERT}:stale"

#: The stage that failed; BR-O04 maps each to its description.
BackupReason = Literal["dump", "too_large", "encrypt", "upload"]

#: The database URL query keys the dump accepts, each mapped to the child's environment name (R-9.14, D148).
PG_ENVIRONMENT_BY_QUERY_KEY = {
    "sslmode": "PGSSLMODE",
    "sslrootcert": "PGSSLROOTCERT",
    "connect_timeout": "PGCONNECT_TIMEOUT",
    "application_name": "PGAPPNAME",
    "passfile": "PGPASSFILE",
}


class BackupError(Exception):
    """A backup stage failed; ``reason`` says which and the message names only it."""

    def __init__(self, reason: BackupReason) -> None:
        super().__init__(f"backup failed: {reason}")
        self.reason = reason


@dataclass(frozen=True)
class BackupSizes:
    """The sizes of the two encrypted artifacts a backup uploaded (R-9.11)."""

    dump_bytes: int
    config_bytes: int


@dataclass(frozen=True)
class BackupJob:
    """The inputs of one backup run (D119)."""

    cmd: tuple[str, ...]
    database_url: str
    config_dir: Path
    #: The secrets store and the runtime age identity, left out wherever they sit (R-9.9, D119).
    excluded_paths: tuple[Path, ...]
    recipient: str
    target: str
    max_bytes: int


async def run_backup(job: BackupJob, drive: Drive, today: date) -> BackupSizes:
    """Dump, tar, encrypt and upload both artifacts, or raise :class:`BackupError` (R-9.11, D119).

    A transient upload failure is retried after each of :data:`UPLOAD_RETRY_PAUSES_S`, per file.

    Returns:
        The sizes of the encrypted dump and config payloads that were uploaded.
    """
    dump = await _dump(job)
    config = await asyncio.to_thread(_config_tarball, job)
    encrypted_dump = await asyncio.to_thread(_encrypt, dump, job.recipient)
    encrypted_config = await asyncio.to_thread(_encrypt, config, job.recipient)
    artifacts = (
        (f"db-{today.isoformat()}.dump.age", encrypted_dump),
        (f"config-{today.isoformat()}.tar.age", encrypted_config),
    )
    for name, data in artifacts:
        try:
            await _upload(drive, f"{job.target}/{name}", data)
        except Exception as err:
            # The Drive port has no shared error type, so this boundary maps every adapter failure.
            _log_stage("upload", err)
            raise BackupError("upload") from None
    return BackupSizes(dump_bytes=len(encrypted_dump), config_bytes=len(encrypted_config))


async def _upload(drive: Drive, path: str, data: bytes) -> None:
    """Upload one artifact, retrying transient failures (R-9.11).

    Uploading replaces the file at the same path, so a retry never leaves two copies of one day.
    """
    for pause in UPLOAD_RETRY_PAUSES_S:
        try:
            await drive.upload(path, data)
            return
        # OSError covers network errors of the token fetch through MSAL's requests, and
        # MsalServiceError is its 5xx answer (tenant discovery or token endpoint). MSAL also
        # raises it for a 4xx at instance discovery; those retries end in the same failure.
        # shortcut: a 429 at tenant discovery is the same ValueError as a wrong tenant,
        # so it is not retried.
        except (httpx.TransportError, GraphTransient, OSError, msal.exceptions.MsalServiceError) as err:
            logger.warning(
                "backup upload retried",
                extra={
                    "error_type": type(err).__name__,
                    "where": error_where(err),
                    "pause_s": pause,
                },
            )
            await asyncio.sleep(pause)
    await drive.upload(path, data)


def _log_stage(stage: BackupReason, err: Exception) -> None:
    """Name the failed stage's error class and place; the error's text may hold a path (R-9.16)."""
    extra = {"reason": stage, "error_type": type(err).__name__, "where": error_where(err)}
    logger.warning("backup stage failed", extra=extra)


#: What ``pg_dump`` prints when it fails, mapped to the short word the log carries; the text itself
#: can hold the host, user or database name, so it is never logged.
_DUMP_CAUSES = (
    ("password authentication failed", "auth"),
    ("no pg_hba.conf entry", "auth"),
    ('role "', "auth"),
    ("connection refused", "unreachable"),
    ("could not connect", "unreachable"),
    ("no such file or directory", "unreachable"),
    ("could not translate host name", "unreachable"),
    ("timeout expired", "unreachable"),
    ("does not exist", "missing"),
    ("server version mismatch", "version"),
    ("permission denied", "permission"),
)


def _dump_cause(error_output: bytes) -> str:
    """Return the short word for why ``pg_dump`` failed, or ``other`` (never its text)."""
    text = error_output.decode("utf-8", errors="replace").lower()
    return next((cause for needle, cause in _DUMP_CAUSES if needle in text), "other")


async def _dump(job: BackupJob) -> bytes:
    """Run ``pg_dump``, returning the archive bytes or raising :class:`BackupError` (D119)."""
    argv = [*job.cmd, *DUMP_OPTIONS]
    process: asyncio.subprocess.Process | None = None
    try:
        async with asyncio.timeout(DUMP_TIMEOUT_S):
            process = await asyncio.create_subprocess_exec(
                *argv,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=pg_environment(job.database_url),
            )
            if process.stdout is None or process.stderr is None:
                raise BackupError("dump")
            stderr = asyncio.create_task(process.stderr.read())
            try:
                data = await _read_dump(process, process.stdout, job.max_bytes)
                returncode = await process.wait()
                error_output = await stderr
            finally:
                stderr.cancel()
                await asyncio.gather(stderr, return_exceptions=True)
    except BackupError:
        raise
    except (TimeoutError, OSError) as err:
        _log_stage("dump", err)
        if process is not None:
            if process.returncode is None:
                process.kill()
            await process.wait()
        raise BackupError("dump") from None
    if returncode != 0:
        logger.warning(
            "backup dump failed", extra={"exit_code": returncode, "cause": _dump_cause(error_output)}
        )
        raise BackupError("dump")
    return data


async def _read_dump(
    process: asyncio.subprocess.Process, stdout: asyncio.StreamReader, max_bytes: int
) -> bytes:
    """Read the dump, killing the process once it passes ``max_bytes`` (D119)."""
    data = bytearray()
    while chunk := await stdout.read(CHUNK_BYTES):
        data.extend(chunk)
        if len(data) > max_bytes:
            process.kill()
            await process.wait()
            raise BackupError("too_large")
    return bytes(data)


def _netloc_host(netloc: str) -> str | None:
    """Return the host from ``netloc`` with its case kept, or None when it has none (R-9.14)."""
    hostport = netloc.rsplit("@", 1)[-1]
    if hostport.startswith("["):
        end = hostport.find("]")
        return hostport[1:end] if end != -1 else None
    host = hostport.rsplit(":", 1)[0]
    return host or None


def pg_environment(database_url: str) -> dict[str, str]:
    """Return the child's environment: PATH plus the libpq connection keys (D119, R-9.14, R-9.16).

    Raises:
        ValueError: when the URL has a query key the dump cannot pass on, naming the key
            and never its value.
    """
    parts = urlsplit(database_url)
    values = {
        "PGHOST": _netloc_host(parts.netloc),
        "PGPORT": str(parts.port) if parts.port is not None else None,
        "PGUSER": unquote(parts.username) if parts.username is not None else None,
        "PGPASSWORD": unquote(parts.password) if parts.password is not None else None,
        "PGDATABASE": parts.path.lstrip("/") or None,
    }
    env = {"PATH": os.environ.get("PATH", "")}
    env.update({key: value for key, value in values.items() if value is not None})
    for key, value in parse_qsl(parts.query):
        env_name = PG_ENVIRONMENT_BY_QUERY_KEY.get(key)
        if env_name is None:
            raise ValueError(f"unsupported database URL query parameter: {key}")
        env[env_name] = value
    return env


def _config_tarball(job: BackupJob) -> bytes:
    """Build the config tarball in memory, skipping secrets, age files and the excluded paths (D119)."""
    excluded = {path.resolve() for path in job.excluded_paths}
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for path in sorted(job.config_dir.rglob("*")):
            if path.is_file() and not _is_excluded(path.name) and path.resolve() not in excluded:
                archive.add(path, arcname=str(path.relative_to(job.config_dir)))
    data = buffer.getvalue()
    if len(data) > job.max_bytes:
        raise BackupError("too_large")
    return data


def _is_excluded(name: str) -> bool:
    """Return whether a config file name matches a never-backed-up pattern (D119)."""
    return any(fnmatch.fnmatch(name, pattern) for pattern in EXCLUDED_NAMES)


def _encrypt(data: bytes, recipient: str) -> bytes:
    """Encrypt ``data`` to the age recipient, or raise :class:`BackupError` (D119)."""
    try:
        encrypted: bytes = pyrage.encrypt(data, [pyrage.x25519.Recipient.from_str(recipient)])
    except (pyrage.RecipientError, pyrage.EncryptError):
        raise BackupError("encrypt") from None
    return encrypted
