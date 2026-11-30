"""Reset the invoice data: rows, drive folders and host files, as a dry run or an apply (D229)."""

import asyncio
import shutil
from pathlib import Path

from invoicebot.auth.msal_cache import AuthRequired
from invoicebot.pipeline.captcha import CAPTCHA_DIRECTORY
from invoicebot.pipeline.chat_docs import DOCS_DIRECTORY
from invoicebot.pipeline.handlers import TMP_DIRECTORY
from invoicebot.sinks.base import Drive
from invoicebot.sinks.mailer import MAIL_DIRECTORY
from invoicebot.sinks.onedrive import GraphError, GraphTransient
from invoicebot.store.db import Pool
from invoicebot.store.reset import count, wipe

#: Host folders whose entries a reset removes; the folders themselves stay.
HOST_FOLDERS = (TMP_DIRECTORY, CAPTCHA_DIRECTORY, MAIL_DIRECTORY, DOCS_DIRECTORY)

_DRY_RUN_LINE = "dry run: nothing changed"
_NO_DRIVE_LINE = "drive: none configured"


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


def _empty_folders(folders: list[Path]) -> list[str]:
    """Empty each folder and return one report line per folder."""
    return [f"host: emptied {folder} ({_empty_folder(folder)} entries)" for folder in folders]


async def _delete_folders(drive: Drive | None, folders: tuple[str, ...]) -> list[str]:
    """Delete each drive folder, going on after a failure, and return the report lines."""
    if not folders:
        return []
    if drive is None:
        return [_NO_DRIVE_LINE]
    lines: list[str] = []
    for folder in folders:
        try:
            await drive.delete(folder)
        except (GraphError, GraphTransient, AuthRequired):
            lines.append(f"drive: failed {folder}")
        else:
            lines.append(f"drive: deleted {folder}")
    return lines


async def _dry_run(pool: Pool, data_dir: Path, drive: Drive | None) -> list[str]:
    """Return what an apply would remove, changing nothing."""
    async with pool.connection() as conn, conn.transaction():
        counts = await count(conn)
    lines = [f"invoices: {counts.invoices}"]
    if counts.folders and drive is None:
        lines.append(_NO_DRIVE_LINE)
    else:
        lines.extend(f"drive: {folder}" for folder in counts.folders)
    lines.extend(f"host: {folder}" for folder in await asyncio.to_thread(_existing_folders, data_dir))
    lines.append(_DRY_RUN_LINE)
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
    async with pool.connection() as conn, conn.transaction():
        counts = await wipe(conn)
    lines = [f"invoices: deleted {counts.invoices}"]
    lines.extend(await _delete_folders(drive, counts.folders))
    folders = await asyncio.to_thread(_existing_folders, data_dir)
    lines.extend(await asyncio.to_thread(_empty_folders, folders))
    return lines
