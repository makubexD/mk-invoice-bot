"""Decide each captured company receipt: open its expense, ask about its payment, or wait (R-G57 to R-G64).

One run takes the new receipts, decides every open one while it holds the env lock, so the sync task
cannot link a bank line in between, and then opens the ready ones and files the ones that are certainly
the invoice of an expense that waits. A receipt that waits is told why, once. Every question and
waiting text ends with "No es un gasto", the button that drops the receipt (R-G68). Last, the files
left in the tray leave it: those of a receipt that is no expense, and those of one whose expense has
its invoice from elsewhere or carries Gastos's copy of its photo, go to ``00_No es gasto``, or to the
bin when that expense holds the same bytes (E-D882). The files of a receipt made out to another buyer,
which Gastos never takes, go to ``00_No es gasto`` too.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from decimal import Decimal
from typing import Any, Final, TypedDict, Unpack

from psycopg import AsyncConnection

from invoicebot.channels.base import BUTTON_DESCRIPTION_MAX, Button
from invoicebot.kernel import capture_lookup
from invoicebot.kernel.live_settings import LiveSettings
from invoicebot.kernel.log import error_where
from invoicebot.kernel.registry import TaskContext, TaskDegraded
from invoicebot.kernel.report_format import shown_date
from invoicebot.modules.bank import api as bank_api
from invoicebot.modules.catalog import api as catalog
from invoicebot.modules.expenses import (
    capture_attach,
    capture_late,
    capture_open,
    capture_pick,
    capture_store,
    capture_take,
    changes,
    drive,
    invoices,
    mail_proof,
    names,
    queries,
    reconcile,
    rights,
    screens,
)
from invoicebot.modules.expenses.candidates import Candidate
from invoicebot.modules.expenses.capture_store import Awaited, Captured
from invoicebot.modules.expenses.format import account_title, cut
from invoicebot.modules.expenses.records import BookRow, ExpensesEnv
from invoicebot.modules.expenses.settings import Account
from invoicebot.modules.expenses.texts_es import PIECES

Conn = AsyncConnection[Any]

logger = logging.getLogger(__name__)

_ASK: Final = "GA-612"
_ASK_TIP: Final = "GA-613"
_NO_RUC: Final = "GA-619"
_AWAITED: Final = capture_store.ATTACH_BY_HAND
_NO_STATEMENT: Final = "GA-623"
#: No bank line fits the receipt: the text that carries "Elegir el pago" and the cash buttons (R-G65).
NO_PAYMENT: Final = "GA-615"
#: GA-615 for a person who does not see the bank's lines: the cash buttons alone (R-G65).
_NO_PAYMENT_NO_BANK: Final = "GA-647"
#: The list of the lines that fit a receipt, of its exact total or, GA-637, with a tip (R-G64).
_LIST: Final = "GA-636"
_LIST_TIP: Final = "GA-637"
#: With one of these as the last text told, the person already knows no payment was found. GA-624 and
#: GA-625 only answered a tap on a question: once the statements are in, one of these follows them.
_TOLD_NO_PAYMENT: Final = frozenset({NO_PAYMENT, _NO_PAYMENT_NO_BANK, capture_store.IN_BOOK})
#: The texts that carry the cash buttons (R-G62): a tap stands only on a receipt last told one of them.
CASH_TEXTS: Final = frozenset({_NO_STATEMENT, NO_PAYMENT, _NO_PAYMENT_NO_BANK, capture_store.IN_BOOK})
#: GA-623 is said after one of these as the last text told: nothing yet, or a text about the expense that
#: waited (GA-634 answered "No, es otro gasto"). After GA-624 or GA-625 it is not: they said it waits.
_BEFORE_NO_STATEMENT: Final = frozenset({None, _AWAITED, capture_store.EXPENSE_QUESTION, "GA-634"})
#: The catalog parties an expense may be opened for, and the category purposes it may take.
_PAYEE_KINDS: Final = frozenset({"supplier", "vendor"})
_PURPOSES: Final = ("catalog", "expenses")
#: A receipt in one of these states may still take a bank line as its payment.
_SEEKING: Final = frozenset({"waiting", "asked", "ready"})
#: Deciding holds the env lock, and so the sync task: a decide phase longer than this is logged.
_SLOW_SECONDS: Final = 5.0


class ReceiptValues(TypedDict):
    """What every text about a receipt names of it."""

    kind: str
    doc: str
    issuer: str
    total: str
    date: str


class BookRowValues(TypedDict):
    """What GA-627 names of the book row that could already be a receipt's payment."""

    amount: str
    paid: str
    row: int


class _WaitingValues(TypedDict, total=False):
    """What a waiting text names besides the receipt.

    The expense it may be of, the book row found, or how many bank lines fit it.
    """

    number: str
    amount: str
    paid: str
    row: int
    count: int


@dataclass(frozen=True)
class _Todo:
    """What is left for a receipt once the lock is released: open its expense, or file it on one (R-G63)."""

    invoice_id: int
    #: The expense that waits for this receipt as its invoice, when nothing is in doubt; else None.
    attach_to: int | None = None


@dataclass(frozen=True)
class _Proposal:
    """A waiting receipt with the line picked as its payment and what the pick was made among."""

    row: Captured
    wanted: capture_pick.Wanted
    pick: capture_pick.Pick
    unwritten: Sequence[bank_api.OpenLine]
    #: Every other receipt that still has work to do.
    others: Sequence[Captured]


async def run(env: ExpensesEnv, task: TaskContext) -> None:
    """Take the new receipts, decide every open one, then open or file what was decided (R-G57 to R-G63).

    Nothing is read while the company's RUC is not configured. One receipt that cannot be opened or
    filed never stops the others. Last, the files the marked receipts left in the tray leave it, and
    so do those of the receipts made out to another buyer (E-D882).

    Raises:
        TaskDegraded: at the end, when a receipt was left for the next run: by Drive, the sheet, a
            bank line taken meanwhile, or an error nobody expected.
    """
    if not env.company_ruc:
        return
    await capture_take.take(env, task)
    async with env.lock:
        todo = await _decide_each(env, task)
    # The opening and the filing take the lock themselves, so they run after it is released.
    left: list[str] = []
    for item in todo:
        try:
            if item.attach_to is None:
                await capture_open.open_ready(env, task, item.invoice_id)
            else:
                await capture_attach.attach(env, task, item.invoice_id, item.attach_to, person=None)
        except Exception as err:  # one receipt that fails, whatever the reason, must not starve the next
            left.append(f"{item.invoice_id} ({type(err).__name__} at {error_where(err)})")
    for invoice_id in await capture_late.waiting(task):
        try:
            await capture_late.attach(env, task, invoice_id)
        except Exception as err:  # as above: one failure leaves the PDF for the next run
            left.append(f"{invoice_id} ({type(err).__name__} at {error_where(err)})")
    left += await mail_proof.sweep(env, task)
    left += await _tell_unseen_payments(task)
    left += await _move_no_expense(env, task)
    left += await _move_foreign(env, task)
    if left:
        logger.warning("captured receipts left for the next run: %s", ", ".join(left))
        raise TaskDegraded(f"{len(left)} captured receipt(s) left for the next run")


async def _tell_unseen_payments(task: TaskContext) -> list[str]:
    """Tell who said the bank paid a receipt, once, when its statements show no such payment (R-G76).

    The statements of the payment's months must all be in (R-G60) and no bank line hold its book row.
    Each receipt is its own transaction with its row held, and the unlinked test is read again under
    that hold. Returns the receipts left for the next run, each with why.
    """
    async with task.transaction() as conn:
        invoice_ids = [row.invoice_id for row, _, _ in await capture_store.bank_paid_unlined(conn)]
    left: list[str] = []
    for invoice_id in invoice_ids:
        try:
            async with task.transaction() as conn:
                await _tell_unseen(task, conn, invoice_id)
        except Exception as err:  # as in ``run``: one receipt that fails must not starve the next
            left.append(f"{invoice_id} ({type(err).__name__} at {error_where(err)})")
    return left


async def _tell_unseen(task: TaskContext, conn: Conn, invoice_id: int) -> None:
    """Send GA-723 for one receipt still unlinked with its months in; the owner if the sender lost Gastos."""
    months_in = await _months_in(conn)
    for row, number, paid_on in await capture_store.bank_paid_unlined(conn, invoice_id):
        if row.bank_account is None:
            continue
        if not capture_pick.covered(paid_on, (row.bank_account,), months_in):
            return
        person = row.person or task.owner
        if person != task.owner and person not in await task.holders(conn, rights.AREA):
            person = task.owner
        about = receipt_values(task.settings, row)
        await task.notify(conn, person, capture_store.NOT_IN_STATEMENT, number=number, **about)
        await capture_store.save(conn, replace(row, told=capture_store.NOT_IN_STATEMENT))
        return


async def _move_no_expense(env: ExpensesEnv, task: TaskContext) -> list[str]:
    """Clear the tray of the files of every marked receipt (E-D882, R-G57, R-G68).

    Marked is a receipt that is no expense, and one whose expense has its invoice from elsewhere or
    carries Gastos's copy of its photo.
    Returns the receipts left for the next run, each with why. The mark is the retry: it stays while
    Drive fails. The receipt's answer is never changed.
    """
    async with task.transaction() as conn:
        invoice_ids = await capture_store.to_move(conn)
    left: list[str] = []
    for invoice_id in invoice_ids:
        try:
            # The lock is what keeps a person, or the daily search, from filing this receipt's PDF
            # on an expense (R-G20) between the read and the move: that path holds no captured row.
            async with env.lock, task.transaction() as conn:
                await _move_files(env, conn, invoice_id)
        except Exception as err:  # as in ``run``: one receipt that fails must not starve the next
            left.append(f"{invoice_id} ({type(err).__name__} at {error_where(err)})")
    return left


async def _move_files(env: ExpensesEnv, conn: Conn, invoice_id: int) -> None:
    """Take one marked receipt's files out of the tray with its row held, then clear its mark (E-D882).

    Only the files Gastos' own account uploaded, and none that an expense's document holds: that file
    is the expense's now. A file whose bytes a file of an expense already holds goes to the bin,
    every other one to ``00_No es gasto``. With nothing left over, Drive is not called. The caller
    holds the env lock and the row is held meanwhile, so no path registers the receipt or files its
    PDF on an expense between the read and the move.
    """
    row = await capture_store.lock_move(conn, invoice_id)
    if row is None:
        return
    left_over = await _left_over(env, conn, invoice_id)
    copies = await _held_copies(env, conn, row, left_over)
    await drive.bin_copies(env.folders, copies)
    files = [file for file in left_over if file not in copies]
    if files:
        await drive.move_no_expense(env.folders, env.settings.facturas_folder_id, row.issued_on, files)
    await capture_store.clear_move(conn, invoice_id)


async def _left_over(env: ExpensesEnv, conn: Conn, invoice_id: int) -> list[capture_lookup.CapturedDriveFile]:
    """Return the receipt's files that Gastos may take out of the tray (E-D882).

    Those its own account uploaded, without any that is the file of an expense's document or that
    another receipt, neither cancelled nor failed, also lists.
    """
    own = [
        file
        for file in await capture_lookup.drive_files(conn, invoice_id)
        if drive.may_move(env.settings, file)
    ]
    ids = [file.file_id for file in own]
    kept = await capture_store.expense_files(conn, ids) | await capture_lookup.shared_file_ids(
        conn, invoice_id, ids
    )
    return [file for file in own if file.file_id not in kept]


async def _held_copies(
    env: ExpensesEnv, conn: Conn, row: Captured, files: Sequence[capture_lookup.CapturedDriveFile]
) -> list[capture_lookup.CapturedDriveFile]:
    """Return the left-over ``files`` that may go to the bin: an expense holds their bytes (E-D882).

    None of a dropped receipt: a person said it is no expense, so its files are kept, in
    ``00_No es gasto``, whatever an expense holds (R-G68).
    """
    if not files or row.state == "dropped":
        return []
    held_files = await capture_store.held_files(conn, row)
    return await drive.held_copies(env.folders, files, held_files)


async def _move_foreign(env: ExpensesEnv, task: TaskContext) -> list[str]:
    """Move the files of every receipt that is no expense to ``00_No es gasto`` (E-D882, R-G57).

    Another buyer's, a credit or debit note, or a cancelled one.

    Such a receipt never enters Gastos, so nothing else would take its files out of the tray. Returns
    the receipts left for the next run, each with why: one is recorded only once its files are out,
    so a failure is tried again.
    """
    async with task.transaction() as conn:
        since = await capture_store.since(conn)
        receipts = await capture_lookup.foreign_receipts(conn, env.company_ruc, since)
    left: list[str] = []
    for receipt in receipts:
        try:
            # As for a marked receipt; here no row of Gastos stands for the receipt at all.
            async with env.lock, task.transaction() as conn:
                await _move_foreign_files(env, conn, receipt)
        except Exception as err:  # as in ``run``: one receipt that fails must not starve the next
            left.append(f"{receipt.invoice_id} ({type(err).__name__} at {error_where(err)})")
    return left


async def _move_foreign_files(env: ExpensesEnv, conn: Conn, receipt: capture_lookup.ForeignReceipt) -> None:
    """Move one such receipt's files, then record it, so it is moved once (E-D882).

    As for a marked receipt: only the files Gastos' own account uploaded, and none that is an
    expense's document, which a person's search may have filed (R-G20). Nothing is binned.
    """
    files = await _left_over(env, conn, receipt.invoice_id)
    if files:
        await drive.move_no_expense(env.folders, env.settings.facturas_folder_id, receipt.issued_on, files)
    await capture_store.record_foreign_moved(conn, receipt.invoice_id)


async def _decide_each(env: ExpensesEnv, task: TaskContext) -> list[_Todo]:
    """Decide every open receipt, oldest first, each in its own transaction; return what is left to do.

    The caller holds the env lock meanwhile: a slow pass is logged once, with its count.
    """
    started = time.monotonic()
    async with task.transaction() as conn:
        invoice_ids = [row.invoice_id for row in await capture_store.open_rows(conn)]
    todo = []
    for invoice_id in invoice_ids:
        async with task.transaction() as conn:
            item = await _decide(env, task, conn, invoice_id)
        if item is not None:
            todo.append(item)
    seconds = time.monotonic() - started
    if seconds > _SLOW_SECONDS:
        logger.warning("captured receipts: deciding %d held the lock for %.1f s", len(invoice_ids), seconds)
    return todo


async def _decide(env: ExpensesEnv, task: TaskContext, conn: Conn, invoice_id: int) -> _Todo | None:
    """Decide one receipt with its row locked; return what is left to do for it, None when nothing."""
    row = await capture_store.get(conn, invoice_id, lock=True)
    if row is None:
        return None
    if row.state in ("ready", "opened"):
        return _Todo(invoice_id)
    if row.state not in ("waiting", "asked") or await _now_known(env, conn, row):
        return None
    if await _now_dropped(conn, row) or row.told == _NO_RUC:
        return None
    if row.state == "asked":
        await _release_lost_question(env, task, conn, row)
        return None
    return await _decide_waiting(env, task, conn, row)


async def _now_known(env: ExpensesEnv, conn: Conn, row: Captured) -> bool:
    """Close ``row`` as known when its document reached Gastos another way; say if it did."""
    if not await capture_store.in_gastos(conn, row.ruc, row.doc, row.currency, row.total, _ceiling(env, row)):
        return False
    await capture_store.save(conn, replace(row, state="known", line=None, tapped=False))
    return True


async def _now_dropped(conn: Conn, row: Captured) -> bool:
    """Drop ``row`` when a person said that no receipt of its vendor is an expense; say if it was (R-G68).

    That tap drops every receipt of the vendor that is open then. One taken while it was made, or set
    waiting again after it, is dropped here, with nobody as its person, as one taken later is.
    """
    if not await capture_store.vendor_dropped(conn, row.ruc):
        return False
    await capture_store.save(conn, replace(row, state="dropped", person=None, line=None, tapped=False))
    return True


async def _release_lost_question(env: ExpensesEnv, task: TaskContext, conn: Conn, row: Captured) -> None:
    """Set an asked receipt waiting again when its line is no longer free or its person cannot answer.

    The person is dropped too: one who lost the area would be the only one asked, for ever.
    """
    if await line_still_free(env, conn, row) and await _may_answer(task, conn, row.person):
        return
    await capture_store.save(conn, replace(row, state="waiting", line=None, person=None))


async def line_still_free(env: ExpensesEnv, conn: Conn, row: Captured) -> bool:
    """Say whether the line ``row`` holds is still unwritten and fits it."""
    wanted = capture_open.wanted_of(env, row)
    for line in await capture_store.unwritten_lines(conn, capture_open.accounts_of(env)):
        if capture_pick.key_of(line) == row.line:
            return capture_pick.fits(line, wanted, env.settings.tip_limit_percent) is not None
    return False


async def _may_answer(task: TaskContext, conn: Conn, person: str | None) -> bool:
    return person is not None and (person == task.owner or person in await task.holders(conn, rights.AREA))


async def _decide_waiting(env: ExpensesEnv, task: TaskContext, conn: Conn, row: Captured) -> _Todo | None:
    """Make a waiting receipt ready when it needs no question, else ask its person.

    One held back by an expense that waits for its invoice is settled with that expense (R-G63). One
    that several lines fit is shown them (R-G64). One with no payment to propose is told why it waits,
    once (R-G57, R-G61).
    """
    person = row.sender if row.sender in await task.holders(conn, rights.AREA) else task.owner
    # A receipt with only its photo files nothing on an expense that awaits an invoice (D260).
    photo_only = await asyncio.to_thread(drive.photo_only, env.data_dir, row.invoice_id)
    awaited = None if photo_only else await capture_store.awaiting_invoice(conn, row, _ceiling(env, row))
    if awaited is not None:
        return await _settle_awaited(env, task, conn, row, person, awaited)
    unwritten = await capture_store.unwritten_lines(conn, capture_open.accounts_of(env))
    taken = await capture_store.taken_lines(conn)
    found = capture_open.candidates_of(env, row, unwritten, taken)
    if len(found) > 1:
        await _offer_lines(env, task, conn, row, person, found)
        return None
    if not found:
        # While a line that pays it is held by another receipt, the receipt may still get it: nothing is said.
        if not capture_open.payment_held_elsewhere(env, row, unwritten, taken):
            await _tell_no_payment(env, task, conn, row, person)
        return None
    proposal = await _propose(env, conn, row, found[0], unwritten)
    held = replace(row, person=person, line=capture_pick.key_of(proposal.pick.line))
    category_id = await _category_to_open_alone(env, conn, proposal)
    if category_id is not None:
        await capture_store.save(conn, replace(held, state="ready", category_id=category_id))
        return _Todo(row.invoice_id)
    # One question at a time for each person: the next receipt is asked once this one is answered.
    if not any(other.state == "asked" and other.person == person for other in proposal.others):
        await _ask(env, task, conn, replace(held, state="asked"), proposal.pick)
    return None


async def _settle_awaited(  # six arguments, the lint limit
    env: ExpensesEnv, task: TaskContext, conn: Conn, row: Captured, person: str, awaited: Awaited
) -> _Todo | None:
    """Settle a receipt with the expense of its vendor that waits for its invoice (R-G63).

    With nothing in doubt nothing is said: the pair is returned, to be filed once the lock is released.
    Else GA-631 asks whether it is that expense's, once for each expense, when a button can file it.
    When none can (no currency to file it in, or no copy of the PDF), GA-616 once: attach it by hand.
    GA-616 keeps which expense it named, as GA-631 does: a receipt dropped after it stays out of that
    expense's daily search (R-G68).
    """
    paid = await changes.paid(conn, awaited.expense_id)
    fileable = capture_attach.currency_for(row, paid) is not None
    certain = fileable and await _certain(env, conn, row, awaited)
    asked = row.told == capture_store.EXPENSE_QUESTION and row.asked_expense == awaited.expense_id
    if fileable and asked and not certain:
        return None
    # The copy is read last, and only when what follows depends on it: the env lock is held meanwhile.
    if fileable and await asyncio.to_thread(drive.read_captured, env.data_dir, row.invoice_id) is not None:
        if certain:
            return _Todo(row.invoice_id, awaited.expense_id)
        await _ask_expense(task, conn, row, person, awaited, paid)
    elif row.told != _AWAITED:
        named = replace(row, asked_expense=awaited.expense_id)
        await _say(task, conn, named, person, _AWAITED, number=awaited.number)
    return None


async def _certain(env: ExpensesEnv, conn: Conn, row: Captured, awaited: Awaited) -> bool:
    """Say whether ``row`` is the awaited expense's invoice with nothing in doubt (R-G63).

    R-G20's conditions, its date window among them, and its "no other candidate": no other receipt
    opened that expense, none of the vendor still looks for its payment, and GA-020 has offered no
    other number for it. The mailbox is not read here.
    """
    if row.currency is None or row.issued_on < invoices.searched_from(env, awaited.created_at):
        return False
    # ``certain`` compares the number and the amounts only: the PDF is not read for it.
    unread = Candidate(row.doc, row.kind, row.total, row.currency, b"")
    if not await invoices.certain(conn, awaited.expense_id, unread):
        return False
    if not await invoices.asked_about(conn, awaited.number) <= {row.doc}:
        return False
    if await capture_store.opened_by_another(conn, awaited.expense_id, row.invoice_id):
        return False
    return not any(
        other.invoice_id != row.invoice_id and other.ruc == row.ruc and other.state in _SEEKING
        for other in await capture_store.open_rows(conn)
    )


async def _ask_expense(  # six arguments, the lint limit
    task: TaskContext,
    conn: Conn,
    row: Captured,
    person: str,
    awaited: Awaited,
    paid: Mapping[str, Decimal],
) -> None:
    """Ask whether ``row`` is the invoice of the awaited expense, GA-631, and keep which expense it was.

    Filing changes the expense, so ``person`` is asked only when they created it; else the owner (R-G23).
    """
    arg = f"{row.invoice_id}_{awaited.expense_id}"
    await _say(
        task,
        conn,
        replace(row, asked_expense=awaited.expense_id),
        person if person == awaited.created_by else task.owner,
        capture_store.EXPENSE_QUESTION,
        buttons=(
            screens.button("capexp", task.texts[PIECES["capture_attach"]], arg),
            screens.button("capnoexp", task.texts[PIECES["capture_other"]], arg),
        ),
        number=awaited.number,
        paid=", ".join(names.money(paid[c], c) for c in sorted(paid)) or task.texts[PIECES["no_payments"]],
    )


async def _tell_no_payment(
    env: ExpensesEnv, task: TaskContext, conn: Conn, row: Captured, person: str
) -> None:
    """Tell ``person`` once why a receipt with no payment to propose waits (R-G61).

    GA-623 while a statement the payment could be in is missing. Once they are in, GA-627 when the book
    already has a row that could be the payment, else GA-615. Each carries the cash buttons (R-G62), and
    GA-615 "Elegir el pago" before them (R-G65). That button lists the bank's open lines, which only an
    admin sees (R-G44): anyone else is told GA-647, the same without it.
    """
    buttons = paid_buttons(task.texts, row, env.settings.accounts)
    if not capture_pick.covered(
        row.issued_on, capture_open.wanted_of(env, row).codes, await _months_in(conn)
    ):
        if row.told in _BEFORE_NO_STATEMENT:
            await _say(task, conn, row, person, _NO_STATEMENT, buttons=buttons)
        return
    if row.told in _TOLD_NO_PAYMENT:
        return
    ceiling = _ceiling(env, row)
    payment = await capture_store.book_payment(conn, row.currency, row.total, ceiling, row.issued_on)
    if payment is None and not await _sees_bank(task, conn, person):
        await _say(task, conn, row, person, _NO_PAYMENT_NO_BANK, buttons=buttons)
        return
    if payment is None:
        more = screens.button("capmore", task.texts[PIECES["capture_pick"]], f"{row.invoice_id}_0")
        await _say(task, conn, row, person, NO_PAYMENT, buttons=(more, *buttons))
        return
    # A row the bot wrote has no number until it is on the sheet: it is named on a later run.
    values = book_row_values(task.settings, payment, row, ceiling)
    if values is not None:
        await _say(task, conn, row, person, capture_store.IN_BOOK, buttons=buttons, **values)


async def _sees_bank(task: TaskContext, conn: Conn, person: str) -> bool:
    """Say whether ``person`` sees the bank's lines: the owner, or a holder of the bank's area (R-G44)."""
    return person == task.owner or person in await task.holders(conn, bank_api.AREA)


def paid_buttons(texts: Mapping[str, str], row: Captured, accounts: Sequence[Account]) -> tuple[Button, ...]:
    """The "paid by the bank" buttons, when an account takes them, then the cash ones (R-G76, R-G62)."""
    return (*bank_buttons(texts, row, accounts), *cash_buttons(texts, row))


def bank_buttons(texts: Mapping[str, str], row: Captured, accounts: Sequence[Account]) -> tuple[Button, ...]:
    """The "Pagada por el banco" button of a receipt whose currency an active bank account holds (R-G76).

    One when the receipt's currency is known, else one for each currency that has an account.
    """
    held = {account.currency for account in accounts if account.active}
    if row.currency is not None:
        found = [("capture_bank", row.currency)] if row.currency in held else []
    else:
        found = [
            (piece, cur)
            for piece, cur in (("capture_bank_pen", "PEN"), ("capture_bank_usd", "USD"))
            if cur in held
        ]
    return tuple(
        screens.button("capbank", texts[PIECES[piece]], f"{row.invoice_id}_{cur}") for piece, cur in found
    )


def cash_buttons(texts: Mapping[str, str], row: Captured) -> tuple[Button, ...]:
    """The "paid in cash" buttons of GA-623, GA-615, GA-647 and GA-627 (R-G62).

    One when the receipt's currency is known, else one for each currency: the tap then says which.
    """
    if row.currency is not None:
        return (_cash_button(texts, row, "capture_cash", row.currency),)
    return (
        _cash_button(texts, row, "capture_cash_pen", "PEN"),
        _cash_button(texts, row, "capture_cash_usd", "USD"),
    )


def _cash_button(texts: Mapping[str, str], row: Captured, piece: str, currency: str) -> Button:
    return screens.button("capcash", texts[PIECES[piece]], f"{row.invoice_id}_{currency}")


def drop_button(texts: Mapping[str, str], row: Captured) -> Button:
    """The "No es un gasto" that ends every text about a receipt with no expense yet (R-G68).

    It carries the receipt alone: the tap is read against the row as it is then.
    """
    return screens.button("capdrop", texts[PIECES["capture_drop"]], str(row.invoice_id))


def book_row_values(
    settings: LiveSettings, payment: BookRow, row: Captured, ceiling: Decimal
) -> BookRowValues | None:
    """Return what GA-627 names of ``payment``, the book row that could already pay ``row`` (R-G61).

    None while the row cannot be named: one the bot wrote has no sheet row until it is on the sheet, and
    a row without a date has no day to show.
    """
    if payment.sheet_row is None or payment.row_date is None:
        return None
    return {
        "amount": _money_out(payment, row, ceiling),
        "paid": shown_date(settings, payment.row_date),
        "row": payment.sheet_row,
    }


def _money_out(book_row: BookRow, row: Captured, ceiling: Decimal) -> str:
    """Return the money out of ``book_row`` that could pay ``row``, as ``S/ 115.80``."""
    for paid, currency in ((book_row.out_pen, "PEN"), (book_row.out_usd, "USD")):
        if paid is not None and row.currency in (None, currency) and row.total <= paid <= ceiling:
            return names.money(paid, currency)
    raise ValueError(f"book row {book_row.id} has no money out that pays receipt {row.invoice_id}")


async def _say(
    task: TaskContext,
    conn: Conn,
    receipt: Captured,
    person: str,
    text_id: str,
    *,
    buttons: tuple[Button, ...] = (),
    **named: Unpack[_WaitingValues],
) -> None:
    """Send ``person`` a waiting text about ``receipt`` and save it as the last one told.

    "No es un gasto" follows ``buttons`` on every one of them (R-G68).
    """
    about = receipt_values(task.settings, receipt)
    buttons = (*buttons, drop_button(task.texts, receipt))
    await task.notify(conn, person, text_id, buttons=buttons, **about, **named)
    await capture_store.save(conn, replace(receipt, told=text_id))


async def _months_in(conn: Conn) -> set[tuple[str, int, int]]:
    """Return the months whose statement is matched or that were closed without one (R-G60)."""
    return await bank_api.matched_months(conn) | await bank_api.closed_months(conn)


async def _offer_lines(  # six arguments, the lint limit
    env: ExpensesEnv,
    task: TaskContext,
    conn: Conn,
    row: Captured,
    person: str,
    found: Sequence[capture_pick.Pick],
) -> None:
    """Show ``person`` the lines that fit ``row``, to tap the one that paid it (R-G64).

    GA-637 when they carry a tip, else GA-636, with the first ``capture_pick.LIST_MAX`` of them and
    "Ninguno de esos". Nothing is said while the receipt was last shown those same lines.
    """
    shown = found[: capture_pick.LIST_MAX]
    keys = tuple(reconcile.line_key(*capture_pick.key_of(pick.line)) for pick in shown)
    if row.told in capture_store.LISTS and set(row.offered) == set(keys):
        return
    accounts = capture_open.accounts_of(env)
    lines = (line_button(task.settings, accounts[pick.line.code], row, pick.line) for pick in shown)
    none = screens.button(
        "capnone",
        task.texts[PIECES["capture_none"]],
        f"{row.invoice_id}_{capture_pick.offer_mark(keys)}",
    )
    await _say(
        task,
        conn,
        replace(row, offered=keys),
        person,
        _LIST_TIP if shown[0].tip else _LIST,
        buttons=(*lines, none),
        count=len(found),
    )


def line_arg(row: Captured, line: bank_api.OpenLine) -> str:
    """Return ``<invoice id>_<line key>``, how a button names ``line`` as the payment of ``row``."""
    return f"{row.invoice_id}_{reconcile.line_key(*capture_pick.key_of(line))}"


def line_button(
    settings: LiveSettings,
    account: Account,
    row: Captured,
    line: bank_api.OpenLine,
    *,
    name: str = "capline",
) -> Button:
    """The row of a bank line that may be the payment of ``row``: its day and amount (R-G64, R-G65).

    Its description is the whole date, the account and what the bank wrote, as one line: that text
    comes from a file the bank wrote, so it is cut to what a row holds. ``name`` is the screen the
    row opens (R-G67).
    """
    day, amount = line.line.day, line.line.amount
    described = " ".join(line.line.description.split())
    return screens.button(
        name,
        cut(f"{day:%d/%m} {names.money(amount, account.currency)}"),
        line_arg(row, line),
        description=cut(
            f"{shown_date(settings, day)} · {account_title(account)}: {described}", BUTTON_DESCRIPTION_MAX
        ),
    )


async def _propose(
    env: ExpensesEnv,
    conn: Conn,
    row: Captured,
    pick: capture_pick.Pick,
    unwritten: Sequence[bank_api.OpenLine],
) -> _Proposal:
    """Return ``pick``, the only free line that pays ``row``, with what it was picked among."""
    others = [other for other in await capture_store.open_rows(conn) if other.invoice_id != row.invoice_id]
    return _Proposal(row, capture_open.wanted_of(env, row), pick, unwritten, others)


async def _category_to_open_alone(env: ExpensesEnv, conn: Conn, proposal: _Proposal) -> int | None:
    """Return the category to open the receipt with when no question is needed, else None (R-G60).

    That needs a known currency, a line nothing else could claim, every statement the payment could
    be in, no book row that could already be the payment (E-D849), and a vendor whose usual category
    is still listed.
    """
    row = proposal.row
    rivals = [capture_open.wanted_of(env, other) for other in proposal.others if other.state in _SEEKING]
    if row.currency is None or not capture_pick.silent_line(
        proposal.pick, proposal.wanted, proposal.unwritten, rivals, env.settings.tip_limit_percent
    ):
        return None
    if not capture_pick.covered(row.issued_on, proposal.wanted.codes, await _months_in(conn)):
        return None
    # The purchase may be in the book already, typed by hand on another line: the person decides.
    if await capture_store.book_payment(conn, row.currency, row.total, _ceiling(env, row), row.issued_on):
        return None
    return await _usual_category(conn, row.ruc)


async def _usual_category(conn: Conn, ruc: str) -> int | None:
    """Return the category of the last expense of the visible vendor of ``ruc``, while it is listed."""
    vendor = await catalog.vendor_by_ruc(conn, rights.OWNER_AREAS, ruc)
    if vendor is None or vendor.kind not in _PAYEE_KINDS or vendor.hidden_at is not None:
        return None
    category_id = await queries.last_category(conn, vendor.id)
    listed = {
        category.id
        for purpose in _PURPOSES
        for category in await catalog.categories(conn, rights.OWNER_AREAS, purpose)
    }
    return category_id if category_id in listed else None


async def _ask(
    env: ExpensesEnv, task: TaskContext, conn: Conn, asked: Captured, pick: capture_pick.Pick
) -> None:
    """Save the receipt as asked and send its question: GA-613 for a line with a tip, else GA-612.

    Its third button is "No es un gasto" (R-G68): a fourth would make the question a list on WhatsApp.
    """
    paid = pick.line.line
    account = capture_open.accounts_of(env)[pick.line.code]
    arg = line_arg(asked, pick.line)
    await task.notify(
        conn,
        asked.person or task.owner,
        _ASK_TIP if pick.tip else _ASK,
        buttons=(
            screens.button(
                "cap",
                task.texts[PIECES["capture_tip"]] if pick.tip else task.texts[PIECES["register"]],
                arg,
            ),
            screens.button("capno", task.texts[PIECES["capture_not"]], arg),
            drop_button(task.texts, asked),
        ),
        **receipt_values(task.settings, asked),
        account=account_title(account),
        paid=shown_date(task.settings, paid.day),
        amount=names.money(paid.amount, account.currency),
        tip=names.money(pick.tip, account.currency),
    )
    await capture_store.save(conn, asked)


def later_button(texts: Mapping[str, str]) -> Button:
    """The "Después" of a receipt's category and name questions.

    Unlike the shared one it ends a category or name being asked, so text written next is not read as
    the vendor's name (R-G60). The first question no longer carries it, "No es un gasto" took its place
    (R-G68); the button of a first question sent before still answers.
    """
    return screens.button("caplater", texts[PIECES["later"]])


def receipt_values(settings: LiveSettings, row: Captured) -> ReceiptValues:
    """Return what every text about ``row`` names of it, the issuer by its RUC when it has no name."""
    return {
        "kind": row.kind,
        "doc": row.doc,
        "issuer": row.issuer_name or row.ruc,
        "total": capture_pick.total_text(row.total, row.currency),
        "date": shown_date(settings, row.issued_on),
    }


def _ceiling(env: ExpensesEnv, row: Captured) -> Decimal:
    """Return the most a payment of ``row`` may be, tip included."""
    return capture_pick.ceiling(row.total, env.settings.tip_limit_percent)
