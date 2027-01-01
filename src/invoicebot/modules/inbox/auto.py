"""Offer the new listed mails to expenses, which registers their receipts from abroad by itself (R-I25).

The task only finds the mails worth reading (a verified sender whose address a vendor with no RUC listed
before the mail came in); expenses reads and decides each one alone (R-G81). A failure on one mail (the
mailbox, Drive, the reader) is counted and the others still run; after three the mail is left to its card.
"""

from __future__ import annotations

import logging

from invoicebot.kernel.log_where import error_where
from invoicebot.kernel.registry import TaskContext
from invoicebot.kernel.wiring import SeamSlot
from invoicebot.modules.expenses import api as expenses_api
from invoicebot.modules.inbox import records

logger = logging.getLogger(__name__)

#: Mails one run takes, so a long list never holds the task.
PER_RUN = 5


async def run(slot: SeamSlot, task: TaskContext) -> None:
    """The periodic task: offer at most ``PER_RUN`` new listed mails to expenses, one at a time."""
    async with task.transaction() as conn:
        ids = await records.auto_candidates(conn, PER_RUN)
    for entry_id in ids:
        try:
            outcome = await expenses_api.auto_register_mail(task, slot, entry_id)
        except Exception as err:  # the job runner's boundary: one bad mail must not stop the others
            # Nothing of the file, the subject or the text is logged (R-I5).
            logger.warning(
                "inbox auto receipt failed (mail %s, %s at %s)",
                entry_id,
                type(err).__name__,
                error_where(err),
            )
            async with task.transaction() as conn:
                await records.auto_failed(conn, entry_id)
            continue
        if outcome == expenses_api.AUTO_OFF:
            return  # expenses is off or cannot read: nothing is counted against the mails
