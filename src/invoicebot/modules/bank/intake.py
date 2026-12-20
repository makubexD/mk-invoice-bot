"""File one statement: read it, name it, keep it in Drive and record it (R-G33, R-G51).

A person's upload and a mail are each a :class:`Source`, so both are filed by one path. The file as sent
stays in memory: only the copy that opens with no password reaches Drive. The database holds the movement
lines once read, never the bytes or the whole text, and a log line holds neither.

A PDF is read after its message commits, one at a time, so the intake never holds more than one pool
connection and none while it reads. Lock order: the month, then the person, taken last to answer.
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import AsyncIterator, Awaitable, Callable, Coroutine, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from functools import partial
from typing import Any, Protocol, cast

from psycopg import AsyncConnection

from invoicebot.channels.base import Button, InboundMessage
from invoicebot.kernel.files import Media, MediaRefused
from invoicebot.kernel.pdf_unlock import PdfLocked, PdfUnlocker, PdfUnreadable, UnlockedPdf
from invoicebot.kernel.registry import (
    K_FILE,
    K_MODULE_FAILED,
    PARKED_STEP,
    Focus,
    ModuleContext,
    TaskContext,
)
from invoicebot.kernel.storage import DriveItem, Folders, StorageRefused, StorageUnavailable
from invoicebot.kernel.texts import LiveTexts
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
    LATER,
)

logger = logging.getLogger(__name__)

_PDF_MIME = "application/pdf"
#: The largest saved file the backfill reads or the copy comparison opens, the same size as the PDF
#: unlocker cap (``pdfunlock/unlock.py`` ``DEFAULT_MAX_BYTES``); a longer file is refused as unreadable.
MAX_PDF_BYTES = 20_000_000
#: The extra time an upload cut by the shutdown gets to be recorded (E-D123).
_FINISH_S = 10.0
#: A copy of a month's statement in Drive: its name with `` (n)`` before ``.pdf`` (R-G56).
_COPY_SUFFIX = re.compile(r" \(\d+\)\.pdf$", re.IGNORECASE)
_PDF_SUFFIX = ".pdf"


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
    TOO_BIG = "too_big"
    FAILED = "failed"


class Answers(Protocol):
    """The part of ``ModuleContext`` that filing a statement uses, so a mail can be answered too."""

    conn: AsyncConnection[Any]
    focus: Focus | None

    @property
    def texts(self) -> LiveTexts:
        """Every ERP text as it is sent now."""

    async def reply(
        self, text_id: str, *, buttons: tuple[Button, ...] = (), record: str | None = None, **values: object
    ) -> None:
        """Answer whoever the file came from. Each filing outcome replies exactly once."""

    async def notify(
        self,
        profile_id: str,
        text_id: str,
        *,
        record: str | None = None,
        buttons: tuple[Button, ...] = (),
        **values: object,
    ) -> None:
        """Queue a text to another person."""

    async def audit(self, action: str, subject: str, detail: dict[str, Any]) -> None:
        """Write one audit row in this transaction."""

    async def set_focus(self, step: str, state: dict[str, Any]) -> None:
        """Move the focus; only called when ``focus`` is not None."""

    async def close_focus(self) -> None:
        """End the focus; only called when ``focus`` is not None."""


@dataclass(frozen=True)
class Outcomes:
    """The text ids that say how one filing ended."""

    filed: str
    filed_all: str
    already: str
    locked: str
    wrong_currency: str
    not_whole_month: str


class Source(Protocol):
    """Where a statement file came from: when, who filed it and how to answer."""

    @property
    def outcomes(self) -> Outcomes:
        """The texts this source answers with."""

    @property
    def received_at(self) -> datetime:
        """When the file arrived; only months closed by then are filed."""

    @property
    def filed_by(self) -> str:
        """What the statement row records as who filed it."""

    async def context(self, task: TaskContext, conn: AsyncConnection[Any]) -> Answers:
        """Return what answers in ``conn``; call it after any slow work, as it may take a lock."""

    async def not_statement(self, ctx: Answers) -> None:
        """Say the file is not a statement of the company's accounts."""


_UPLOADED = Outcomes(
    filed="BA-002",
    filed_all="BA-011",
    already="BA-008",
    locked="BA-005",
    wrong_currency="BA-009",
    not_whole_month="BA-007",
)


@dataclass(frozen=True)
class _Upload:
    """A statement a person sent in a message."""

    msg: InboundMessage
    outcomes: Outcomes = _UPLOADED
    held: bool = False

    @property
    def received_at(self) -> datetime:
        return self.msg.received_at

    @property
    def filed_by(self) -> str:
        return self.msg.profile_id

    async def context(self, task: TaskContext, conn: AsyncConnection[Any]) -> Answers:
        return await task.message_context(conn, self.msg)

    async def not_statement(self, ctx: Answers) -> None:
        if self.held:
            await cast(ModuleContext, ctx).capture_file(self.msg)
            return
        # ``ctx`` is what :meth:`context` or the handler gave: only it can offer "Es una factura".
        await _not_a_statement(cast(ModuleContext, ctx), self.msg)


@dataclass
class _Drive:
    """The Drive of one filing, its unlocker, admins, the lines read and the row of the file kept there."""

    folders: Folders
    unlocker: PdfUnlocker
    admins: tuple[str, ...] = ()
    uploading: bool = False
    save_row: Callable[[store.Conn], Awaitable[object]] | None = None
    row_kept: bool = False
    has_row: bool = False
    read: lines.Read | lines.Mismatch | lines.Unreadable | None = field(default=None, repr=False)


async def recognise(
    task: TaskContext,
    msg: InboundMessage,
    settings: BankSettings,
    seams: Seams,
    reading: asyncio.Lock,
) -> Mapping[str, object] | None:
    """Return the values of a held-file question when ``msg`` is a closed month's statement (R-G54).

    None when there is no active account, the media or PDF cannot be read, or the PDF is not one
    whole month of an active account. The caller's reading lock is held while the PDF is read.
    """
    accounts = settings.active_accounts
    if not accounts:
        return None
    async with reading:
        try:
            file = await seams.media.read(msg.channel, msg.attachments[0])
            names = [account.password_secret for account in accounts if account.password_secret]
            unlocked = await seams.unlocker.unlock(file.data, names)
        except (MediaRefused, PdfLocked, PdfUnreadable):
            return None
        found = await asyncio.to_thread(statement.match, unlocked.text, accounts)
    if not isinstance(found, statement.Matched):
        return None
    if (found.year, found.month) > coverage.last_closed(msg.received_at, task.timezone):
        return None
    return {
        "account": account_label(task.texts, found.account),
        "month": month_name(found.month),
        "year": found.year,
    }


async def take_statement(
    ctx: ModuleContext,
    msg: InboundMessage,
    settings: BankSettings,
    seams: Seams,
    reading: asyncio.Lock,
    held: bool = False,
) -> None:
    """Take the file in ``msg``: read a PDF or a .zip after the commit, refuse the rest now (R-G33, R-G55).

    ``reading`` is shared by every call, so one statement is read at a time. ``held`` is a file
    sent with no step open, so a second read that is no longer a statement goes to capture (R-G54).
    """
    if msg.attachments[0].kind not in ("pdf", "zip"):
        await _not_a_statement(ctx, msg)
        return
    # shortcut: the job lives in memory, so a restart loses it and the person sends the file again.
    ctx.after_commit(partial(_read_and_file, msg, settings, seams, reading, held=held))


async def _read_and_file(
    msg: InboundMessage,
    settings: BankSettings,
    seams: Seams,
    reading: asyncio.Lock,
    task: TaskContext,
    *,
    held: bool = False,
) -> None:
    """Answer the file in ``msg``: file its statements, or say why one is not filed (R-G33, R-G55, D13).

    Raises:
        StorageUnavailable: Drive failed; nothing is recorded and sending it again works (D10).
        MediaUnavailable: the channel could not give the file now.
        TimeoutError: the unlock helper ran out of time.
        RuntimeError: the unlock helper failed.
    """
    source = _Upload(msg, held=held)
    async with reading:
        failed: Exception | None = None
        try:
            if msg.attachments[0].kind == "zip":
                failed = await _answer_zip(task, source, settings, seams)
            else:
                await _answer_pdf(task, source, settings, seams)
        except Exception:  # R-K14: whatever failed, the person hears it; the caller logs the type
            async with _answering(task, source) as ctx:
                await ctx.reply(K_MODULE_FAILED)
            raise
        if failed is not None:
            raise failed


@asynccontextmanager
async def _answering(task: TaskContext, source: Source) -> AsyncIterator[Answers]:
    """A transaction and what answers ``source`` in it."""
    async with task.transaction() as conn:
        yield await source.context(task, conn)


async def _answer_pdf(task: TaskContext, source: _Upload, settings: BankSettings, seams: Seams) -> None:
    try:
        file = await seams.media.read(source.msg.channel, source.msg.attachments[0])
    except MediaRefused:
        async with _answering(task, source) as ctx:
            await source.not_statement(ctx)
        return
    await file_statement(task, source, file.data, settings, seams)


async def file_statement(
    task: TaskContext, source: Source, data: bytes, settings: BankSettings, seams: Seams
) -> None:
    """Open the PDF ``data``, file it as a statement or say why it is not one (R-G33, R-G51).

    The caller holds the reading lock, so one statement is read at a time.

    Raises:
        StorageUnavailable: Drive failed; nothing is recorded.
        TimeoutError: the unlock helper ran out of time.
        RuntimeError: the unlock helper failed.
    """
    left = await _take_pdf(task, source, data, settings, seams)
    if left is None:
        return
    async with _answering(task, source) as ctx:
        if left is _Left.LOCKED:
            await ctx.reply(source.outcomes.locked, record=ids.RECORD)
        else:
            await source.not_statement(ctx)


async def _take_pdf(
    task: TaskContext, source: Source, data: bytes, settings: BankSettings, seams: Seams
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
        await _file(task, source, found, unlocked, settings, seams)
        return None
    if isinstance(found, statement.NotStatement):
        return _Left.NOT_STATEMENT
    async with _answering(task, source) as ctx:
        await _refuse(ctx, source, found)
    return None


async def _refuse(
    ctx: Answers, source: Source, found: statement.WrongCurrency | statement.NotOneMonth
) -> None:
    """Say why a statement is not filed."""
    match found:
        case statement.WrongCurrency():
            await ctx.reply(
                source.outcomes.wrong_currency,
                record=ids.RECORD,
                currency=currency_word(ctx.texts, found.currency),
                account=account_label(ctx.texts, found.account),
            )
        case statement.NotOneMonth():
            await ctx.reply(
                source.outcomes.not_whole_month,
                record=ids.RECORD,
                account=account_label(ctx.texts, found.account),
                period=found.period_text,
            )


async def _answer_zip(
    task: TaskContext, source: _Upload, settings: BankSettings, seams: Seams
) -> Exception | None:
    """Take each PDF of the zip in turn, then name the files that were left out (R-G55).

    No answer offers "Es una factura": its button would hand capture the whole zip. Returns the first
    error that left a PDF unfiled, so the caller raises it after the summary.
    """
    entries = await _open_zip(task, source, seams)
    left: dict[_Left, list[str]] = {}
    first: Exception | None = None
    for entry in entries:
        outcome, error = await _take_entry(task, source, entry, settings, seams)
        if outcome is not None:
            left.setdefault(outcome, []).append(entry.name)
        if first is None:
            first = error
    if not left:
        return first
    async with _answering(task, source) as ctx:
        for outcome, text_id in (
            (_Left.NOT_STATEMENT, "BA-050"),
            (_Left.LOCKED, "BA-051"),
            (_Left.TOO_BIG, "BA-056"),
            (_Left.FAILED, "BA-055"),
        ):
            if outcome in left:
                await ctx.reply(text_id, record=ids.RECORD, names=", ".join(left[outcome]))
    return first


async def _take_entry(
    task: TaskContext, source: _Upload, entry: Entry, settings: BankSettings, seams: Seams
) -> tuple[_Left | None, Exception | None]:
    """File one zip entry; return what is left to say and, if filing failed, the error to raise later."""
    if entry.too_big:
        return _Left.TOO_BIG, None
    if entry.data is None:
        return _Left.NOT_STATEMENT, None
    try:
        return await _take_pdf(task, source, entry.data, settings, seams), None
    except (StorageUnavailable, TimeoutError, RuntimeError) as exc:
        logger.debug("statement in zip failed", extra={"error_type": type(exc).__name__})
        return _Left.FAILED, exc


async def _open_zip(task: TaskContext, source: _Upload, seams: Seams) -> list[Entry]:
    """The files of the sent zip, or none after answering why there are none."""
    assert seams.unzip is not None  # noqa: S101  # nosec B101  # a zip arrives only when it is set
    try:
        file = await seams.media.read(source.msg.channel, source.msg.attachments[0])
    except MediaRefused:
        opened: list[Entry] | Unopened = Unopened.BROKEN
    else:
        opened = await asyncio.to_thread(seams.unzip, file.data)
    if isinstance(opened, list) and opened:
        return opened
    text_id = {Unopened.BROKEN: "BA-052", Unopened.TOO_BIG: "BA-054"}
    async with _answering(task, source) as ctx:
        await ctx.reply("BA-053" if isinstance(opened, list) else text_id[opened], record=ids.RECORD)
    return []


async def _not_a_statement(ctx: ModuleContext, msg: InboundMessage) -> None:
    """BA-006 with "Es una factura" and, while the bank focus is open, "Más tarde" (R-G26, D13, R-K46)."""
    button: Button | None = await ctx.capture_button(msg)
    buttons: tuple[Button, ...]
    focus = ctx.focus
    if focus is not None and focus.module == ids.NAME:
        later = Button(id=ids.LATER, title=ctx.texts[LATER])
        buttons = (later,) if button is None else (button, later)
    else:
        buttons = () if button is None else (button,)
    await ctx.reply("BA-006", record=ids.RECORD, buttons=buttons)


async def _file(
    task: TaskContext,
    source: Source,
    found: statement.Matched,
    unlocked: UnlockedPdf,
    settings: BankSettings,
    seams: Seams,
) -> None:
    """Keep a matched statement of a closed month, reading its lines when expenses is on."""
    year, month = found.year, found.month
    if (year, month) > coverage.last_closed(source.received_at, task.timezone):
        # Filed early, it would keep the whole month's statement out as already filed.
        period = f"{month_name(month)} {year}"
        async with _answering(task, source) as ctx:
            await ctx.reply(
                source.outcomes.not_whole_month,
                record=ids.RECORD,
                account=account_label(ctx.texts, found.account),
                period=period,
            )
        return
    drive = _Drive(seams.folders, seams.unlocker, admins=seams.admins)
    if seams.lines_on:
        drive.read = await asyncio.to_thread(lines.read, unlocked.text, year, month)
    await _to_the_end(_record_or_keep_row(task, source, found, unlocked, settings, drive), drive, found)


async def _record_or_keep_row(
    task: TaskContext,
    source: Source,
    found: statement.Matched,
    unlocked: UnlockedPdf,
    settings: BankSettings,
    drive: _Drive,
) -> None:
    """:func:`_record`; if it fails once the file is in Drive, save the row alone (E-D200).

    Without its row the month would count as filed and show no totals (R-G31).
    """
    try:
        await _record(task, source, found, unlocked, settings, drive)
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
            if drive.uploading and isinstance(outcome, BaseException) and drive.has_row:
                logger.warning("statement copy may be in Drive unused; send it again", extra=_which(found))
            elif drive.uploading and isinstance(outcome, BaseException) and not drive.row_kept:
                _log_no_row(found, outcome)
            elif drive.uploading:
                saved = "statement copy saved" if drive.has_row else "statement saved"
                logger.info(f"{saved} in the shutdown's extra time", extra=_which(found))
        raise


async def _record(
    task: TaskContext,
    source: Source,
    found: statement.Matched,
    unlocked: UnlockedPdf,
    settings: BankSettings,
    drive: _Drive,
) -> None:
    """Record the statement and put it in Drive unless its file is already there (D10, D11, E-D670, R-G56).

    Nothing is read from Drive after the upload. A person's lock comes with ``source.context``, after
    the last Drive call, so a slow upload never holds up their next message.
    """
    account, year, month = found.account, found.year, found.month
    folders = drive.folders
    last = coverage.last_closed(source.received_at, task.timezone)
    async with task.transaction() as conn:
        await store.lock_month(conn, account.code, year, month)
        row = await store.get_statement(conn, account.code, year, month)
        if row is not None:
            drive.has_row = True
            # shortcut: the row path downloads and opens copies under the month lock; it grows with each copy.
            copy = await _filed_copy(conn, found, unlocked, settings, drive, row)
            ctx = await source.context(task, conn)
            await _already_filed(ctx, source, found, row, drive, copy)
            return
        read = drive.read
        total_in, total_out, closing = (
            (read.total_in, read.total_out, read.closing)
            if isinstance(read, lines.Read)
            else (found.total_in, found.total_out, found.closing)
        )
        folder_id, kept = await _find_in_drive(found, settings, folders)
        gaps = await _missing_besides(conn, folders, settings, found, last)
        name, file_id, uploaded = await _store_file(folder_id, kept, found, unlocked, settings, drive)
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
            filed_by=source.filed_by,
        )
        await drive.save_row(conn)
        if isinstance(read, lines.Read):
            await store.save_lines(conn, account.code, year, month, read)
        ctx = await source.context(task, conn)
        if isinstance(read, lines.Mismatch | lines.Unreadable):
            await _tell_admins(ctx, found, read, drive.admins, resent=False)
        await ctx.audit(
            "statement_filed",
            f"statement:{account.code}:{year}-{month:02d}",
            {"file_name": name, "was_locked": unlocked.was_locked},
        )
        action = ACTION_IN_DRIVE if not uploaded else ACTION_UNLOCKED if unlocked.was_locked else ACTION_PLAIN
        await _confirm(ctx, source.outcomes, found, (name, action), gaps, last)


async def _store_file(
    folder_id: str,
    kept: DriveItem | None,
    found: statement.Matched,
    unlocked: UnlockedPdf,
    settings: BankSettings,
    drive: _Drive,
) -> tuple[str, str, bool]:
    """The name, id and whether it was uploaded now for a new row's file (R-G33, R-G56)."""
    if kept is None:
        name = statement_file_name(found.account, found.year, found.month, settings.file_name)
        drive.uploading = True
        file_id = await drive.folders.put_file(folder_id, name, unlocked.data, _PDF_MIME)
        return name, file_id, True
    if isinstance(drive.read, lines.Read):
        copied = await _different_copy(folder_id, found, unlocked, settings, drive, None)
        if copied is not None:
            return copied
    return kept.name, kept.id, False


async def _filed_copy(
    conn: store.Conn,
    found: statement.Matched,
    unlocked: UnlockedPdf,
    settings: BankSettings,
    drive: _Drive,
    row: store.StatementRow,
) -> str | None:
    """Save a different PDF as a `` (n)`` copy of an unread filed month; return the copy's name (R-G56)."""
    if not isinstance(drive.read, lines.Read):
        return None
    account, year, month = found.account, found.year, found.month
    if await store.lines_read(conn, account.code, year, month):
        return None
    folder_id = await coverage.year_folder(drive.folders, settings, account, year, create=True)
    assert folder_id is not None  # noqa: S101  # nosec B101  # create=True always gives an id
    copied = await _different_copy(folder_id, found, unlocked, settings, drive, row)
    return None if copied is None else copied[0]


async def _different_copy(
    folder_id: str,
    found: statement.Matched,
    unlocked: UnlockedPdf,
    settings: BankSettings,
    drive: _Drive,
    row: store.StatementRow | None,
) -> tuple[str, str, bool] | None:
    """Compare originals then copies; return a matching copy or upload the next free `` (n)`` (R-G56)."""
    items = await drive.folders.children(folder_id)
    originals = [item for item in items if _is_month_original(item, found, settings)]
    if row is not None and all(item.id != row.file_id for item in originals):
        listed = next((item for item in items if item.id == row.file_id), None)
        originals.append(listed or DriveItem(row.file_id, row.file_name, is_folder=False))
    original_ids = {item.id for item in originals}
    for item in originals:
        if await _same_text(item, unlocked.text, drive):
            return None
    copies = [item for item in items if item.id not in original_ids and _is_month_copy(item, found, settings)]
    for item in copies:
        if await _same_text(item, unlocked.text, drive):
            return item.name, item.id, False
    base = statement_file_name(found.account, found.year, found.month, settings.file_name)
    name = _free_copy_name(items, base)
    drive.uploading = True
    file_id = await drive.folders.put_file(folder_id, name, unlocked.data, _PDF_MIME)
    return name, file_id, True


def _is_month_original(item: DriveItem, found: statement.Matched, settings: BankSettings) -> bool:
    """Whether ``item``'s raw name reads as the month's statement file (R-G56)."""
    return not item.is_folder and parse_file_name(item.name, [found.account], settings.file_name) == (
        found.account.code,
        found.year,
        found.month,
    )


def _is_month_copy(item: DriveItem, found: statement.Matched, settings: BankSettings) -> bool:
    """Whether only ``item``'s name with `` (n)`` stripped reads as the month's statement file (R-G56)."""
    if item.is_folder or parse_file_name(item.name, [found.account], settings.file_name) is not None:
        return False
    stripped = _COPY_SUFFIX.sub(_PDF_SUFFIX, item.name)
    return stripped != item.name and parse_file_name(stripped, [found.account], settings.file_name) == (
        found.account.code,
        found.year,
        found.month,
    )


async def _same_text(item: DriveItem, text: str, drive: _Drive) -> bool:
    """Whether the file in Drive opens without a password and has the same text (R-G56)."""
    try:
        data = await drive.folders.read_file(item.id, MAX_PDF_BYTES)
    except StorageRefused:
        return False
    if len(data) > MAX_PDF_BYTES:
        return False
    try:
        opened = await drive.unlocker.unlock(data, [])
    except (PdfLocked, PdfUnreadable, TimeoutError, RuntimeError):
        return False
    return opened.text == text


def _free_copy_name(items: list[DriveItem], base: str) -> str:
    """The first ``<base> (n).pdf`` with ``n >= 2`` that no file in the folder has (R-G56)."""
    names = {item.name for item in items}
    stem = base.removesuffix(_PDF_SUFFIX)
    number = 2
    while f"{stem} ({number}).pdf" in names:
        number += 1
    return f"{stem} ({number}).pdf"


async def _already_filed(
    ctx: Answers,
    source: Source,
    found: statement.Matched,
    row: store.StatementRow,
    drive: _Drive,
    copy: str | None,
) -> None:
    """Answer a month already filed, reading its lines once when they were never read (R-G42, R-G56)."""
    read = drive.read
    account, year, month = found.account, found.year, found.month
    if isinstance(read, lines.Read) and await store.save_lines(ctx.conn, account.code, year, month, read):
        await _reply_lines_read(ctx, found, row, len(read.lines), copy)
        return
    if isinstance(read, lines.Mismatch | lines.Unreadable) and not await store.lines_read(
        ctx.conn, account.code, year, month
    ):
        await _tell_admins(ctx, found, read, drive.admins, resent=True)
    await ctx.reply(
        source.outcomes.already,
        record=ids.RECORD,
        name=row.file_name,
        account=account_label(ctx.texts, account),
        month=month_name(month),
        year=year,
    )


async def _reply_lines_read(
    ctx: Answers,
    found: statement.Matched,
    row: store.StatementRow,
    count: int,
    copy: str | None,
) -> None:
    """Say the lines were read, and that a different PDF was kept as a copy (R-G42, R-G56)."""
    account, year, month = found.account, found.year, found.month
    subject = f"statement:{account.code}:{year}-{month:02d}"
    if copy is not None:
        await ctx.reply("BA-044", record=ids.RECORD, name=row.file_name, copy=copy, count=count)
        await ctx.audit("statement_copy_saved", subject, {"copy": copy, "count": count})
        return
    await ctx.reply("BA-023", record=ids.RECORD, name=row.file_name, count=count)
    await ctx.audit("statement_lines_read", subject, {"count": count})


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
    ctx: Answers,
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
    ctx: Answers,
    outcomes: Outcomes,
    found: statement.Matched,
    kept_as: tuple[str, str],
    gaps: dict[str, list[tuple[int, int]]],
    last: tuple[int, int],
) -> None:
    """Say it was kept and how many are left; after the last one stop waiting (D9).

    ``kept_as`` is the file's name and the text id that says what was done with it.
    """
    name, action = kept_as
    values: dict[str, object] = {
        "account": account_label(ctx.texts, found.account),
        "month": month_name(found.month),
        "year": found.year,
        "action": ctx.texts[action],
        "name": name,
    }
    if gaps:
        count = sum(len(months) for months in gaps.values())
        await ctx.reply(outcomes.filed, buttons=(), record=ids.RECORD, n=count, **values)
        return
    await ctx.reply(outcomes.filed_all, buttons=(), record=ids.RECORD, last=month_name(last[1]), **values)
    await close_own_focus(ctx)


async def close_own_focus(ctx: Answers) -> None:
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
