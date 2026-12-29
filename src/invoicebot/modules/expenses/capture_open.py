"""Open the expense of one ready captured receipt, file its PDF and tell the person (R-G57 to R-G67).

The work is three transactions, so a failure between them is finished by the next call and never makes
a second expense, book row or message: the opening (expense, payment, book row and, unless it was paid
in cash, the bank link, or nothing), the PDF on Drive, and the message once the row is in the sheet.
After the opening only the expenses tables, the receipt's row, Gastos's own copy of the PDF and the list
of Drive files the reader uploaded (``kernel/capture_lookup``, E-D882) are read, never capture's invoice.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Collection, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime, time
from decimal import Decimal
from pathlib import PurePath
from typing import Any

from psycopg import AsyncConnection

from invoicebot.channels.base import Link
from invoicebot.kernel import capture_lookup, drive_links
from invoicebot.kernel.capture_lookup import CapturedDriveFile
from invoicebot.kernel.registry import TaskContext
from invoicebot.kernel.report_format import shown_date
from invoicebot.kernel.storage import SignInNeeded, StorageRefused
from invoicebot.modules.bank import api as bank_api
from invoicebot.modules.catalog import api as catalog
from invoicebot.modules.expenses import (
    after,
    api,
    book,
    book_owner,
    capture_pick,
    capture_proof,
    capture_store,
    capture_tip,
    changes,
    drive,
    expenses,
    names,
    queries,
    reconcile,
    rights,
)
from invoicebot.modules.expenses.capture_store import Awaited, Captured
from invoicebot.modules.expenses.format import account_title
from invoicebot.modules.expenses.records import BookRow, Expense, ExpensesEnv, NewPayment, Payment
from invoicebot.modules.expenses.settings import CASH_CODE, Account, account_of
from invoicebot.modules.expenses.texts_es import PIECES

Conn = AsyncConnection[Any]

logger = logging.getLogger(__name__)

_ALREADY = "GA-626"
_AWAITED = capture_store.ATTACH_BY_HAND
_OPENED = "GA-617"
_OPENED_NO_INVOICE = "GA-618"
_OPENED_OTHER = "GA-652"
_OPENED_WITH_PHOTO = "GA-713"
#: The reader names every photo it uploads ``.jpg`` (``sinks/drive_files.py``).
_READER_PHOTO_EXT = "jpg"
_XML_EXT = "xml"
#: An expense opened from a receipt belongs to the month of its payment (E-D839); noon keeps the day
#: in every time zone.
_PAID_AT = time(12)


class LineTaken(Exception):
    """The receipt's bank line was linked to another book row inside the opening; nothing was written."""


@dataclass(frozen=True)
class _Paid:
    """The money of an opening; ``tip`` is the part of ``amount`` above the receipt's total."""

    amount: Decimal
    day: date
    account: Account
    tip: Decimal = Decimal(0)


@dataclass(frozen=True)
class _Payment:
    """What the opening is made of: the money, the vendor and the category.

    ``key`` is the bank line that paid; None for a receipt paid in cash (R-G62).
    """

    paid: _Paid
    key: bank_api.LineKey | None
    vendor: catalog.Party
    category_id: int


async def open_ready(env: ExpensesEnv, task: TaskContext, invoice_id: int) -> None:
    """Open, file and tell the receipt of ``invoice_id`` when it is ready, or finish one already opened.

    Safe to call again after any failure: each part is skipped when it is already done.

    Raises:
        LineTaken: the bank line was linked by someone else inside the opening; the row stays ``ready``.
        StorageUnavailable: Drive or the sheet could not be reached; what was committed stays.
        StorageRefused: Drive or the sheet refused the call.
    """
    async with env.lock:
        if not await _fresh_book(env, task, invoice_id):
            return
        await _open(env, task, invoice_id)
        opened = await _file_invoice(env, task, invoice_id)
    if opened is None or opened.expense_id is None:
        return
    await after.after_message(env, opened.expense_id, person=_person(task, opened), rewrite=True)(task)
    await _tell(env, task, invoice_id)


async def _fresh_book(env: ExpensesEnv, task: TaskContext, invoice_id: int) -> bool:
    """Bring the hand-typed rows in before a ready receipt is checked; False when they could not be read.

    A row typed a moment ago must count in the duplicate checks of the opening. While an append of the
    bot is unresolved the sheet is not read, so the receipt waits for the next call.
    """
    async with task.transaction() as conn:
        row = await capture_store.get(conn, invoice_id)
    if row is None or row.state != "ready":
        return True
    synced = await book_owner.sync_owner_rows(task.transaction, env.sheets, env.settings.book, task.now())
    return not synced.skipped


def wanted_of(env: ExpensesEnv, row: Captured) -> capture_pick.Wanted:
    """Return what ``row`` asks of its payment, among the accounts that may have paid it."""
    codes = capture_pick.codes_for(env.settings.accounts, row.currency)
    return capture_pick.Wanted(row.total, row.issued_on, codes)


def other_wanted_of(env: ExpensesEnv, row: Captured) -> capture_pick.Wanted:
    """Return what ``row`` asks of a payment from an account of another currency than its own (R-G67).

    No account when the receipt's currency is unknown: ``wanted_of`` already looks at every one.
    """
    codes = capture_pick.other_codes_for(env.settings.accounts, row.currency)
    return capture_pick.Wanted(row.total, row.issued_on, codes)


def accounts_of(env: ExpensesEnv) -> dict[str, Account]:
    """Return the accounts Gastos pays from, by their code."""
    return {account.code: account for account in env.settings.accounts}


def candidates_of(
    env: ExpensesEnv,
    row: Captured,
    unwritten: Sequence[bank_api.OpenLine],
    held: Collection[bank_api.LineKey],
) -> list[capture_pick.Pick]:
    """Return the lines of ``unwritten`` that may be proposed as the payment of ``row`` (R-G58, R-G64).

    Those that pay it among the lines no receipt holds (``held``), not refused by the receipt. A line
    under its own unanswered unknown-line question may still be proposed: the receipt wins (E-D877).
    """
    usable = [line for line in unwritten if _usable(line, held, row.refused)]
    return capture_pick.candidates(wanted_of(env, row), usable, env.settings.tip_limit_percent)


def hand_lines_of(
    env: ExpensesEnv,
    row: Captured,
    unwritten: Sequence[bank_api.OpenLine],
    held: Collection[bank_api.LineKey],
) -> list[bank_api.OpenLine]:
    """Return the lines of ``unwritten`` a person may name as the payment of ``row`` (R-G65).

    The nearest amount first, among the lines no receipt holds (``held``), not refused by
    the receipt, whatever its own unknown-line question (E-D877).
    """
    usable = [line for line in unwritten if _usable(line, held, row.refused)]
    return capture_pick.hand_order(usable, wanted_of(env, row))


def other_lines_of(
    env: ExpensesEnv,
    row: Captured,
    unwritten: Sequence[bank_api.OpenLine],
    held: Collection[bank_api.LineKey],
) -> list[bank_api.OpenLine]:
    """Return the lines of another currency's accounts a person may name as the payment of ``row`` (R-G67).

    The nearest day first, among the lines no receipt holds (``held``), not refused by the receipt. A line
    under its own unanswered unknown-line question may still be proposed: the receipt wins (E-D877).
    """
    usable = [line for line in unwritten if _usable(line, held, row.refused)]
    return capture_pick.day_order(usable, other_wanted_of(env, row))


def payment_held_elsewhere(
    env: ExpensesEnv,
    row: Captured,
    unwritten: Sequence[bank_api.OpenLine],
    held: Collection[bank_api.LineKey],
) -> bool:
    """Say whether a line that pays ``row`` is held by another receipt (R-G61).

    A line the receipt refused does not count: it is never proposed for it again, whoever answers.
    """
    return any(_could_pay(env, row, line) and capture_pick.key_of(line) in held for line in unwritten)


async def line_could_pay(env: ExpensesEnv, conn: Conn, row: Captured) -> bool:
    """Say whether a bank line could pay ``row``: meanwhile no cash expense is opened for it (R-G62).

    True when a line not yet in the book fits it and the receipt did not refuse it, whoever holds the
    line: the receipt is proposed it, or shown it in a list, or may still get it.
    """
    unwritten = await capture_store.unwritten_lines(conn, accounts_of(env))
    return any(_could_pay(env, row, line) for line in unwritten)


def _could_pay(env: ExpensesEnv, row: Captured, line: bank_api.OpenLine) -> bool:
    """Say whether ``line`` fits ``row`` and the receipt did not refuse it."""
    fits = capture_pick.fits(line, wanted_of(env, row), env.settings.tip_limit_percent) is not None
    return fits and reconcile.line_key(*capture_pick.key_of(line)) not in row.refused


def _usable(line: bank_api.OpenLine, held: Collection[bank_api.LineKey], refused: Collection[str]) -> bool:
    """Say whether ``line`` may be proposed: no receipt holds it, nobody refused it (E-D877)."""
    key = capture_pick.key_of(line)
    return key not in held and reconcile.line_key(*key) not in refused


async def _open(env: ExpensesEnv, task: TaskContext, invoice_id: int) -> None:
    """Transaction A: the expense with its payment, its book row and the bank link, or none of them."""
    async with task.transaction() as conn:
        row = await capture_store.get(conn, invoice_id, lock=True)
        if row is None or row.state != "ready" or await _already_there(env, task, conn, row):
            return
        waiting = await _cash_waits(env, conn, row)
        if waiting is not None:
            await capture_store.save(conn, waiting)
            return
        payment = await _payment(env, conn, row)
        if payment is not None:
            await _create(env, task, conn, row, payment)
        elif _in_cash(row):
            # Nothing was taken from the person: the receipt looks for its payment again, unsaid.
            await capture_store.save(conn, _waiting_untold(row))
        else:
            await _back_to_waiting(task, conn, row, capture_store.TAKEN)


async def _already_there(env: ExpensesEnv, task: TaskContext, conn: Conn, row: Captured) -> bool:
    """Close ``row`` when Gastos has its document, or set it waiting behind an expense that awaits it."""
    ceiling = capture_pick.ceiling(row.total, env.settings.tip_limit_percent)
    if await capture_store.in_gastos(conn, row.ruc, row.doc, row.currency, row.total, ceiling):
        await capture_store.save(conn, replace(row, state="known", line=None, tapped=False))
        if row.tapped:
            await task.notify(conn, _person(task, row), _ALREADY, kind=row.kind, doc=row.doc)
        return True
    if await asyncio.to_thread(drive.photo_only, env.data_dir, row.invoice_id):
        return False
    awaited = await capture_store.awaiting_invoice(conn, row, ceiling)
    if awaited is None:
        return False
    await _back_to_waiting(task, conn, row, _AWAITED, awaited=awaited)
    return True


def _in_cash(row: Captured) -> bool:
    """Say whether ``row`` is opened on a person's word that it was paid in cash; a line wins (R-G62)."""
    return row.cash and row.line is None


async def _cash_waits(env: ExpensesEnv, conn: Conn, row: Captured) -> Captured | None:
    """Return ``row`` set waiting, unsaid, when its cash expense may not open now; else None (R-G62).

    That is while a bank line could pay it, or while the book has a row that could be the payment and
    the receipt was not last told GA-627, which names it (R-G61).
    """
    if not _in_cash(row):
        return None
    if await line_could_pay(env, conn, row):
        return _waiting_untold(row)
    if row.told == capture_store.IN_BOOK:
        return None
    ceiling = capture_pick.ceiling(row.total, env.settings.tip_limit_percent)
    if await capture_store.book_payment(conn, row.currency, row.total, ceiling, row.issued_on) is None:
        return None
    return _waiting_untold(row)


def _waiting_untold(row: Captured) -> Captured:
    """Return ``row`` waiting again after a cash opening that could not be made (R-G62).

    Its told text is cleared: the opening says nothing, so the minute task must say the waiting text
    again (now naming a book row typed since) unless it asks about a line first. With the old text kept
    the person would hear nothing more and take the expense for registered.
    """
    return replace(row, state="waiting", tapped=False, told=None)


async def _payment(env: ExpensesEnv, conn: Conn, row: Captured) -> _Payment | None:
    """Return what the opening needs, or None when a part of it is missing.

    That is the vendor, the category and the money: the row's bank line, still free, or for cash the
    receipt's currency.
    """
    vendor = await catalog.vendor_by_ruc(conn, rights.OWNER_AREAS, row.ruc)
    # A ready row always has its category and its line or the word "cash"; one without them is asked
    # again like a lost line.
    if vendor is None or row.category_id is None:
        return None
    if row.line is not None:
        paid = await _paid_by_line(env, conn, row, row.line)
    else:
        paid = _paid_in_cash(env, row) if row.cash else None
    return None if paid is None else _Payment(paid, row.line, vendor, row.category_id)


async def _paid_by_line(env: ExpensesEnv, conn: Conn, row: Captured, key: bank_api.LineKey) -> _Paid | None:
    """Return the money of the bank line ``key``, or None when it is no longer free or no longer fits.

    A line a person named by hand need not fit: it pays with its own amount on its own day (R-G65).
    """
    accounts = accounts_of(env)
    for line in await capture_store.unwritten_lines(conn, accounts):
        if capture_pick.key_of(line) != key:
            continue
        tip = _tip_of(env, row, line)
        if tip is None:
            return None
        return _Paid(line.line.amount, line.line.day, accounts[line.code], tip)
    return None


def _tip_of(env: ExpensesEnv, row: Captured, line: bank_api.OpenLine) -> Decimal | None:
    """Return the tip with which ``line`` pays ``row``, or None when it may not be its payment.

    A line named by hand has no tip, whatever its amount: nobody said the difference is one (R-G65).
    It may be of an account of the receipt's currency or of another one (R-G67).
    """
    wanted = wanted_of(env, row)
    if row.by_hand:
        named = any(capture_pick.by_hand(line, asked) for asked in (wanted, other_wanted_of(env, row)))
        return Decimal(0) if named else None
    return capture_pick.fits(line, wanted, env.settings.tip_limit_percent)


def _paid_in_cash(env: ExpensesEnv, row: Captured) -> _Paid | None:
    """Return the receipt's total paid in cash on its date, or None when its currency is not known (R-G62).

    No bank line can show a cash tip, so none is written.
    """
    if row.currency not in ("PEN", "USD"):
        return None
    account = account_of(env.settings, CASH_CODE, "PEN" if row.currency == "PEN" else "USD")
    return _Paid(row.total, row.issued_on, account)


async def _create(env: ExpensesEnv, task: TaskContext, conn: Conn, row: Captured, payment: _Payment) -> None:
    """Create the expense with its one payment and save ``row`` as opened.

    The payment is in its account's currency. The receipt keeps its own, in which its invoice is then
    filed (R-G67); one of unknown currency takes the account's. A payment from a bank account also
    expects its proof, which is never required; one in cash expects none (R-G69).
    """
    paid = payment.paid
    account = paid.account
    expense, _ = await api.create_expense(
        conn,
        rights.OWNER_AREAS,
        env,
        person=_person(task, row),
        opened_at=datetime.combine(paid.day, _PAID_AT, env.tz),
        party_id=payment.vendor.id,
        short_name=api.short_name(payment.vendor.short_name),
        category_id=payment.category_id,
        payment=NewPayment(
            paid.amount, account.currency, paid.day, account, proof_ext=None, tip=paid.tip or None
        ),
        now=task.now(),
    )
    if account.code != CASH_CODE:
        await changes.expect_document(
            conn, expense.id, "payment_proof", None, actor=_person(task, row), now=task.now()
        )
    if payment.key is not None:
        book_row = (await expenses.book_rows(conn, expense.id))[0]
        if not await bank_api.link_line(conn, payment.key, book_row.id):
            raise LineTaken(f"receipt {row.invoice_id}: its bank line was linked meanwhile")
    currency = row.currency or account.currency
    opened = replace(row, state="opened", expense_id=expense.id, currency=currency, tapped=False)
    await capture_store.save(conn, opened)


async def _back_to_waiting(
    task: TaskContext, conn: Conn, row: Captured, text_id: str, *, awaited: Awaited | None = None
) -> None:
    """Save ``row`` as waiting with no line; the person who tapped is told why with ``text_id``, once.

    ``awaited`` is the expense GA-616 names, kept on the row with that text (R-G68). The text carries no
    "No es un gasto": the person had just asked to register the receipt.
    """
    waiting = replace(row, state="waiting", line=None, tapped=False)
    if row.tapped:
        await task.notify(
            conn,
            _person(task, row),
            text_id,
            kind=row.kind,
            doc=row.doc,
            issuer=row.issuer_name or row.ruc,
            total=capture_pick.total_text(row.total, row.currency),
            number=awaited.number if awaited else "",
        )
        waiting = replace(waiting, told=text_id)
        if awaited is not None:
            waiting = replace(waiting, asked_expense=awaited.expense_id)
    await capture_store.save(conn, waiting)


async def _file_invoice(env: ExpensesEnv, task: TaskContext, invoice_id: int) -> Captured | None:
    """Transaction B: the receipt's PDF becomes the expense's invoice, its photos and XML go with it.

    Return the opened row; None when the receipt is not opened. With no PDF the photo stands in and the
    invoice stays missing (D260). A receipt whose expense has its invoice, from this filing or another
    path's, is marked: the files it left in the tray are moved out by the capture task, which passes
    over the ones the expense holds (E-D882). The caller holds ``env.lock``, as ``api.file_document``
    asks.
    """
    async with task.transaction() as conn:
        row = await capture_store.get(conn, invoice_id, lock=True)
        if row is None or row.state != "opened" or row.expense_id is None:
            return None
        expense = await expenses.get(conn, row.expense_id)
        if expense is None or not drive.lacks_invoice(expense):
            if expense is not None and expense.invoice_state == "filed":
                await capture_store.mark_move(conn, invoice_id)
            return row
        if await _file_pdf(env, task, conn, row, expense):
            await _file_rest(env, task, conn, row, expense)
        else:
            await capture_store.mark_move(conn, invoice_id)
        return row


async def _file_pdf(env: ExpensesEnv, task: TaskContext, conn: Conn, row: Captured, expense: Expense) -> bool:
    """File the receipt's PDF as the expense's invoice; False when the expense keeps another one (R-G40).

    The Drive file the reader uploaded is moved into the expense's folder (E-D882); Gastos's copy of the
    PDF is uploaded only when that file cannot be moved. With neither, nothing is filed (D260).
    """
    data = await asyncio.to_thread(drive.read_captured, env.data_dir, row.invoice_id)
    source = _first(await _reader_files(env, conn, row.invoice_id), capture_lookup.PDF_KIND)
    if data is None and source is None:
        return True
    try:
        await api.file_document(
            conn,
            rights.OWNER_AREAS,
            env,
            person=_person(task, row),
            expense_id=expense.id,
            kind="invoice",
            label=None,
            data=data,
            ext="pdf",
            mime="application/pdf",
            invoice=(row.kind, row.doc, row.total, row.currency),
            now=task.now(),
            move_from=source,
        )
    except api.InvoiceAlreadyFiled:
        # Another path filed it since the opening: the receipt's other files are not that invoice's.
        return False
    except api.NoFileToSave:
        # The reader's PDF is gone from Drive and Gastos has no copy: as a receipt with no PDF (D260).
        pass
    return True


async def _reader_files(env: ExpensesEnv, conn: Conn, invoice_id: int) -> list[CapturedDriveFile]:
    """Return the Drive files the reader uploaded for the receipt that Gastos may move (E-D882)."""
    files = await capture_lookup.drive_files(conn, invoice_id)
    return [file for file in files if drive.may_move(env.settings, file)]


def _first(files: Sequence[CapturedDriveFile], kind: str) -> CapturedDriveFile | None:
    """Return the first of ``files`` of that kind, or None."""
    return next((file for file in files if file.kind == kind), None)


@dataclass(frozen=True)
class _Extra:
    """A file of the receipt that goes with its invoice: a photo or the XML (E-D882).

    ``source`` is the reader's Drive file, to move; ``data`` is Gastos's own copy, to upload when there is
    no such file or it cannot be moved. One of the two is always there.
    """

    label: str | None
    name: str
    ext: str
    source: CapturedDriveFile | None
    data: bytes | None = None


async def _extras(env: ExpensesEnv, conn: Conn, row: Captured, expense: Expense) -> list[_Extra]:
    """Return the receipt's photos and XML that the expense does not hold yet, photos first (E-D882).

    A photo is named after its place among the receipt's photos, so a repeated run asks for the same
    name. Gastos's copy of the photo, which only a receipt with no PDF has (D260), backs the first one,
    and only while the expense carries no photo: it is never uploaded twice.
    """
    files = await _reader_files(env, conn, row.invoice_id)
    documents = await expenses.documents(conn, expense.id)
    copy = None
    if not any(document.label == names.PHOTO_LABEL for document in documents):
        copy = await asyncio.to_thread(drive.read_captured_photo, env.data_dir, row.invoice_id)
    photos = {file.position: file for file in files if file.kind == capture_lookup.PHOTO_KIND}
    extras = []
    for position in sorted({0, *photos} if copy is not None else photos):
        data, ext = copy if copy is not None and position == 0 else (None, _READER_PHOTO_EXT)
        name = names.photo_file_name(row.doc, position + 1, ext)
        extras.append(_Extra(names.PHOTO_LABEL, name, ext, photos.get(position), data))
    xml = _first(files, capture_lookup.XML_KIND)
    if xml is not None:
        # Labelled by its own name, as a file that came by mail is.
        extras.append(_Extra(names.clean_label(PurePath(xml.name).stem) or None, xml.name, _XML_EXT, xml))
    held = {document.file_id for document in documents}
    return [extra for extra in extras if extra.source is None or extra.source.file_id not in held]


async def _file_rest(
    env: ExpensesEnv, task: TaskContext, conn: Conn, row: Captured, expense: Expense
) -> None:
    """File the receipt's photos and XML on the expense, each once (E-D882, D260).

    The reader's Drive file moves into the expense's folder, a photo as ``Foto_<document>.jpg``, the XML
    under its own name; a photo keeps the label that says it stands in for a missing PDF. A file that is
    gone, or that Drive refuses to move, is left out and nothing is raised: raised, it would undo the
    invoice filed in the same transaction on every run. A failure a retry may fix is raised, as is a
    sign-in the account needs. The caller holds ``env.lock``.
    """
    refused = []
    for extra in await _extras(env, conn, row, expense):
        try:
            await api.file_document(
                conn,
                rights.OWNER_AREAS,
                env,
                person=_person(task, row),
                expense_id=expense.id,
                kind="other",
                label=extra.label,
                data=extra.data,
                ext=extra.ext,
                mime=drive.mime_of(extra.ext),
                invoice=None,
                now=task.now(),
                move_from=extra.source,
                file_name=extra.name,
            )
        except api.NoFileToSave:
            logger.debug("receipt %s: %s is gone from Drive, not filed", row.invoice_id, extra.name)
        except SignInNeeded:
            raise
        except StorageRefused:
            refused.append(extra.name)
    if refused:
        logger.warning("receipt %s: Drive refused its files %s; not filed", row.invoice_id, refused)


async def _has_photo(conn: Conn, expense_id: int) -> bool:
    """Say whether the expense carries the photo that stands in for its PDF (D260)."""
    return any(d.label == names.PHOTO_LABEL for d in await expenses.documents(conn, expense_id))


async def _tell(env: ExpensesEnv, task: TaskContext, invoice_id: int) -> None:
    """Transaction C: say where the expense is once its row is in the sheet, and close the receipt."""
    async with task.transaction() as conn:
        row = await capture_store.get(conn, invoice_id, lock=True)
        if row is None or row.state != "opened" or row.expense_id is None:
            return
        expense = await expenses.get(conn, row.expense_id)
        rows = await expenses.book_rows(conn, row.expense_id)
        # A row that left the book or is held was told to the owner by GA-021 or GA-056: nothing is added.
        if (
            expense is None
            or await _row_left(conn, rows)
            or await _told(env, task, conn, row, expense, rows[0])
        ):
            await capture_store.save(conn, replace(row, state="done"))


async def _row_left(conn: Conn, rows: list[BookRow]) -> bool:
    """Say whether the expense's first book row will never be in the sheet as the bot wrote it."""
    if not rows or rows[0].state == "gone":
        return True
    return rows[0].state == "pending" and await book.is_held(conn, rows[0].id)


async def _told(
    env: ExpensesEnv, task: TaskContext, conn: Conn, row: Captured, expense: Expense, book_row: BookRow
) -> bool:
    """Send GA-617, or GA-618 without the invoice, once the folder and the sheet row exist; say if sent.

    GA-652 in place of GA-617 when the payment is in another currency than the invoice (R-G67). Each
    carries two links, the expense's folder and then the book its row is in (R-G60, E-D861). An expense
    that expects its payment proof is then asked for it (R-G69) and, after a payment named by hand, one
    paid above its invoice is offered its tip (R-G66).
    """
    if expense.folder_id is None or book_row.state != "present":
        return False
    payment = (await expenses.payments(conn, expense.id))[0]
    vendor, _ = await queries.labels(conn, expense)
    book_id = book_row.spreadsheet_id or env.settings.book.spreadsheet_id
    links = (
        Link(title=task.texts[PIECES["open_folder"]], url=drive_links.folder_url(expense.folder_id)),
        Link(title=task.texts[PIECES["open_book"]], url=drive_links.spreadsheet_url(book_id)),
    )
    await task.notify_links(
        conn,
        _person(task, row),
        _closing(row, expense, payment, photo=await _has_photo(conn, expense.id)),
        links,
        record=expense.number,
        kind=row.kind,
        doc=row.doc,
        # Only GA-652 names the invoice's total.
        total=capture_pick.total_text(row.total, row.currency),
        vendor=vendor,
        path=drive.shown_path(expense),
        account=_account_shown(env, payment),
        paid=shown_date(task.settings, payment.paid_on),
        amount=names.money(payment.amount, payment.currency),
        row=book_row.sheet_row,
        concept=book.concept_of(expense),
    )
    await capture_proof.offer(task, conn, expense.id, _person(task, row))
    if row.by_hand:
        await capture_tip.offer(task, conn, expense.id, _person(task, row))
    return True


def _closing(row: Captured, expense: Expense, payment: Payment, *, photo: bool) -> str:
    """Return the text that closes an opening.

    GA-713 when the receipt's photo stands in for its PDF (D260). GA-618 when no invoice was filed.
    GA-652, which also names the invoice's total, when the payment is
    in another currency than the receipt's (R-G67). Else GA-617.
    """
    if expense.invoice_state == "missing":
        return _OPENED_WITH_PHOTO if photo else _OPENED_NO_INVOICE
    if row.currency is not None and payment.currency != row.currency:
        return _OPENED_OTHER
    return _OPENED


def _account_shown(env: ExpensesEnv, payment: Payment) -> str:
    """Return how the message names what paid: cash by its name alone, a bank account with its currency.

    A bank account is looked up whether it is active or not: one switched off since the opening is
    still told.
    """
    if payment.account_code == CASH_CODE:
        return account_of(env.settings, CASH_CODE, "PEN" if payment.currency == "PEN" else "USD").name
    account = next(a for a in env.settings.accounts if a.code == payment.account_code)
    return account_title(account)


def _person(task: TaskContext, row: Captured) -> str:
    """Return who the receipt's work is done for: the person it was asked to, else the owner."""
    return row.person or task.owner
