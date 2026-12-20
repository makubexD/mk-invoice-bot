"""File one statement a person sent: read it, name it, keep it in Drive and record it (R-G33).

The file as sent stays in memory: only the copy that opens with no password reaches Drive. The database
holds the movement lines once read, never the bytes or the whole text, and a log line holds neither.

A PDF is read after its message commits, one at a time, so the intake never holds more than one pool
connection and none while it reads. Lock order: the month, then the person, taken last to answer.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Awaitable, Callable, Coroutine, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from enum import Enum
from functools import partial
from typing import Any

from invoicebot.channels.base import Button, InboundMessage
from invoicebot.kernel.files import Media, MediaRefused
from invoicebot.kernel.pdf_unlock import PdfLocked, PdfUnlocker, PdfUnreadable, UnlockedPdf
from invoicebot.kernel.registry import (
    K_FILE,
    K_MODULE_FAILED,
    PARKED_STEP,
    ModuleContext,
    TaskContext,
)
from invoicebot.kernel.storage import DriveItem, Folders
from invoicebot.kernel.zip_files import Entry, Unopened
from invoicebot.modules.bank import coverage, ids, lines, statement, store
from invoicebot.modules.bank.names import (
    account_label,
    currency_word,
    money,
    month_name,
    parse_file_name,
    statement_file_name,
)
from invoicebot.modules.bank.settings import BankAccount, BankSettings
from invoicebot.modules.bank.texts_es import (
    ACTION_IN_DRIVE,
    ACTION_PLAIN,
    ACTION_UNLOCKED,
    FIGURE_NAMES,
)

logger = logging.getLogger(__name__)

_PDF_MIME = "application/pdf"
#: The extra time an upload cut by the shutdown gets to be recorded (E-D123).
_FINISH_S = 10.0


@dataclass(frozen=True)
class Seams:
    """What the bank reaches outside the database: Drive, the PDF unlocker, the file, the admins and lines."""

    folders: Folders
    unlocker: PdfUnlocker
    media: Media
    lines_on: bool
    admins: tuple[str, ...]
    unzip: Callable[[bytes], list[Entry] | Unopened] | None = None


class _Left(Enum):
    """Why a PDF was left unfiled with its answer still to give."""

    NOT_STATEMENT = "not_statement"
    LOCKED = "locked"


@dataclass
class _Drive:
    """The Drive of one filing, its admins, the lines read and the row of the file kept there."""

    folders: Folders
    admins: tuple[str, ...] = ()
    uploading: bool = False
    save_row: Callable[[store.Conn], Awaitable[object]] | None = None
    row_kept: bool = False
    read: lines.Read | lines.Mismatch | lines.Unreadable | None = field(default=None, repr=False)


async def take_statement(
    ctx: ModuleContext, msg: InboundMessage, settings: BankSettings, seams: Seams, reading: asyncio.Lock
) -> None:
    """Take the file in ``msg``: read a PDF or a .zip after the commit, refuse the rest now (R-G33, R-G55).

    ``reading`` is shared by every call, so one statement is read at a time.
    """
    if msg.attachments[0].kind not in ("pdf", "zip"):
        await _not_a_statement(ctx, msg)
        return
    # shortcut: the job lives in memory, so a restart loses it and the person sends the file again.
    ctx.after_commit(partial(_read_and_file, msg, settings, seams, reading))


async def _read_and_file(
    msg: InboundMessage, settings: BankSettings, seams: Seams, reading: asyncio.Lock, task: TaskContext
) -> None:
    """Answer the file in ``msg``: file its statements, or say why one is not filed (R-G33, R-G55, D13).

    Raises:
        StorageUnavailable: Drive failed; nothing is recorded and sending it again works (D10).
        MediaUnavailable: the channel could not give the file now.
        TimeoutError: the unlock helper ran out of time.
        RuntimeError: the unlock helper failed.
    """
    async with reading:
        try:
            if msg.attachments[0].kind == "zip":
                await _answer_zip(task, msg, settings, seams)
            else:
                await _answer_pdf(task, msg, settings, seams)
        except Exception:  # R-K14: whatever failed, the person hears it; the caller logs the type
            async with _answering(task, msg) as ctx:
                await ctx.reply(K_MODULE_FAILED)
            raise


@asynccontextmanager
async def _answering(task: TaskContext, msg: InboundMessage) -> AsyncIterator[ModuleContext]:
    """A transaction and the context to answer ``msg`` in it."""
    async with task.transaction() as conn:
        yield await task.message_context(conn, msg)


async def _answer_pdf(task: TaskContext, msg: InboundMessage, settings: BankSettings, seams: Seams) -> None:
    try:
        file = await seams.media.read(msg.channel, msg.attachments[0])
    except MediaRefused:
        left: _Left | None = _Left.NOT_STATEMENT
    else:
        left = await _take_pdf(task, msg, file.data, settings, seams)
    if left is None:
        return
    async with _answering(task, msg) as ctx:
        if left is _Left.LOCKED:
            await ctx.reply("BA-005", record=ids.RECORD)
        else:
            await _not_a_statement(ctx, msg)


async def _answer_zip(task: TaskContext, msg: InboundMessage, settings: BankSettings, seams: Seams) -> None:
    """Take each PDF of the zip in turn, then name the files that were left out (R-G55).

    No answer offers "Es una factura": its button would hand capture the whole zip.
    """
    entries = await _open_zip(task, msg, seams)
    left: dict[_Left, list[str]] = {}
    for entry in entries:
        outcome = (
            _Left.NOT_STATEMENT
            if entry.data is None
            else await _take_pdf(task, msg, entry.data, settings, seams)
        )
        if outcome is not None:
            left.setdefault(outcome, []).append(entry.name)
    if not left:
        return
    async with _answering(task, msg) as ctx:
        for outcome, text_id in ((_Left.NOT_STATEMENT, "BA-050"), (_Left.LOCKED, "BA-051")):
            if outcome in left:
                await ctx.reply(text_id, record=ids.RECORD, names=", ".join(left[outcome]))


async def _open_zip(task: TaskContext, msg: InboundMessage, seams: Seams) -> list[Entry]:
    """The files of the sent zip, or none after answering why there are none."""
    assert seams.unzip is not None  # noqa: S101  # nosec B101  # a zip arrives only when it is set
    try:
        file = await seams.media.read(msg.channel, msg.attachments[0])
    except MediaRefused:
        opened: list[Entry] | Unopened = Unopened.BROKEN
    else:
        opened = await asyncio.to_thread(seams.unzip, file.data)
    if isinstance(opened, list) and opened:
        return opened
    text_id = {Unopened.BROKEN: "BA-052", Unopened.TOO_BIG: "BA-054"}
    async with _answering(task, msg) as ctx:
        await ctx.reply("BA-053" if isinstance(opened, list) else text_id[opened], record=ids.RECORD)
    return []


async def _take_pdf(
    task: TaskContext, msg: InboundMessage, data: bytes, settings: BankSettings, seams: Seams
) -> _Left | None:
    """File ``data`` as a statement or say why not; return what the caller still has to say about it."""
    names = [a.password_secret for a in settings.active_accounts if a.password_secret]
    try:
        unlocked = await seams.unlocker.unlock(data, names)
    except PdfLocked:
        return _Left.LOCKED
    except PdfUnreadable:
        return _Left.NOT_STATEMENT
    # In a thread: it scans text nobody vouches for.
    found = await asyncio.to_thread(statement.match, unlocked.text, settings.active_accounts)
    if isinstance(found, statement.Matched):
        await _file(task, msg, found, unlocked, settings, seams)
        return None
    if isinstance(found, statement.NotStatement):
        return _Left.NOT_STATEMENT
    async with _answering(task, msg) as ctx:
        await _refuse(ctx, found)
    return None


async def _refuse(ctx: ModuleContext, found: statement.WrongCurrency | statement.NotOneMonth) -> None:
    """Say why a statement is not filed."""
    match found:
        case statement.WrongCurrency():
            await ctx.reply(
                "BA-009",
                record=ids.RECORD,
                currency=currency_word(ctx.texts, found.currency),
                account=account_label(ctx.texts, found.account),
            )
        case statement.NotOneMonth():
            await ctx.reply(
                "BA-007",
                record=ids.RECORD,
                account=account_label(ctx.texts, found.account),
                period=found.period_text,
            )


async def _not_a_statement(ctx: ModuleContext, msg: InboundMessage) -> None:
    """BA-006 with "Es una factura", so the file can still reach capture (R-G26, D13)."""
    button: Button | None = await ctx.capture_button(msg)
    await ctx.reply("BA-006", record=ids.RECORD, buttons=() if button is None else (button,))


async def _file(
    task: TaskContext,
    msg: InboundMessage,
    found: statement.Matched,
    unlocked: UnlockedPdf,
    settings: BankSettings,
    seams: Seams,
) -> None:
    """Keep a matched statement of a closed month, reading its lines when expenses is on."""
    year, month = found.year, found.month
    if (year, month) > coverage.last_closed(msg.received_at, task.timezone):
        # Filed early, it would keep the whole month's statement out as already filed.
        period = f"{month_name(month)} {year}"
        async with _answering(task, msg) as ctx:
            await ctx.reply(
                "BA-007", record=ids.RECORD, account=account_label(ctx.texts, found.account), period=period
            )
        return
    drive = _Drive(seams.folders, admins=seams.admins)
    if seams.lines_on:
        drive.read = await asyncio.to_thread(lines.read, unlocked.text, year, month)
    await _to_the_end(_record_or_keep_row(task, msg, found, unlocked, settings, drive), drive, found)


async def _record_or_keep_row(
    task: TaskContext,
    msg: InboundMessage,
    found: statement.Matched,
    unlocked: UnlockedPdf,
    settings: BankSettings,
    drive: _Drive,
) -> None:
    """:func:`_record`; if it fails once the file is in Drive, save the row alone (E-D200).

    Without its row the month would count as filed and show no totals (R-G31).
    """
    try:
        await _record(task, msg, found, unlocked, settings, drive)
    except Exception:  # whatever failed, the file stays in Drive; the error goes on to K-001
        # shortcut: the row alone: no audit entry, and the bank's focus stays open until the next
        # statement or the person leaves it, because the answer is what failed.
        if drive.save_row is not None:
            drive.row_kept = await _keep_row(task, found, drive.save_row)
        raise


async def _keep_row(
    task: TaskContext, found: statement.Matched, save_row: Callable[[store.Conn], Awaitable[object]]
) -> bool:
    """Save the row in a transaction of its own; a month that has one keeps it. Say whether it is in."""
    try:
        async with task.transaction() as conn:
            await store.lock_month(conn, found.account.code, found.year, found.month)
            await save_row(conn)
    except Exception as exc:  # the first failure is the one to raise
        _log_no_row(found, exc)
        return False
    logger.warning("statement row saved after its filing failed", extra=_which(found))
    return True


def _which(found: statement.Matched) -> dict[str, str]:
    """What a log line may say of a statement: its account and month."""
    return {"account": found.account.code, "period": f"{found.year}-{found.month:02d}"}


def _log_no_row(found: statement.Matched, error: BaseException) -> None:
    logger.error(
        "statement may be in Drive with no row; send it again",
        extra=_which(found) | {"error_type": type(error).__name__},
    )


async def _to_the_end(filing: Coroutine[Any, Any, None], drive: _Drive, found: statement.Matched) -> None:
    """Run ``filing``; a cancel that finds its upload started gives it ``_FINISH_S`` to commit (E-D123).

    Cut between the upload and the commit, the month would count as filed by its file in Drive and have
    no row (R-G31). A cancel before the upload stops the filing at once.
    """
    running = asyncio.create_task(filing)
    try:
        await asyncio.shield(running)
    except asyncio.CancelledError:
        try:
            if drive.uploading:
                await asyncio.wait({running}, timeout=_FINISH_S)
        finally:
            running.cancel()  # no effect once it is done
            [outcome] = await asyncio.gather(running, return_exceptions=True)
            if drive.uploading and isinstance(outcome, BaseException) and not drive.row_kept:
                _log_no_row(found, outcome)
            elif drive.uploading:
                logger.info("statement saved in the shutdown's extra time", extra=_which(found))
        raise


async def _record(
    task: TaskContext,
    msg: InboundMessage,
    found: statement.Matched,
    unlocked: UnlockedPdf,
    settings: BankSettings,
    drive: _Drive,
) -> None:
    """Record the statement and put it in Drive unless its file is already there (D10, D11, E-D670).

    Nothing is read from Drive after the upload. The person's lock comes with ``message_context``, after
    the last Drive call, so a slow upload never holds up their next message.
    """
    account, year, month = found.account, found.year, found.month
    folders = drive.folders
    last = coverage.last_closed(msg.received_at, task.timezone)
    async with task.transaction() as conn:
        await store.lock_month(conn, account.code, year, month)
        row = await store.get_statement(conn, account.code, year, month)
        if row is not None:
            ctx = await task.message_context(conn, msg)
            await _already_filed(ctx, found, row, drive)
            return
        read = drive.read
        total_in, total_out, closing = (
            (read.total_in, read.total_out, read.closing)
            if isinstance(read, lines.Read)
            else (found.total_in, found.total_out, found.closing)
        )
        folder_id, kept = await _find_in_drive(found, settings, folders)
        gaps = await _missing_besides(conn, folders, settings, found, last)
        if kept is None:
            name = statement_file_name(account, year, month, settings.file_name)
            drive.uploading = True
            file_id = await folders.put_file(folder_id, name, unlocked.data, _PDF_MIME)
        else:
            name, file_id = kept.name, kept.id
        drive.save_row = partial(
            store.record_statement,
            account_code=account.code,
            year=year,
            month=month,
            file_id=file_id,
            file_name=name,
            total_in=total_in,
            total_out=total_out,
            closing_balance=closing,
            filed_by=msg.profile_id,
        )
        await drive.save_row(conn)
        if isinstance(read, lines.Read):
            await store.save_lines(conn, account.code, year, month, read)
        ctx = await task.message_context(conn, msg)
        if isinstance(read, lines.Mismatch | lines.Unreadable):
            await _tell_admins(ctx, found, read, drive.admins, resent=False)
        await ctx.audit(
            "statement_filed",
            f"statement:{account.code}:{year}-{month:02d}",
            {"file_name": name, "was_locked": unlocked.was_locked},
        )
        action = (
            ACTION_IN_DRIVE if kept is not None else ACTION_UNLOCKED if unlocked.was_locked else ACTION_PLAIN
        )
        await _confirm(ctx, found, name, action, gaps, last)


async def _already_filed(
    ctx: ModuleContext, found: statement.Matched, row: store.StatementRow, drive: _Drive
) -> None:
    """Answer a month already filed, reading its lines once when they were never read (R-G42)."""
    read = drive.read
    account, year, month = found.account, found.year, found.month
    if isinstance(read, lines.Read) and await store.save_lines(ctx.conn, account.code, year, month, read):
        count = len(read.lines)
        await ctx.reply("BA-023", record=ids.RECORD, name=row.file_name, count=count)
        await ctx.audit(
            "statement_lines_read",
            f"statement:{account.code}:{year}-{month:02d}",
            {"count": count},
        )
        return
    if isinstance(read, lines.Mismatch | lines.Unreadable) and not await store.lines_read(
        ctx.conn, account.code, year, month
    ):
        await _tell_admins(ctx, found, read, drive.admins, resent=True)
    await ctx.reply("BA-008", record=ids.RECORD, name=row.file_name)


def notice_values(
    texts: Mapping[str, str],
    account: BankAccount,
    year: int,
    month: int,
    result: lines.Mismatch | lines.Unreadable,
) -> dict[str, object]:
    """The account, period and figures that a notice of unread statement lines takes (R-G42)."""
    values: dict[str, object] = {
        "account": account_label(texts, account),
        "period": f"{month_name(month)} {year}",
    }
    if isinstance(result, lines.Mismatch):
        values |= {
            "figure": texts[FIGURE_NAMES[result.figure]],
            "lines": money(result.lines_sum, account.currency),
            "total": money(result.statement_sum, account.currency),
        }
    return values


async def _tell_admins(
    ctx: ModuleContext,
    found: statement.Matched,
    result: lines.Mismatch | lines.Unreadable,
    admins: tuple[str, ...],
    *,
    resent: bool,
) -> None:
    """Tell every admin the statement's lines did not add up or its totals could not be read (R-G42).

    ``resent`` says the statement was already filed, so the notice says nothing new was written, not saved.
    Marks the statement failed in the same transaction so the backfill never tells them again.
    """
    values = notice_values(ctx.texts, found.account, found.year, found.month, result)
    if isinstance(result, lines.Mismatch):
        text_id = "BA-027" if resent else "BA-024"
    else:
        text_id = "BA-028" if resent else "BA-025"
    await store.mark_lines_failed(ctx.conn, found.account.code, found.year, found.month)
    for admin in admins:
        await ctx.notify(admin, text_id, buttons=(), record=ids.RECORD, **values)


async def _find_in_drive(
    found: statement.Matched, settings: BankSettings, folders: Folders
) -> tuple[str, DriveItem | None]:
    """The month's year folder, created if missing, and the file already there for it (D11)."""
    account, year, month = found.account, found.year, found.month
    folder_id = await coverage.year_folder(folders, settings, account, year, create=True)
    assert folder_id is not None  # noqa: S101  # nosec B101  # create=True always gives an id
    for item in await folders.children(folder_id):
        if not item.is_folder and parse_file_name(item.name, [account], settings.file_name) == (
            account.code,
            year,
            month,
        ):
            return folder_id, item
    return folder_id, None


async def _missing_besides(
    conn: store.Conn,
    folders: Folders,
    settings: BankSettings,
    found: statement.Matched,
    last: tuple[int, int],
) -> dict[str, list[tuple[int, int]]]:
    """What stays missing or without totals once the statement being filed is in (E-D670)."""
    gaps = await coverage.missing(conn, folders, settings, last)
    for code, months in (await coverage.unrecorded(conn, settings, last)).items():
        gaps[code] = sorted({*gaps.get(code, []), *months})
    left = [month for month in gaps.pop(found.account.code, []) if month != (found.year, found.month)]
    if left:
        gaps[found.account.code] = left
    return gaps


async def _confirm(
    ctx: ModuleContext,
    found: statement.Matched,
    name: str,
    action: str,
    gaps: dict[str, list[tuple[int, int]]],
    last: tuple[int, int],
) -> None:
    """Say it was kept and how many are left; after the last one stop waiting (D9)."""
    values: dict[str, object] = {
        "account": account_label(ctx.texts, found.account),
        "month": month_name(found.month),
        "year": found.year,
        "action": ctx.texts[action],
        "name": name,
    }
    if gaps:
        count = sum(len(months) for months in gaps.values())
        await ctx.reply("BA-002", buttons=(), record=ids.RECORD, n=count, **values)
        return
    await ctx.reply("BA-011", buttons=(), record=ids.RECORD, last=month_name(last[1]), **values)
    await close_own_focus(ctx)


async def close_own_focus(ctx: ModuleContext) -> None:
    """End the bank's focus; another module's conversation stays (D7).

    A focus that still holds a file is parked instead: closing it would leave "Es una factura" unanswered.
    """
    focus = ctx.focus
    if focus is None or focus.module != ids.NAME:
        return
    if K_FILE in focus.state:
        await ctx.set_focus(PARKED_STEP, {})  # the kernel keeps the file
    else:
        await ctx.close_focus()
