"""Decide each captured company receipt: open its expense, ask about its payment, or wait (R-G57 to R-G60).

One run takes the new receipts, decides every open one while it holds the env lock, so the sync task
cannot link a bank line in between, and then opens the ready ones.
"""

from __future__ import annotations

import logging
from collections.abc import Collection, Sequence
from dataclasses import dataclass, replace
from typing import Any, Final

from psycopg import AsyncConnection

from invoicebot.kernel.registry import TaskContext, TaskDegraded
from invoicebot.kernel.report_format import shown_date
from invoicebot.kernel.storage import StorageUnavailable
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
from invoicebot.modules.expenses.records import ExpensesEnv
from invoicebot.modules.expenses.settings import Account
from invoicebot.modules.expenses.texts_es import PIECES

Conn = AsyncConnection[Any]

logger = logging.getLogger(__name__)

_ASK: Final = "GA-612"
_ASK_TIP: Final = "GA-613"
_NO_RUC: Final = "GA-619"
#: The catalog parties an expense may be opened for, and the category purposes it may take.
_PAYEE_KINDS: Final = frozenset({"supplier", "vendor"})
_PURPOSES: Final = ("catalog", "expenses")
#: A receipt in one of these states may still take a bank line as its payment.
_SEEKING: Final = frozenset({"waiting", "asked", "ready"})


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
        TaskDegraded: at the end, when Drive, the sheet or a bank line taken meanwhile left a receipt
            for the next run.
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
        except (StorageUnavailable, capture_open.LineTaken) as err:
            left.append(f"{invoice_id} ({type(err).__name__})")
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
    ceiling = capture_pick.ceiling(row.total, env.settings.tip_limit_percent)
    if not await capture_store.in_gastos(conn, row.ruc, row.doc, row.currency, row.total, ceiling):
        return False
    await capture_store.save(conn, replace(row, state="known", line=None, tapped=False))
    return True


async def _release_lost_question(env: ExpensesEnv, task: TaskContext, conn: Conn, row: Captured) -> None:
    """Set an asked receipt waiting again when its line is no longer free or its person cannot answer.

    The person is dropped too: one who lost the area would be the only one asked, for ever.
    """
    if await _line_still_free(env, conn, row) and await _may_answer(task, conn, row.person):
        return
    await capture_store.save(conn, replace(row, state="waiting", line=None, person=None))


async def _line_still_free(env: ExpensesEnv, conn: Conn, row: Captured) -> bool:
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
    """Make a waiting receipt ready when it needs no question, else ask its person; say if ready."""
    proposal = await _propose(env, conn, row)
    if proposal is None:
        return False
    person = row.sender if row.sender in await task.holders(conn, rights.AREA) else task.owner
    held = replace(row, person=person, line=capture_pick.key_of(proposal.pick.line))
    category_id = await _category_to_open_alone(env, conn, proposal)
    if category_id is not None:
        await capture_store.save(conn, replace(held, state="ready", category_id=category_id))
        return True
    # One question at a time for each person: the next receipt is asked once this one is answered.
    if not any(other.state == "asked" and other.person == person for other in proposal.others):
        await _ask(env, task, conn, replace(held, state="asked"), proposal.pick)
    return False


async def _propose(env: ExpensesEnv, conn: Conn, row: Captured) -> _Proposal | None:
    """Return the only free line that pays ``row``, with what it was picked among, or None."""
    wanted = _wanted(env, row)
    unwritten = await capture_store.unwritten_lines(conn, _accounts(env))
    held = await capture_store.held_lines(conn)
    usable = [line for line in unwritten if _usable(line, held, row.refused)]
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
    be in, and a vendor whose usual category is still listed.
    """
    row = proposal.row
    rivals = [_wanted(env, other) for other in proposal.others if other.state in _SEEKING]
    if row.currency is None or not capture_pick.silent_line(
        proposal.pick, proposal.wanted, proposal.unwritten, rivals, env.settings.tip_limit_percent
    ):
        return None
    months_in = await bank_api.matched_months(conn) | await bank_api.closed_months(conn)
    if not capture_pick.covered(row.issued_on, proposal.wanted.codes, months_in):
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
            screens.later_button(task.texts),
        ),
        kind=asked.kind,
        doc=asked.doc,
        issuer=asked.issuer_name or asked.ruc,
        total=capture_pick.total_text(asked.total, asked.currency),
        date=shown_date(task.settings, asked.issued_on),
        account=account_title(account),
        paid=shown_date(task.settings, paid.day),
        amount=names.money(paid.amount, account.currency),
        tip=names.money(pick.tip, account.currency),
    )
    await capture_store.save(conn, asked)


def _wanted(env: ExpensesEnv, row: Captured) -> capture_pick.Wanted:
    """Return what ``row`` asks of its payment, among the accounts that may have paid it."""
    codes = capture_pick.codes_for(env.settings.accounts, row.currency)
    return capture_pick.Wanted(row.total, row.issued_on, codes)


def _accounts(env: ExpensesEnv) -> dict[str, Account]:
    return {account.code: account for account in env.settings.accounts}
