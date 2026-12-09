"""A payment's evidence: staged on disk until it is in the quotation's ``2_Pagos`` (R-Q17, R-Q41).

The bytes are staged before the payment commits, so a receipt is never left without its evidence.
"""

# shortcut: a message that fails after staging, or a correction made before Drive took the old
# file, leaves a staged file on disk that nothing reads.

from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path

from invoicebot.kernel import numbers
from invoicebot.kernel.registry import TaskDegraded
from invoicebot.kernel.storage import SignInNeeded, StorageRefused, StorageUnavailable
from invoicebot.modules.catalog import api as catalog_api
from invoicebot.modules.expenses import api as expenses_api
from invoicebot.modules.sales import drive, ids, payments, records

PAYMENTS_FOLDER = "2_Pagos"
_DIR_MODE = 0o700
_FILE_MODE = 0o600

logger = logging.getLogger(__name__)


def _directory(data_dir: Path) -> Path:
    return data_dir / "sales" / "staging"


def _staged(data_dir: Path, receipt_id: int, name: str) -> Path:
    """One file per evidence name, so a correction never writes over the one it replaces."""
    return _directory(data_dir) / f"{receipt_id}_{name}"


def _write(path: Path, data: bytes) -> None:
    path.parent.mkdir(mode=_DIR_MODE, parents=True, exist_ok=True)
    path.parent.chmod(_DIR_MODE)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, _FILE_MODE)
    with os.fdopen(fd, "wb") as handle:
        handle.write(data)


def _read(path: Path) -> bytes:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as handle:
        return handle.read()


async def stage(data_dir: Path, receipt_id: int, name: str, data: bytes) -> None:
    """Keep a receipt's file, readable by the bot only, until it is in Drive."""
    await asyncio.to_thread(_write, _staged(data_dir, receipt_id, name), data)


async def file_share(files: drive.Files, data_dir: Path, receipt_id: int, quote_id: int) -> str:
    """Save one share's staged evidence in its quotation's ``2_Pagos``; return the name it has.

    One already saved is left alone. The staged file goes when no share waits for it.

    Raises:
        StorageUnavailable: Drive failed; calling again is safe.
        StorageRefused: Drive refused the folder or the file.
        FileNotFoundError: the staged file is gone.
    """
    async with files.turns.of(quote_id):
        async with files.transaction() as conn:
            found = await payments.evidence(conn, receipt_id, quote_id)
            quote = await records.get_quote(conn, quote_id)
            if quote is None:
                raise LookupError(f"no quotation {quote_id}")
            customer = await catalog_api.get_customer(conn, frozenset({ids.AREA}), quote.customer_id)
        name = f"{quote.number}_{found.name}"
        if found.file_id is not None:
            return name
        ext = Path(found.name).suffix.removeprefix(".")
        staged = _staged(data_dir, receipt_id, found.name)
        data = await asyncio.to_thread(_read, staged)
        folder_id = quote.folder_id or await files.folders.ensure_folder(
            files.operations_folder_id,
            numbers.folder_name(quote.number, "" if customer is None else customer.short_name),
        )
        inside = await files.folders.ensure_folder(folder_id, PAYMENTS_FOLDER)
        file_id, saved = await expenses_api.save_once(files.folders, inside, name, data, ext)
        async with files.transaction() as conn:
            await records.set_folder(conn, quote.id, folder_id)
            await payments.set_evidence_file(conn, receipt_id, quote_id, found.name, file_id)
        # Read after the commit: of two shares filed at once, one sees that none waits.
        async with files.transaction() as conn:
            waiting = await payments.waiting_evidence(conn)
        if all(receipt != receipt_id for receipt, _ in waiting):
            await asyncio.to_thread(staged.unlink, missing_ok=True)
    return saved


async def file_waiting(files: drive.Files, data_dir: Path) -> None:
    """File every evidence not yet in Drive; unreachable storage leaves the rest for the next run.

    Raises:
        TaskDegraded: Drive was unavailable, or a receipt could not be filed, after the others were tried.
    """
    async with files.transaction() as conn:
        waiting = await payments.waiting_evidence(conn)
    failed = 0
    for receipt_id, quote_id in waiting:
        try:
            await file_share(files, data_dir, receipt_id, quote_id)
        except SignInNeeded:
            # Every later receipt would fail the same way.
            logger.warning("sales evidence: Drive needs signing in; left for the next run")
            raise TaskDegraded("Drive needs signing in") from None
        except (StorageRefused, FileNotFoundError) as err:
            failed += 1
            logger.error("sales evidence: receipt %d cannot be filed: %s", receipt_id, type(err).__name__)
        except StorageUnavailable:
            logger.warning("sales evidence: Drive is unavailable; left for the next run")
            raise TaskDegraded("Drive is unavailable") from None
    if failed:
        raise TaskDegraded(f"{failed} receipt(s) cannot be filed")
