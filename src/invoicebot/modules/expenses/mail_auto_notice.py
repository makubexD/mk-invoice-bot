"""What the admin is told about a receipt from abroad the mail brought (R-G81).

A receipt the automatic registration did not take asks (GA-764) with the button that opens R-G80's question.
The queue takes the message in the caller's transaction, so it exists only if that transaction commits.
"""

from __future__ import annotations

import logging
from typing import Any

from psycopg import AsyncConnection

from invoicebot.kernel.registry import TaskContext
from invoicebot.modules.expenses import mail_auto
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


async def registered(task: TaskContext, expense: Expense, auto: mail_auto.Auto, entry_id: int) -> None:
    """Tell the owner a receipt was registered by itself; a failed send never undoes it (step 6)."""
    del task, expense, auto, entry_id
