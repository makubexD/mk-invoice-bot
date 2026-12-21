"""The record's Gmail draft (R-Q33, E-D136): written with each version and written over at "Enviar".

Runs after a commit, one job per quotation at a time (``Seams.mail_turns``, held by the caller).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, replace
from datetime import date
from uuid import uuid4

from invoicebot.kernel.files import MediaFile
from invoicebot.kernel.mail import CompanyMail, DraftGone, MailDraft, ReadMail, SavedDraft
from invoicebot.kernel.mail_send import register_thread, sent_by_bot
from invoicebot.kernel.registry import TaskContext
from invoicebot.kernel.report_format import shown_date
from invoicebot.modules.catalog import api as catalog_api
from invoicebot.modules.sales import drive, ids, records

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Letter:
    """What the mail of one version says: who it greets, who signs and the day its validity counts from.

    ``thread_id`` puts the draft in a given thread; without one it follows the quotation's.
    """

    customer: catalog_api.Party
    sender: str
    today: date
    files: tuple[MediaFile, ...] = ()
    thread_id: str | None = None


async def compose(task: TaskContext, quote_id: int, letter: Letter) -> MailDraft:
    """The mail of the quotation's current version (R-Q33): VE-201, VE-202 or VE-203, and VE-204."""
    async with task.transaction() as conn:
        quote = await records.get_quote(conn, quote_id)
        if quote is None:
            raise LookupError(f"no quotation {quote_id}")
        version = await records.current_version(conn, quote)
        state = await records.mail_state(conn, quote_id)
        contact = await records.contact_who_wrote(conn, quote_id)
    texts = task.texts
    name = letter.customer.short_name
    body = texts["VE-202" if version.version == 1 else "VE-203"].format(
        contact=contact or name,
        number=quote.number,
        version=version.version,
        terms=version.terms,
        valid_until=shown_date(task.settings, drive.valid_until(version, letter.today)),
    )
    thread_id = state.thread_id if letter.thread_id is None else letter.thread_id
    return MailDraft(
        letter.customer.emails,
        f"{body}\n\n{texts['VE-204'].format(sender=letter.sender)}",
        subject=texts["VE-201"].format(number=quote.number, customer=name),
        files=letter.files,
        thread_id=thread_id,
    )


async def save(
    task: TaskContext, mail: CompanyMail, quote_id: int, draft: MailDraft
) -> SavedDraft | ReadMail:
    """Write the version's draft over, or make one, and register its thread so Gmail is watched (R-Q11).

    Returns the draft, or, when the old one is gone because someone sent it from Gmail, that mail:
    then no draft is made.

    Raises:
        StorageUnavailable: Gmail failed.
        ValueError: an address of the customer is not one.
    """
    async with task.transaction() as conn:
        state = await records.mail_state(conn, quote_id)
    send_id = uuid4().hex  # not a send of the kernel's: whoever sends this draft sends it from Gmail
    try:
        saved = await mail.save_draft(draft, send_id, state.draft_id)
    except DraftGone:
        left = () if state.thread_id is None else await mail.thread_messages(state.thread_id)
        if sent := await _sent_outside(task, mail, quote_id, left):
            async with task.transaction() as conn:
                await records.set_draft(conn, quote_id, None, state.thread_id)
            return sent
        # A thread whose only message was the draft is gone with it.
        saved = await mail.save_draft(draft if left else replace(draft, thread_id=None), send_id)
    async with task.transaction() as conn:
        await records.set_draft(conn, quote_id, saved.id, saved.thread_id)
        await register_thread(conn, saved.thread_id, ids.NAME, str(quote_id))
    return saved


async def _sent_outside(
    task: TaskContext, mail: CompanyMail, quote_id: int, thread: tuple[str, ...]
) -> ReadMail | None:
    """A company mail of the thread, sent since the quotation was made, that nothing has recorded."""
    async with task.transaction() as conn:
        state = await records.mail_state(conn, quote_id)
        known = await sent_by_bot(conn, thread) | await records.mail_events(conn, quote_id)
    for message_id in reversed(thread):
        if message_id in known:
            continue
        found = await mail.read(message_id)
        if found is not None and found.sent and found.received >= state.created_at:
            return found
    return None
