"""Open the expense of one ready captured receipt, file its PDF and tell the person (R-G57 to R-G61).

The work is three transactions, so a failure between them is finished by the next call and never makes
a second expense, book row or message: the opening (expense, payment, book row and bank link, or
nothing), the PDF on Drive, and the message once the row is in the sheet. After the opening only the
expenses tables, the receipt's row and Gastos's own copy of the PDF are read, never capture's.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, replace
from datetime import datetime, time
from decimal import Decimal
from typing import Any

from psycopg import AsyncConnection

from invoicebot.kernel import drive_links
from invoicebot.kernel.registry import TaskContext
from invoicebot.kernel.report_format import shown_date
from invoicebot.modules.bank import api as bank_api
from invoicebot.modules.catalog import api as catalog
from invoicebot.modules.expenses import (
    after,
    api,
    book,
    book_owner,
    capture_pick,
    capture_store,
    drive,
    expenses,
    names,
    queries,
    rights,
)
from invoicebot.modules.expenses.capture_store import Captured
from invoicebot.modules.expenses.format import account_title
from invoicebot.modules.expenses.records import BookRow, Expense, ExpensesEnv, NewPayment
from invoicebot.modules.expenses.settings import Account

Conn = AsyncConnection[Any]

_ALREADY = "GA-626"
_AWAITED = "GA-616"
_TAKEN = "GA-625"
_OPENED = "GA-617"
_OPENED_NO_INVOICE = "GA-618"
#: An expense opened from a bank line belongs to the month of the payment (E-D839); noon keeps the day
#: in every time zone.
_PAID_AT = time(12)


class LineTaken(Exception):
    """The receipt's bank line was linked to another book row inside the opening; nothing was written."""


@dataclass(frozen=True)
class _Payment:
    """What the opening is made of: the bank line with its key, tip and account, the vendor, the category."""

    line: bank_api.OpenLine
    key: bank_api.LineKey
    tip: Decimal
    account: Account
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


async def _open(env: ExpensesEnv, task: TaskContext, invoice_id: int) -> None:
    """Transaction A: the expense with its payment, its book row and the bank link, or none of them."""
    async with task.transaction() as conn:
        row = await capture_store.get(conn, invoice_id, lock=True)
        if row is None or row.state != "ready" or await _already_there(env, task, conn, row):
            return
        payment = await _payment(env, conn, row)
        if payment is None:
            await _back_to_waiting(task, conn, row, _TAKEN)
            return
        await _create(env, task, conn, row, payment)


async def _already_there(env: ExpensesEnv, task: TaskContext, conn: Conn, row: Captured) -> bool:
    """Close ``row`` when Gastos has its document, or set it waiting behind an expense that awaits it."""
    ceiling = capture_pick.ceiling(row.total, env.settings.tip_limit_percent)
    if await capture_store.in_gastos(conn, row.ruc, row.doc, row.currency, row.total, ceiling):
        await capture_store.save(conn, replace(row, state="known", line=None, tapped=False))
        if row.tapped:
            await task.notify(conn, _person(task, row), _ALREADY, kind=row.kind, doc=row.doc)
        return True
    awaited = await capture_store.awaiting_invoice(
        conn, row.ruc, row.currency, row.total, ceiling, row.refused_expenses
    )
    if awaited is None:
        return False
    await _back_to_waiting(task, conn, row, _AWAITED, number=awaited.number)
    return True


async def _payment(env: ExpensesEnv, conn: Conn, row: Captured) -> _Payment | None:
    """Return what the opening needs, or None when the line is no longer free or the vendor is gone."""
    limit = env.settings.tip_limit_percent
    codes = capture_pick.codes_for(env.settings.accounts, row.currency)
    wanted = capture_pick.Wanted(row.total, row.issued_on, codes)
    accounts = {account.code: account for account in env.settings.accounts}
    vendor = await catalog.vendor_by_ruc(conn, rights.OWNER_AREAS, row.ruc)
    # A ready row always has its line and category; one without them is asked again like a lost line.
    if vendor is None or row.line is None or row.category_id is None:
        return None
    for line in await capture_store.unwritten_lines(conn, accounts):
        if capture_pick.key_of(line) != row.line or capture_pick.under_question(line):
            continue
        tip = capture_pick.fits(line, wanted, limit)
        if tip is None:
            return None
        return _Payment(line, row.line, tip, accounts[line.code], vendor, row.category_id)
    return None


async def _create(env: ExpensesEnv, task: TaskContext, conn: Conn, row: Captured, payment: _Payment) -> None:
    paid = payment.line.line
    account = payment.account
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
            paid.amount, account.currency, paid.day, account, proof_ext=None, tip=payment.tip or None
        ),
        now=task.now(),
    )
    book_row = (await expenses.book_rows(conn, expense.id))[0]
    if not await bank_api.link_line(conn, payment.key, book_row.id):
        raise LineTaken(f"receipt {row.invoice_id}: its bank line was linked meanwhile")
    opened = replace(row, state="opened", expense_id=expense.id, currency=account.currency, tapped=False)
    await capture_store.save(conn, opened)


async def _back_to_waiting(
    task: TaskContext, conn: Conn, row: Captured, text_id: str, *, number: str = ""
) -> None:
    """Save ``row`` as waiting with no line; the person who tapped is told why with ``text_id``, once.

    ``number`` is the expense GA-616 names.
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
            number=number,
        )
        waiting = replace(waiting, told=text_id)
    await capture_store.save(conn, waiting)


async def _file_invoice(env: ExpensesEnv, task: TaskContext, invoice_id: int) -> Captured | None:
    """Transaction B: Gastos's copy of the PDF becomes the expense's invoice; return the opened row.

    None when the receipt is not opened. The caller holds ``env.lock``, as ``api.file_document`` asks.
    """
    async with task.transaction() as conn:
        row = await capture_store.get(conn, invoice_id, lock=True)
        if row is None or row.state != "opened" or row.expense_id is None:
            return None
        data = await asyncio.to_thread(drive.read_captured, env.data_dir, invoice_id)
        expense = await expenses.get(conn, row.expense_id)
        if data is None or expense is None or not drive.lacks_invoice(expense):
            return row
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
            )
        except api.InvoiceAlreadyFiled:
            # Another path filed it since the opening: the expense keeps that one (R-G40).
            return row
        return row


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
    """Send GA-617, or GA-618 without the invoice, once the folder and the sheet row exist; say if sent."""
    if expense.folder_id is None or book_row.state != "present":
        return False
    payment = (await expenses.payments(conn, expense.id))[0]
    account = next(a for a in env.settings.accounts if a.code == payment.account_code)
    vendor, _ = await queries.labels(conn, expense)
    await task.notify(
        conn,
        _person(task, row),
        _OPENED_NO_INVOICE if expense.invoice_state == "missing" else _OPENED,
        record=expense.number,
        kind=row.kind,
        doc=row.doc,
        vendor=vendor,
        path=drive.shown_path(expense),
        account=account_title(account),
        paid=shown_date(task.settings, payment.paid_on),
        amount=names.money(payment.amount, payment.currency),
        row=book_row.sheet_row,
        concept=book.concept_of(expense),
        folder_url=drive_links.folder_url(expense.folder_id),
        book_url=drive_links.spreadsheet_url(book_row.spreadsheet_id or env.settings.book.spreadsheet_id),
    )
    return True


def _person(task: TaskContext, row: Captured) -> str:
    """Return who the receipt's work is done for: the person it was asked to, else the owner."""
    return row.person or task.owner
