"""Reset the invoice data: rows, drive folders and host files, as a dry run or an apply (D229)."""

import asyncio
import logging
import shutil
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from psycopg import AsyncConnection

from invoicebot.auth.msal_cache import AuthRequired
from invoicebot.pipeline.captcha import CAPTCHA_DIRECTORY
from invoicebot.pipeline.chat_docs import DOCS_DIRECTORY
from invoicebot.pipeline.handlers import TMP_DIRECTORY
from invoicebot.pipeline.outgoing import Addressee
from invoicebot.rules.messages_es import RESET_BUSY, RESET_DONE, RESET_PARTIAL, RESET_UNAVAILABLE
from invoicebot.sinks.base import Drive
from invoicebot.sinks.mailer import MAIL_DIRECTORY
from invoicebot.sinks.onedrive import GraphError, GraphTransient
from invoicebot.store.db import Pool
from invoicebot.store.reset import ResetBusy, ResetCounts, count, wipe

logger = logging.getLogger(__name__)

#: Host folders whose entries a reset removes; the folders themselves stay.
HOST_FOLDERS = (TMP_DIRECTORY, CAPTCHA_DIRECTORY, MAIL_DIRECTORY, DOCS_DIRECTORY)

_DRY_RUN_LINE = "dry run: nothing changed"
_NO_DRIVE_LINE = "drive: none configured"

#: Queues one chat message for an addressee in the caller's transaction (``queue_message``).
type QueueReply = Callable[[AsyncConnection[Any], Addressee, str], Awaitable[object]]


@dataclass(frozen=True)
class _FolderOutcome:
    """One drive folder of an apply and whether it was deleted."""

    folder: str
    deleted: bool


@dataclass(frozen=True)
class _Applied:
    """What an apply did: the invoices removed, each drive folder's outcome and the host entries removed."""

    invoices: int
    drive_missing: bool
    folders: tuple[_FolderOutcome, ...]
    emptied: tuple[tuple[Path, int], ...]

    @property
    def failed(self) -> tuple[str, ...]:
        """Return the drive folders that were not deleted, in order."""
        return tuple(outcome.folder for outcome in self.folders if not outcome.deleted)


def _existing_folders(data_dir: Path) -> list[Path]:
    """Return the host folders that exist under ``data_dir``."""
    return [data_dir / name for name in HOST_FOLDERS if (data_dir / name).is_dir()]


def _empty_folder(folder: Path) -> int:
    """Remove every entry of ``folder`` (links and files unlinked, directories removed) and count them."""
    removed = 0
    for entry in folder.iterdir():
        if entry.is_dir() and not entry.is_symlink():
            shutil.rmtree(entry)
        else:
            entry.unlink(missing_ok=True)
        removed += 1
    return removed


def _empty_folders(folders: list[Path]) -> tuple[tuple[Path, int], ...]:
    """Empty each folder and return it with the number of entries removed."""
    return tuple((folder, _empty_folder(folder)) for folder in folders)


async def _delete_folder(drive: Drive, folder: str) -> bool:
    """Delete one drive folder and return whether it went."""
    try:
        await drive.delete(folder)
    except (GraphError, GraphTransient, AuthRequired):
        return False
    return True


async def _delete_folders(drive: Drive | None, folders: tuple[str, ...]) -> tuple[_FolderOutcome, ...]:
    """Delete each drive folder, going on after a failure, and return each outcome.

    Without a drive nothing is deleted, so every folder counts as not deleted.
    """
    outcomes: list[_FolderOutcome] = []
    for folder in folders:
        deleted = drive is not None and await _delete_folder(drive, folder)
        outcomes.append(_FolderOutcome(folder, deleted))
    return tuple(outcomes)


async def _read_counts(pool: Pool) -> ResetCounts:
    """Read what a reset would remove from the database."""
    async with pool.connection() as conn, conn.transaction():
        return await count(conn)


async def _dry_run(pool: Pool, data_dir: Path, drive: Drive | None) -> list[str]:
    """Return what an apply would remove, changing nothing."""
    counts = await _read_counts(pool)
    lines = [f"invoices: {counts.invoices}"]
    if counts.folders and drive is None:
        lines.append(_NO_DRIVE_LINE)
    else:
        lines.extend(f"drive: {folder}" for folder in counts.folders)
    lines.extend(f"host: {folder}" for folder in await asyncio.to_thread(_existing_folders, data_dir))
    lines.append(_DRY_RUN_LINE)
    return lines


async def _apply(pool: Pool, data_dir: Path, drive: Drive | None) -> _Applied:
    """Wipe the rows in one transaction, then delete the drive folders and empty the host folders.

    Raises:
        ResetBusy: a job holds a lease; nothing was removed.
    """
    async with pool.connection() as conn, conn.transaction():
        counts = await wipe(conn)
    outcomes = await _delete_folders(drive, counts.folders)
    folders = await asyncio.to_thread(_existing_folders, data_dir)
    emptied = await asyncio.to_thread(_empty_folders, folders)
    return _Applied(counts.invoices, bool(counts.folders) and drive is None, outcomes, emptied)


def _apply_lines(applied: _Applied) -> list[str]:
    """Return the report lines of an apply."""
    lines = [f"invoices: deleted {applied.invoices}"]
    if applied.drive_missing:
        lines.append(_NO_DRIVE_LINE)
    else:
        lines.extend(
            f"drive: {'deleted' if outcome.deleted else 'failed'} {outcome.folder}"
            for outcome in applied.folders
        )
    lines.extend(f"host: emptied {folder} ({removed} entries)" for folder, removed in applied.emptied)
    return lines


async def reset(pool: Pool, data_dir: Path, drive: Drive | None, *, apply: bool) -> list[str]:
    """Return the report of a reset; without ``apply`` nothing changes.

    With ``apply`` one transaction wipes the invoice rows, then (after the commit) the
    drive folders and the entries of the host folders go. A failed drive folder is
    reported and the rest goes on.

    Raises:
        ResetBusy: a job holds a lease; nothing was removed.
    """
    if not apply:
        return await _dry_run(pool, data_dir, drive)
    return _apply_lines(await _apply(pool, data_dir, drive))


class BackgroundReset:
    """Run an applied reset in the background for ``/reiniciar`` and answer through the outbox (D229).

    One reset runs at a time: a ``start`` while one runs is answered ``RESET_BUSY``. The
    reply of each task is queued in its own transaction, so it exists even though the
    reset wiped the invoice rows (the outbox rows with no invoice survive).
    """

    def __init__(self, pool: Pool, data_dir: Path, drive: Drive | None, queue_reply: QueueReply) -> None:
        self._pool = pool
        self._data_dir = data_dir
        self._drive = drive
        self._queue_reply = queue_reply
        self._tasks: set[asyncio.Task[None]] = set()
        self._active: asyncio.Task[None] | None = None

    async def preview(self) -> int:
        """Return how many invoices a reset would delete."""
        return (await _read_counts(self._pool)).invoices

    def start(self, addressee: Addressee) -> None:
        """Start the reset in the background, or answer ``RESET_BUSY`` when one already runs."""
        if self._active is not None:
            self._spawn(self._answer(addressee, RESET_BUSY))
            return
        self._active = self._spawn(self._run(addressee))

    async def wait(self) -> None:
        """Wait for the running tasks to end (tests and shutdown; the app never calls it)."""
        if self._tasks:
            await asyncio.wait(set(self._tasks))

    def _spawn(self, coroutine: Awaitable[None]) -> asyncio.Task[None]:
        """Run ``coroutine`` as a task kept in the set until it ends."""
        task = asyncio.ensure_future(coroutine)
        self._tasks.add(task)
        task.add_done_callback(self._finished)
        return task

    def _finished(self, task: asyncio.Task[None]) -> None:
        """Forget an ended task and log an answer that could not be queued."""
        self._tasks.discard(task)
        if task is self._active:
            self._active = None
        if not task.cancelled() and (error := task.exception()) is not None:
            logger.error("reset answer failed", exc_info=error)

    async def _run(self, addressee: Addressee) -> None:
        """Apply the reset and answer ``addressee`` with how it ended."""
        try:
            applied = await _apply(self._pool, self._data_dir, self._drive)
        except ResetBusy:
            text = RESET_BUSY
        except Exception:  # top-level task boundary: log it and answer instead of dying silently
            logger.exception("reset failed")
            text = RESET_UNAVAILABLE
        else:
            text = (
                RESET_PARTIAL.format(failed=", ".join(applied.failed))
                if applied.failed
                else RESET_DONE.format(count=applied.invoices)
            )
        await self._answer(addressee, text)

    async def _answer(self, addressee: Addressee, text: str) -> None:
        """Queue ``text`` for ``addressee`` in its own transaction."""
        async with self._pool.connection() as conn, conn.transaction():
            await self._queue_reply(conn, addressee, text)
