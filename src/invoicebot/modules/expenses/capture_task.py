"""Decide each captured company receipt: open its expense, ask about its payment, or wait (R-G57 to R-G61).

One run takes the new receipts, decides every open one while it holds the env lock, so the sync task
cannot link a bank line in between, and then opens the ready ones. A receipt that waits is told why, once.
"""

from __future__ import annotations

import logging
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, replace
from decimal import Decimal
from typing import Any, Final, TypedDict, Unpack

from psycopg import AsyncConnection

from invoicebot.channels.base import Button
from invoicebot.kernel.live_settings import LiveSettings
from invoicebot.kernel.log import error_where
from invoicebot.kernel.registry import TaskContext, TaskDegraded
from invoicebot.kernel.report_format import shown_date
from invoicebot.modules.bank import api as bank_api
from invoicebot.modules.catalog import api as catalog
from invoicebot.modules.expenses import (
    capture_open,
    capture_pick,
    capture_store,
    capture_take,
    names,
    queries,
    reconcile,
    rights,
    screens,
)
from invoicebot.modules.expenses.capture_store import Captured
from invoicebot.modules.expenses.format import account_title
from invoicebot.modules.expenses.records import BookRow, ExpensesEnv
from invoicebot.modules.expenses.settings import Account
from invoicebot.modules.expenses.texts_es import PIECES

Conn = AsyncConnection[Any]

logger = logging.getLogger(__name__)

_ASK: Final = "GA-612"
_ASK_TIP: Final = "GA-613"
_NO_RUC: Final = "GA-619"
_AWAITED: Final = "GA-616"
_NO_STATEMENT: Final = "GA-623"
_NO_PAYMENT: Final = "GA-615"
_IN_BOOK: Final = "GA-627"
#: With one of these as the last text told, the person already knows no payment was found. GA-624 and
#: GA-625 only answered a tap on a question: once the statements are in, one of these follows them.
_TOLD_NO_PAYMENT: Final = frozenset({_NO_PAYMENT, _IN_BOOK})
#: GA-623 is said after one of these as the last text told: nothing yet, or a text about the expense that
#: waited (GA-634 answered "No, es otro gasto"). After GA-624 or GA-625 it is not: they said it waits.
_BEFORE_NO_STATEMENT: Final = frozenset({None, _AWAITED, capture_store.EXPENSE_QUESTION, "GA-634"})
#: The catalog parties an expense may be opened for, and the category purposes it may take.
_PAYEE_KINDS: Final = frozenset({"supplier", "vendor"})
_PURPOSES: Final = ("catalog", "expenses")
#: A receipt in one of these states may still take a bank line as its payment.
_SEEKING: Final = frozenset({"waiting", "asked", "ready"})


class _ReceiptValues(TypedDict):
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
    """What a waiting text names besides the receipt: the expense it may be of, or the book row found."""

    number: str
    amount: str
    paid: str
    row: int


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
    """Take the new receipts, decide every open one and open the ready ones (R-G57 to R-G60).

    Nothing is read while the company's RUC is not configured. One receipt that cannot be opened never
    stops the others.

    Raises:
        TaskDegraded: at the end, when a receipt was left for the next run: by Drive, the sheet, a
            bank line taken meanwhile, or an error nobody expected.
    """
    if not env.company_ruc:
        return
    await capture_take.take(env, task)
    async with env.lock:
        to_open = await _decide_each(env, task)
    # ``open_ready`` takes the lock itself, so it runs after it is released.
    left: list[str] = []
    for invoice_id in to_open:
        try:
            await capture_open.open_ready(env, task, invoice_id)
        except Exception as err:  # one receipt that fails, whatever the reason, must not starve the next
            left.append(f"{invoice_id} ({type(err).__name__} at {error_where(err)})")
    if left:
        logger.warning("captured receipts left for the next run: %s", ", ".join(left))
        raise TaskDegraded(f"{len(left)} captured receipt(s) left for the next run")


async def _decide_each(env: ExpensesEnv, task: TaskContext) -> list[int]:
    """Decide every open receipt, oldest first, each in its own transaction; return those to open."""
    async with task.transaction() as conn:
        invoice_ids = [row.invoice_id for row in await capture_store.open_rows(conn)]
    to_open = []
    for invoice_id in invoice_ids:
        async with task.transaction() as conn:
            if await _decide(env, task, conn, invoice_id):
                to_open.append(invoice_id)
    return to_open


async def _decide(env: ExpensesEnv, task: TaskContext, conn: Conn, invoice_id: int) -> bool:
    """Decide one receipt with its row locked; say whether it is to be opened or finished."""
    row = await capture_store.get(conn, invoice_id, lock=True)
    if row is None:
        return False
    if row.state in ("ready", "opened"):
        return True
    if row.state not in ("waiting", "asked") or await _now_known(env, conn, row) or row.told == _NO_RUC:
        return False
    if row.state == "asked":
        await _release_lost_question(env, task, conn, row)
        return False
    return await _decide_waiting(env, task, conn, row)


async def _now_known(env: ExpensesEnv, conn: Conn, row: Captured) -> bool:
    """Close ``row`` as known when its document reached Gastos another way; say if it did."""
    if not await capture_store.in_gastos(conn, row.ruc, row.doc, row.currency, row.total, _ceiling(env, row)):
        return False
    await capture_store.save(conn, replace(row, state="known", line=None, tapped=False))
    return True


async def _release_lost_question(env: ExpensesEnv, task: TaskContext, conn: Conn, row: Captured) -> None:
    """Set an asked receipt waiting again when its line is no longer free or its person cannot answer.

    The person is dropped too: one who lost the area would be the only one asked, for ever.
    """
    if await line_still_free(env, conn, row) and await _may_answer(task, conn, row.person):
        return
    await capture_store.save(conn, replace(row, state="waiting", line=None, person=None))


async def line_still_free(env: ExpensesEnv, conn: Conn, row: Captured) -> bool:
    """Say whether the line ``row`` holds is still unwritten, fits it and has no question of its own."""
    wanted = _wanted(env, row)
    for line in await capture_store.unwritten_lines(conn, _accounts(env)):
        if capture_pick.key_of(line) == row.line:
            fits = capture_pick.fits(line, wanted, env.settings.tip_limit_percent) is not None
            return fits and not capture_pick.under_question(line)
    return False


async def _may_answer(task: TaskContext, conn: Conn, person: str | None) -> bool:
    return person is not None and (person == task.owner or person in await task.holders(conn, rights.AREA))


async def _decide_waiting(env: ExpensesEnv, task: TaskContext, conn: Conn, row: Captured) -> bool:
    """Make a waiting receipt ready when it needs no question, else ask its person; say if ready.

    One with no payment to propose is told why it waits, once (R-G57, R-G61).
    """
    person = row.sender if row.sender in await task.holders(conn, rights.AREA) else task.owner
    if await _awaited(env, task, conn, row, person):
        return False
    unwritten = await capture_store.unwritten_lines(conn, _accounts(env))
    taken = await capture_store.held_lines(conn)
    proposal = await _propose(env, conn, row, unwritten, taken)
    if proposal is None:
        # While a line that pays it is in another question, the receipt may still get it: nothing is said.
        if not _payment_in_question(env, row, unwritten, taken):
            await _tell_no_payment(env, task, conn, row, person)
        return False
    held = replace(row, person=person, line=capture_pick.key_of(proposal.pick.line))
    category_id = await _category_to_open_alone(env, conn, proposal)
    if category_id is not None:
        await capture_store.save(conn, replace(held, state="ready", category_id=category_id))
        return True
    # One question at a time for each person: the next receipt is asked once this one is answered.
    if not any(other.state == "asked" and other.person == person for other in proposal.others):
        await _ask(env, task, conn, replace(held, state="asked"), proposal.pick)
    return False


async def _awaited(env: ExpensesEnv, task: TaskContext, conn: Conn, row: Captured, person: str) -> bool:
    """Say whether an expense of the vendor waits for its invoice; ``person`` is told once, GA-616 (R-G57)."""
    awaited = await capture_store.awaiting_invoice(
        conn, row.ruc, row.currency, row.total, _ceiling(env, row), row.refused_expenses
    )
    if awaited is None:
        return False
    if row.told != _AWAITED:
        await _say(task, conn, row, person, _AWAITED, number=awaited.number)
    return True


def _payment_in_question(
    env: ExpensesEnv,
    row: Captured,
    unwritten: Sequence[bank_api.OpenLine],
    taken: Collection[bank_api.LineKey],
) -> bool:
    """Say whether a line that pays ``row`` is held by another receipt or under an unknown-line question."""
    wanted = _wanted(env, row)
    return any(
        capture_pick.fits(line, wanted, env.settings.tip_limit_percent) is not None
        and (capture_pick.key_of(line) in taken or capture_pick.under_question(line))
        for line in unwritten
    )


async def _tell_no_payment(
    env: ExpensesEnv, task: TaskContext, conn: Conn, row: Captured, person: str
) -> None:
    """Tell ``person`` once why a receipt with no payment to propose waits (R-G61).

    GA-623 while a statement the payment could be in is missing. Once they are in, GA-627 when the book
    already has a row that could be the payment, else GA-615. Each carries the cash buttons (R-G62).
    """
    buttons = cash_buttons(task.texts, row)
    if not capture_pick.covered(row.issued_on, _wanted(env, row).codes, await _months_in(conn)):
        if row.told in _BEFORE_NO_STATEMENT:
            await _say(task, conn, row, person, _NO_STATEMENT, buttons=buttons)
        return
    if row.told in _TOLD_NO_PAYMENT:
        return
    ceiling = _ceiling(env, row)
    payment = await capture_store.book_payment(conn, row.currency, row.total, ceiling, row.issued_on)
    if payment is None:
        await _say(task, conn, row, person, _NO_PAYMENT, buttons=buttons)
        return
    # A row the bot wrote has no number until it is on the sheet: it is named on a later run.
    values = book_row_values(task.settings, payment, row, ceiling)
    if values is not None:
        await _say(task, conn, row, person, _IN_BOOK, buttons=buttons, **values)


def cash_buttons(texts: Mapping[str, str], row: Captured) -> tuple[Button, ...]:
    """The "paid in cash" buttons of GA-623, GA-615 and GA-627 (R-G62).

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
    """Send ``person`` a waiting text about ``receipt`` and save it as the last one told."""
    await task.notify(conn, person, text_id, buttons=buttons, **_receipt_values(task, receipt), **named)
    await capture_store.save(conn, replace(receipt, told=text_id))


async def _months_in(conn: Conn) -> set[tuple[str, int, int]]:
    """Return the months whose statement is matched or that were closed without one (R-G60)."""
    return await bank_api.matched_months(conn) | await bank_api.closed_months(conn)


async def _propose(
    env: ExpensesEnv,
    conn: Conn,
    row: Captured,
    unwritten: Sequence[bank_api.OpenLine],
    taken: Collection[bank_api.LineKey],
) -> _Proposal | None:
    """Return the only free line of ``unwritten`` that pays ``row``, with what it was picked among."""
    wanted = _wanted(env, row)
    usable = [line for line in unwritten if _usable(line, taken, row.refused)]
    pick = capture_pick.pick_payment(wanted, usable, env.settings.tip_limit_percent)
    if pick is None:
        return None
    others = [other for other in await capture_store.open_rows(conn) if other.invoice_id != row.invoice_id]
    return _Proposal(row, wanted, pick, unwritten, others)


def _usable(line: bank_api.OpenLine, held: Collection[bank_api.LineKey], refused: Collection[str]) -> bool:
    """Say whether ``line`` may be proposed: no receipt holds it, no question is open, nobody refused it."""
    key = capture_pick.key_of(line)
    return (
        key not in held and not capture_pick.under_question(line) and reconcile.line_key(*key) not in refused
    )


async def _category_to_open_alone(env: ExpensesEnv, conn: Conn, proposal: _Proposal) -> int | None:
    """Return the category to open the receipt with when no question is needed, else None (R-G60).

    That needs a known currency, a line nothing else could claim, every statement the payment could
    be in, no book row that could already be the payment (E-D849), and a vendor whose usual category
    is still listed.
    """
    row = proposal.row
    rivals = [_wanted(env, other) for other in proposal.others if other.state in _SEEKING]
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
    """Save the receipt as asked and send its question: GA-613 for a line with a tip, else GA-612."""
    paid = pick.line.line
    account = _accounts(env)[pick.line.code]
    arg = f"{asked.invoice_id}_{reconcile.line_key(*capture_pick.key_of(pick.line))}"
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
            later_button(task.texts),
        ),
        **_receipt_values(task, asked),
        account=account_title(account),
        paid=shown_date(task.settings, paid.day),
        amount=names.money(paid.amount, account.currency),
        tip=names.money(pick.tip, account.currency),
    )
    await capture_store.save(conn, asked)


def later_button(texts: Mapping[str, str]) -> Button:
    """The "Después" of a receipt's question, on its first message and on the category and the name.

    Unlike the shared one it ends a category or name being asked, so text written next is not read as
    the vendor's name (R-G60).
    """
    return screens.button("caplater", texts[PIECES["later"]])


def _receipt_values(task: TaskContext, row: Captured) -> _ReceiptValues:
    """Return what every text about ``row`` names of it, the issuer by its RUC when it has no name."""
    return {
        "kind": row.kind,
        "doc": row.doc,
        "issuer": row.issuer_name or row.ruc,
        "total": capture_pick.total_text(row.total, row.currency),
        "date": shown_date(task.settings, row.issued_on),
    }


def _ceiling(env: ExpensesEnv, row: Captured) -> Decimal:
    """Return the most a payment of ``row`` may be, tip included."""
    return capture_pick.ceiling(row.total, env.settings.tip_limit_percent)


def _wanted(env: ExpensesEnv, row: Captured) -> capture_pick.Wanted:
    """Return what ``row`` asks of its payment, among the accounts that may have paid it."""
    codes = capture_pick.codes_for(env.settings.accounts, row.currency)
    return capture_pick.Wanted(row.total, row.issued_on, codes)


def _accounts(env: ExpensesEnv) -> dict[str, Account]:
    return {account.code: account for account in env.settings.accounts}
