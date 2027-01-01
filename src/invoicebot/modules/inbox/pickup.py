"""List the address of a mail the abroad-receipt button linked before its address was listed (E-D894, R-G81).

The admin's "Sí" that linked the mail was the act of listing, so this pass asks nothing and writes an audit
line. It is idempotent: a mail is dealt with once (``address_done_at``), so an address the admin removes later
is never listed again, and a mail linked by hand (no ``linked_via``) is never touched. A mail whose try fails
five times (``address_tries``) is left alone. The moment it lists an
address is now, so no older mail becomes automatic.
"""

from __future__ import annotations

import logging

from invoicebot.kernel.log_where import error_where
from invoicebot.kernel.registry import TaskContext
from invoicebot.modules.expenses import api as expenses_api
from invoicebot.modules.inbox import records

logger = logging.getLogger(__name__)

#: Mails one run takes, so a long list never holds the task.
PER_RUN = 20


async def _one(task: TaskContext, entry_id: int) -> None:
    """Deal with one unlisted mail in its own transaction."""
    async with task.transaction() as conn:
        link = await records.lock_unlisted(conn, entry_id)
        if link is None:
            return
        # Only a sender the mailbox vouched for is ever listed; a mail with none is just marked done.
        if link.verified and link.sender and link.expense_id is not None:
            await expenses_api.pick_up_mail_address(
                conn,
                expense_id=link.expense_id,
                sender=link.sender.lower(),
                entry_id=link.id,
                actor=link.by or "pickup",
                now=task.now(),
            )
        await records.address_done(conn, link.id)


async def run(task: TaskContext) -> None:
    """The periodic task: list the address of each unlisted linked mail, at most ``PER_RUN``."""
    async with task.transaction() as conn:
        ids = await records.unlisted_ids(conn, PER_RUN)
    for entry_id in ids:
        try:
            await _one(task, entry_id)
        except Exception as err:  # the job runner's boundary: one bad mail must not stop the others
            logger.warning(
                "inbox pick-up failed (mail %s, %s at %s)", entry_id, type(err).__name__, error_where(err)
            )
            async with task.transaction() as conn:
                await records.address_failed(conn, entry_id)
