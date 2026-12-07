"""File one statement a person sent: read it, name it, keep it in Drive and record it (R-G33).

The file as sent stays in memory: only the copy that opens with no password reaches Drive, and neither the
database nor a log line ever holds the bytes or the text of a statement.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass

from invoicebot.channels.base import Button, InboundMessage
from invoicebot.kernel.files import Media, MediaRefused
from invoicebot.kernel.pdf_unlock import PdfLocked, PdfUnlocker, PdfUnreadable, UnlockedPdf
from invoicebot.kernel.registry import K_FILE, PARKED_STEP, ModuleContext
from invoicebot.kernel.storage import Folders
from invoicebot.modules.bank import coverage, ids, statement, store
from invoicebot.modules.bank.names import (
    account_label,
    currency_word,
    month_name,
    parse_file_name,
    statement_file_name,
)
from invoicebot.modules.bank.settings import BankSettings
from invoicebot.modules.bank.texts_es import ACTION_PLAIN, ACTION_UNLOCKED

_PDF_MIME = "application/pdf"


@dataclass(frozen=True)
class Seams:
    """What the bank reaches outside the database: Drive, the PDF unlocker and the person's file."""

    folders: Folders
    unlocker: PdfUnlocker
    media: Media


async def take_statement(
    ctx: ModuleContext, msg: InboundMessage, settings: BankSettings, seams: Seams
) -> None:
    """Answer the file in ``msg``: file it as a statement, or say why it is not one (R-G33, D13).

    Raises:
        StorageUnavailable: Drive failed; nothing is recorded and sending it again works (D10).
        MediaUnavailable: the channel could not give the file now.
        TimeoutError: the unlock helper ran out of time.
        RuntimeError: the unlock helper failed.
    """
    unlocked = await _open_pdf(ctx, msg, seams)
    if unlocked is None:
        return
    # In a thread: it scans text nobody vouches for.
    found = await asyncio.to_thread(statement.match, unlocked.text, settings.active_accounts)
    match found:
        case statement.Matched():
            await _file(ctx, found, unlocked, settings, seams.folders)
        case statement.WrongCurrency():
            await ctx.reply(
                "BA-009",
                record=ids.RECORD,
                currency=currency_word(found.currency),
                account=account_label(found.account),
            )
        case statement.NotOneMonth():
            await ctx.reply(
                "BA-007", record=ids.RECORD, account=account_label(found.account), period=found.period_text
            )
        case statement.NotStatement():
            await _not_a_statement(ctx, msg)


async def _open_pdf(ctx: ModuleContext, msg: InboundMessage, seams: Seams) -> UnlockedPdf | None:
    """The sent PDF opened, or None after answering why it cannot be."""
    attachment = msg.attachments[0]
    if attachment.kind != "pdf":
        await _not_a_statement(ctx, msg)
        return None
    try:
        file = await seams.media.read(msg.channel, attachment)
        return await seams.unlocker.unlock(file.data)
    except PdfLocked:
        await ctx.reply("BA-005", record=ids.RECORD)
    except (MediaRefused, PdfUnreadable):
        await _not_a_statement(ctx, msg)
    return None


async def _not_a_statement(ctx: ModuleContext, msg: InboundMessage) -> None:
    """BA-006 with "Es una factura", so the file can still reach capture (R-G26, D13)."""
    button: Button | None = await ctx.capture_button(msg)
    await ctx.reply("BA-006", record=ids.RECORD, buttons=() if button is None else (button,))


async def _file(
    ctx: ModuleContext,
    found: statement.Matched,
    unlocked: UnlockedPdf,
    settings: BankSettings,
    folders: Folders,
) -> None:
    """Keep a matched statement, unless its month is already filed (D10, D11)."""
    account, year, month = found.account, found.year, found.month
    if (year, month) > coverage.last_closed(ctx.now, ctx.timezone):
        # Filed early, it would keep the whole month's statement out as already filed.
        period = f"{month_name(month)} {year}"
        await ctx.reply("BA-007", record=ids.RECORD, account=account_label(account), period=period)
        return
    await store.lock_month(ctx.conn, account.code, year, month)
    row = await store.get_statement(ctx.conn, account.code, year, month)
    if row is not None:
        await ctx.reply("BA-008", record=ids.RECORD, name=row.file_name)
        return
    folder_id = await coverage.year_folder(folders, settings, account, year, create=True)
    assert folder_id is not None  # noqa: S101  # nosec B101  # create=True always gives an id
    kept = next(
        (
            item
            for item in await folders.children(folder_id)
            if not item.is_folder and parse_file_name(item.name, [account]) == (account.code, year, month)
        ),
        None,
    )
    if kept is None:
        name = statement_file_name(account, year, month)
        file_id = await folders.put_file(folder_id, name, unlocked.data, _PDF_MIME)
    else:
        name, file_id = kept.name, kept.id
    await store.record_statement(
        ctx.conn,
        account_code=account.code,
        year=year,
        month=month,
        file_id=file_id,
        file_name=name,
        total_in=found.total_in,
        total_out=found.total_out,
        closing_balance=found.closing,
        filed_by=ctx.person,
    )
    await ctx.audit(
        "statement_filed",
        f"statement:{account.code}:{year}-{month:02d}",
        {"file_name": name, "was_locked": unlocked.was_locked},
    )
    if kept is None:
        await _confirm(ctx, found, name, unlocked.was_locked, settings, folders)
    else:
        await ctx.reply("BA-008", record=ids.RECORD, name=name)


async def _confirm(
    ctx: ModuleContext,
    found: statement.Matched,
    name: str,
    was_locked: bool,
    settings: BankSettings,
    folders: Folders,
) -> None:
    """Say it was kept and how many are left; after the last one stop waiting (D9)."""
    last = coverage.last_closed(ctx.now, ctx.timezone)
    gaps = await coverage.missing(ctx.conn, folders, settings, last)
    values: dict[str, object] = {
        "account": account_label(found.account),
        "month": month_name(found.month),
        "year": found.year,
        "action": ACTION_UNLOCKED if was_locked else ACTION_PLAIN,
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
