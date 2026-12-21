"""The approved partner version's Gmail draft with its PDF, written in the operation's thread (R-PD10).

Runs after the commit, on the admin-hosted owner screen's task. One Gmail job per quotation at a
time (``Seams.mail_turns``), after ``drive.write`` has brought the file up to date.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, replace
from zoneinfo import ZoneInfo

from invoicebot.kernel.files import MediaFile
from invoicebot.kernel.mail import ReadMail
from invoicebot.kernel.registry import TaskContext
from invoicebot.kernel.storage import StorageUnavailable
from invoicebot.modules.catalog import api as catalog_api
from invoicebot.modules.sales import drive, mail_draft, records, replies
from invoicebot.modules.sales.audit import By
from invoicebot.modules.sales.screens import Seams, files_of
from invoicebot.modules.sales.send import thread_subject

logger = logging.getLogger(__name__)

_PDF_MIME = "application/pdf"


@dataclass(frozen=True, slots=True)
class ApprovedDraft:
    """What writing the approved version's draft came to, for the owner's notice (R-PD10)."""

    thread_id: str
    subject: str
    count: int
    link: str
    file_name: str


async def write_approved_draft(
    task: TaskContext, seams: Seams, quote_id: int, thread_id: str | None, by: By
) -> ApprovedDraft | None:
    """Write the approved version's draft with its PDF in ``thread_id`` (R-PD10).

    The file is brought up to date first, so the sheet's prices from before the approval are not
    taken for a hand edit. Returns ``None``, and leaves the record usable, when the draft left from
    Gmail meanwhile or Drive, Gmail or the record fails.
    """
    files = files_of(task, seams)
    try:
        async with task.transaction() as conn:
            quote = await records.get_quote(conn, quote_id)
            if quote is None:
                raise LookupError(f"no quotation {quote_id}")
            customer = await catalog_api.get_customer(conn, frozenset({"admin"}), quote.customer_id)
            if customer is None:
                raise LookupError(f"quotation {quote_id} has no customer")
            sender = (await records.people_names(conn)).get(by.actor, "")
        names = drive.Customer(customer.short_name, customer.legal_name or customer.short_name)
        today = by.at.astimezone(ZoneInfo(task.timezone)).date()
        letter = mail_draft.Letter(customer, sender, today, thread_id=thread_id)
        async with seams.mail_turns.of(quote_id):
            written = await drive.write(files, quote_id, by, names)
            if written.edit is not None:
                return None  # a hand edit is taken and asked of the owner by the existing flow (R-PD10)
            pdf = await drive.save_pdf(files, quote_id)
            draft = await mail_draft.compose(task, quote_id, letter)
            # Compose treats None as "the quotation's stored thread"; Correo nuevo means a fresh one.
            draft = replace(draft, files=(MediaFile(pdf.data, _PDF_MIME, pdf.name),), thread_id=thread_id)
            saved = await mail_draft.save(task, seams.mail, quote_id, draft)
    except (StorageUnavailable, LookupError, ValueError) as err:
        logger.warning("the approved draft was not written", extra={"error_type": type(err).__name__})
        return None
    if isinstance(saved, ReadMail):
        return None
    try:
        messages = await seams.mail.thread_messages(saved.thread_id)
        subject = await thread_subject(seams, saved.thread_id) or draft.subject
    except StorageUnavailable as err:
        logger.warning(
            "the approved draft's thread could not be read", extra={"error_type": type(err).__name__}
        )
        messages = ()
        subject = draft.subject
    return ApprovedDraft(
        saved.thread_id,
        subject,
        len(messages),
        replies.thread_link(seams.account, saved.thread_id),
        pdf.name,
    )
