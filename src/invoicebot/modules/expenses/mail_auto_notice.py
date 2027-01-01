"""What the admin is told about a receipt from abroad the mail brought (R-G81).

A receipt the automatic registration did not take asks (GA-764) with the button that opens R-G80's question.
The queue takes the message in the caller's transaction, so it exists only if that transaction commits.
"""

from __future__ import annotations

import logging
from typing import Any

from psycopg import AsyncConnection

from invoicebot.kernel.registry import TaskContext
from invoicebot.modules.expenses import mail_auto, names, queries
from invoicebot.modules.expenses.records import Expense
from invoicebot.modules.expenses.screens import button
from invoicebot.modules.expenses.texts_es import MAIL_REASONS, PIECES

logger = logging.getLogger(__name__)


async def ask(
    task: TaskContext, conn: AsyncConnection[Any], entry_id: int, ask: mail_auto.Ask, vendor: str
) -> None:
    """Tell the owner the mail's receipt was not registered, and why, with the button that opens R-G80."""
    reason = task.texts[MAIL_REASONS[ask.reason]]
    review = button("abroadmail", task.texts[PIECES["review_mail"]], entry_id)
    await task.notify(conn, task.owner, "GA-764", buttons=(review,), vendor=vendor, reason=reason)


async def registered(  # the values of one message
    task: TaskContext,
    expense: Expense,
    auto: mail_auto.Auto,
    *,
    account_name: str,
) -> None:
    """Tell the owner one receipt was registered by itself, with "Corregir" and "Anular" (R-G81).

    The message is queued in its own transaction after the registration committed, so a failed send, or a
    failure here, never undoes the expense: it is logged and the expense stands.
    """
    try:
        async with task.transaction() as conn:
            vendor, category = await queries.labels(conn, expense)
            buttons = (
                button("autofix", task.texts[PIECES["fix_book"]], expense.id),
                button("autovoid", task.texts[PIECES["cancel"]], expense.id),
            )
            await task.notify(
                conn,
                task.owner,
                "GA-763",
                record=expense.number,
                buttons=buttons,
                receipt=auto.receipt_no,
                vendor=vendor,
                amount=names.money(auto.amount, auto.currency),
                date=names.date_text(auto.paid_on),
                account=account_name,
                category=category,
                number=expense.number,
            )
    except Exception as err:  # the expense is saved; only its message is lost
        logger.warning(
            "automatic receipt %s: its message was not queued (%s)", expense.number, type(err).__name__
        )
        await _plain(task, expense, auto)


async def _plain(task: TaskContext, expense: Expense, auto: mail_auto.Auto) -> None:
    """Say in one line, with no buttons, that the receipt was registered: a log line alone is not enough."""
    try:
        async with task.transaction() as conn:
            await task.notify(
                conn, task.owner, "GA-788", receipt=auto.receipt_no, vendor=auto.name, number=expense.number
            )
    except Exception as err:  # nothing more can be said; the expense stands and the log has it
        logger.warning(
            "automatic receipt %s: not even its short message was queued (%s)",
            expense.number,
            type(err).__name__,
        )
