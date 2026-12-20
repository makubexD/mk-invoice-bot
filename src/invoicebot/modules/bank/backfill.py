"""Reads the lines of statements filed earlier from their Drive copy (R-G42).

The periodic task lists the statements whose lines were never read, opens each saved copy one at a time
and stores its lines or marks it and tells the admins once. A lapsed sign-in ends the run at once; any
other Drive failure lets the run go on with the rest and is raised after it so the next run retries it;
every other failure marks that statement and moves on to the next.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import timedelta
from functools import partial

from invoicebot.kernel.live_settings import LiveSection
from invoicebot.kernel.pdf_unlock import PdfLocked, PdfUnreadable
from invoicebot.kernel.registry import PeriodicTask, TaskContext
from invoicebot.kernel.storage import SignInNeeded, StorageRefused, StorageUnavailable
from invoicebot.modules.bank import ids, intake, lines, statement, store
from invoicebot.modules.bank.names import account_label, month_name
from invoicebot.modules.bank.settings import BankAccount, BankSettings

logger = logging.getLogger(__name__)

_NAME = "lines_backfill"
_EVERY = timedelta(minutes=10)
#: The largest saved copy the backfill reads, the same size as the PDF unlocker cap
#: (``pdfunlock/unlock.py`` ``DEFAULT_MAX_BYTES``); a longer file is refused as unreadable.
_MAX_PDF_BYTES = 20_000_000
_COPY_UNREADABLE = "BA-029"
_LINES_MISMATCH = "BA-030"
_TOTALS_UNREADABLE = "BA-031"


@dataclass(frozen=True)
class _Unusable:
    """A saved copy that cannot be used, with the error type to log."""

    error_type: str


def backfill_task(
    live: LiveSection[BankSettings], seams: intake.Seams, reading: asyncio.Lock
) -> PeriodicTask:
    """Return the task that reads the lines of statements filed earlier (R-G42)."""
    return PeriodicTask(_NAME, _EVERY, partial(_run, live, seams, reading))


async def _run(
    live: LiveSection[BankSettings],
    seams: intake.Seams,
    reading: asyncio.Lock,
    ctx: TaskContext,
) -> None:
    """Read every statement listed as unread, skipping accounts no longer in the settings (R-G42)."""
    settings = live.current  # E-D204: one run, one set of values
    async with ctx.transaction() as conn:
        unread = await store.unread_statements(conn)
    retryable: StorageUnavailable | None = None
    for row in unread:
        account = settings.account(row.account_code)
        if account is None:
            continue
        try:
            await _one(ctx, seams, reading, account, row)
        except SignInNeeded:
            raise
        except StorageUnavailable as err:
            if retryable is None:
                retryable = err
    if retryable is not None:
        raise retryable


async def _one(
    ctx: TaskContext,
    seams: intake.Seams,
    reading: asyncio.Lock,
    account: BankAccount,
    row: store.UnreadStatement,
) -> None:
    """Read one statement's saved copy and store its lines, or mark it failed and tell the admins (R-G42)."""
    try:
        result = await _read_copy(seams, account, row, reading)
    except SignInNeeded:
        raise
    except StorageRefused as err:
        values = _copy_values(ctx.texts, account, row)
        await _mark_failed(ctx, seams, row, _COPY_UNREADABLE, values, type(err).__name__)
        return
    if isinstance(result, lines.Read):
        await _save(ctx, row, result)
    elif isinstance(result, _Unusable):
        values = _copy_values(ctx.texts, account, row)
        await _mark_failed(ctx, seams, row, _COPY_UNREADABLE, values, result.error_type)
    elif isinstance(result, lines.Mismatch):
        values = intake.notice_values(ctx.texts, account, row.year, row.month, result)
        await _mark_failed(ctx, seams, row, _LINES_MISMATCH, values, "Mismatch")
    else:
        values = intake.notice_values(ctx.texts, account, row.year, row.month, result)
        await _mark_failed(ctx, seams, row, _TOTALS_UNREADABLE, values, "Unreadable")


async def _read_copy(
    seams: intake.Seams,
    account: BankAccount,
    row: store.UnreadStatement,
    reading: asyncio.Lock,
) -> lines.Read | lines.Mismatch | lines.Unreadable | _Unusable:
    """Open the saved copy and read its lines one at a time; a Drive failure goes on to the caller."""
    data = await seams.folders.read_file(row.file_id, _MAX_PDF_BYTES)
    if len(data) > _MAX_PDF_BYTES:
        return _Unusable("TooLarge")
    async with reading:
        try:
            unlocked = await seams.unlocker.unlock(data, [])
        except (PdfLocked, PdfUnreadable, TimeoutError, RuntimeError) as err:
            return _Unusable(type(err).__name__)
        found = await asyncio.to_thread(statement.match, unlocked.text, [account])
        if not isinstance(found, statement.Matched):
            return _Unusable(type(found).__name__)
        if (found.year, found.month) != (row.year, row.month):
            return _Unusable("WrongPeriod")
        return await asyncio.to_thread(lines.read, unlocked.text, row.year, row.month)


async def _save(ctx: TaskContext, row: store.UnreadStatement, read: lines.Read) -> None:
    """Store the statement's lines and totals in one transaction, under the month's lock (R-G42)."""
    async with ctx.transaction() as conn:
        await store.lock_month(conn, row.account_code, row.year, row.month)
        await store.save_lines(conn, row.account_code, row.year, row.month, read)


async def _mark_failed(
    ctx: TaskContext,
    seams: intake.Seams,
    row: store.UnreadStatement,
    text_id: str,
    values: dict[str, object],
    error_type: str,
) -> None:
    """Mark the statement failed and tell every admin once, in one transaction (R-G42)."""
    async with ctx.transaction() as conn:
        await store.lock_month(conn, row.account_code, row.year, row.month)
        marked = await store.mark_lines_failed(conn, row.account_code, row.year, row.month)
        if marked:
            for admin in seams.admins:
                await ctx.notify(conn, admin, text_id, buttons=(), record=ids.RECORD, **values)
    if marked:
        _log_failed(row, error_type)


def _copy_values(
    texts: Mapping[str, str], account: BankAccount, row: store.UnreadStatement
) -> dict[str, object]:
    """The values BA-029 takes: the account, its period and the saved copy's name (R-G42)."""
    return {
        "account": account_label(texts, account),
        "period": f"{month_name(row.month)} {row.year}",
        "name": row.file_name,
    }


def _log_failed(row: store.UnreadStatement, error_type: str) -> None:
    """Log a failed copy with only its account, period and error type, never the statement's text."""
    logger.warning(
        "statement lines not read from its saved copy",
        extra={
            "account": row.account_code,
            "period": f"{row.year}-{row.month:02d}",
            "error_type": error_type,
        },
    )
