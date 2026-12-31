"""The scan of kept mail for invoice PDFs, and their registration in capture (R-I14 to R-I21).

It runs in a periodic task, never in the watcher's transaction: the download, the reader and the SUNAT
check hold no connection. Whatever a PDF says is untrusted; only the file's bytes reach capture's reader.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass

from invoicebot.kernel import capture_lookup, shown, store
from invoicebot.kernel.context import DEFAULT_CHANNEL
from invoicebot.kernel.log_where import error_where
from invoicebot.kernel.mail import CompanyMail
from invoicebot.kernel.mail_invoice import Confirmation, MailInvoice, MailInvoiceChecker
from invoicebot.kernel.registry import TaskContext
from invoicebot.kernel.storage import StorageRefused, StorageUnavailable
from invoicebot.kernel.wiring import InvoiceRefused, InvoiceRegistrar
from invoicebot.modules.inbox import records, texts_es, vouch
from invoicebot.modules.inbox.mail_invoices import Candidate, pick_pdfs
from invoicebot.modules.inbox.settings import LOOK_BACK_DAYS, InboxSettings

logger = logging.getLogger(__name__)

#: Mails one tick takes, so a long list never holds the task for minutes.
MAILS_PER_TICK = 3
#: The note a mail keeps when SUNAT never answered (R-I16).
SUNAT_DOWN = "sunat_down"
#: The note of a mail whose scan failed three times for another reason, so it never loops (R-I21).
SCAN_FAILED = "scan_failed"


def _read_log(
    row: records.ScanRow,
    candidate: Candidate,
    outcome: str,
    invoice: MailInvoice | None = None,
    capture_id: int | None = None,
) -> records.ReadLog:
    """The ledger line for one PDF of ``row``."""
    issuer, doc = (None, None) if invoice is None else (invoice.issuer, invoice.doc)
    return records.ReadLog(row.message_id, candidate.position, outcome, issuer, doc, capture_id)


@dataclass
class ScanTally:
    """What one scan did, for the look-back's summary (R-I20)."""

    registered: int = 0
    read: int = 0
    limit_hit: bool = False


class Scanner:
    """Reads the marked mails one at a time and registers the invoices SUNAT confirms."""

    def __init__(
        self,
        mail: CompanyMail,
        checker: MailInvoiceChecker,
        registrar: InvoiceRegistrar,
        settings: InboxSettings,
    ) -> None:
        self._mail = mail
        self._checker = checker
        self._registrar = registrar
        self._settings = settings
        self._max_bytes = min(settings.max_pdf_bytes, registrar.max_pdf_bytes)
        # One scan at a time: one PDF in memory and one helper run for this module.
        self._busy = asyncio.Lock()

    async def run(self, task: TaskContext) -> None:
        """The periodic task: take a few marked mails, then ask about unproven ones not yet asked (R-I23)."""
        await self.scan(task, MAILS_PER_TICK)
        await vouch.sweep(task, LOOK_BACK_DAYS)

    async def scan(self, task: TaskContext, max_mails: int) -> ScanTally:
        """Take up to ``max_mails`` marked mails, stopping at a daily limit (R-I21)."""
        tally = ScanTally()
        async with self._busy:
            for _ in range(max_mails):
                row = await self._claim(task, tally)
                if row is None:
                    break
                await self._guarded(task, row, tally)
                if tally.limit_hit:
                    break
        return tally

    async def _claim(self, task: TaskContext, tally: ScanTally) -> records.ScanRow | None:
        async with task.transaction() as conn:
            # Past either daily limit nothing more is read: a deferred mail must not be read again (R-I21).
            if (
                await records.reads_today(conn) >= self._settings.max_reads_per_day
                or await records.registered_today(conn) >= self._settings.max_registered_per_day
            ):
                tally.limit_hit = True
                return None
            return await records.claim_scan(
                conn, per_sender=self._settings.max_reads_per_sender_per_day, listed_only=True
            )

    async def _guarded(self, task: TaskContext, row: records.ScanRow, tally: ScanTally) -> None:
        """Scan one mail; whatever goes wrong is logged by type and place, and the mail is tried later."""
        try:
            await self._scan_mail(task, row, tally)
        except Exception as err:  # the job runner's boundary: one hostile file must not stop the task
            # Nothing of the file, the subject or the text is logged (R-I5).
            logger.warning("inbox scan failed (%s at %s)", type(err).__name__, error_where(err))
            async with task.transaction() as conn:
                await records.retry_scan(conn, row.id, give_up_note=SCAN_FAILED)

    async def _scan_mail(self, task: TaskContext, row: records.ScanRow, tally: ScanTally) -> None:
        try:
            files = await self._mail.attachments(row.message_id)
        except StorageRefused:
            await self._end(task, row)
            return
        except StorageUnavailable:
            await self._later(task, row, give_up_note=None)
            return
        picked = pick_pdfs(files, max_pdfs=self._settings.max_pdfs_per_mail, max_bytes=self._max_bytes)
        async with task.transaction() as conn:
            for position in picked.too_big:
                await records.log_read(conn, records.ReadLog(row.message_id, position, "too_big"))
        async with task.transaction() as conn:
            judged = await records.judged_positions(conn, row.message_id)
        for candidate in picked.to_read:
            if candidate.position in judged:
                continue
            if not await self._one_pdf(task, row, candidate, tally):
                return
        await self._end(task, row)

    async def _one_pdf(
        self, task: TaskContext, row: records.ScanRow, candidate: Candidate, tally: ScanTally
    ) -> bool:
        """Judge one PDF; False when the mail's scan must stop here (it was retried or deferred)."""
        if not await self._count_attempt(task, row, tally):
            return False
        invoice = await self._read_issuers_pdf(task, row, candidate, tally)
        if invoice is None:
            return True
        if await self._close_if_held(task, row, candidate, invoice):
            return True
        answer = await self._checker.confirm(invoice)
        if answer is Confirmation.NO_ANSWER:
            await self._later(task, row, give_up_note=SUNAT_DOWN)
            return False
        if answer is Confirmation.UNCONFIRMED:
            async with task.transaction() as conn:
                await records.log_read(
                    conn,
                    records.ReadLog(
                        row.message_id, candidate.position, "unconfirmed", invoice.issuer, invoice.doc
                    ),
                )
                await records.note_unconfirmed(conn, row.id)
            return True
        return await self._register(task, row, candidate, invoice, tally)

    async def _read_issuers_pdf(
        self, task: TaskContext, row: records.ScanRow, candidate: Candidate, tally: ScanTally
    ) -> MailInvoice | None:
        """Read the PDF; None, with the read logged, when it is no invoice or the sender is not its issuer."""
        invoice = await self._checker.read(candidate.file.data)
        tally.read += 1
        if invoice is not None:
            async with task.transaction() as conn:
                if await records.issuer_is_sender(conn, row.sender, invoice.issuer):
                    return invoice
            # SUNAT confirms an invoice exists, not whose it is: only the issuer's own mail registers (R-I22).
        await self._log(task, _read_log(row, candidate, "not_invoice"))
        return None

    async def _count_attempt(self, task: TaskContext, row: records.ScanRow, tally: ScanTally) -> bool:
        """Write the attempt before the read, in its own commit, so a failed read still counts (R-I21)."""
        async with task.transaction() as conn:
            if await self._over_a_limit(conn, row, tally):
                await records.defer_scan(conn, row.id)
                return False
            await records.note_attempt(conn, row.message_id, row.sender)
            return True

    async def _over_a_limit(self, conn: records.Conn, row: records.ScanRow, tally: ScanTally) -> bool:
        """Both read limits again before each PDF: one mail holds several PDFs (R-I21)."""
        if await records.reads_today(conn) >= self._settings.max_reads_per_day:
            tally.limit_hit = True
            return True
        return (
            await records.sender_reads_today(conn, row.sender) >= self._settings.max_reads_per_sender_per_day
        )

    async def _holder(self, conn: records.Conn, invoice: MailInvoice) -> int | None:
        """Capture's invoice that already holds this number, or one an earlier mail registered (R-I17)."""
        found = (await capture_lookup.held(conn, invoice.issuer, [invoice.doc])).get(invoice.doc)
        if found is not None:
            return found.invoice_id
        return await records.registered_for(conn, invoice.issuer, invoice.doc)

    async def _close_if_held(
        self, task: TaskContext, row: records.ScanRow, candidate: Candidate, invoice: MailInvoice
    ) -> bool:
        async with task.transaction() as conn:
            await self._registrar.lock(conn, task.owner)
            holder = await self._holder(conn, invoice)
            if holder is None:
                return False
            read = records.ReadLog(
                row.message_id, candidate.position, "held", invoice.issuer, invoice.doc, holder
            )
            await records.log_read(conn, read)
            await records.close_registered(conn, row.id, holder)
            return True

    async def _register(
        self,
        task: TaskContext,
        row: records.ScanRow,
        candidate: Candidate,
        invoice: MailInvoice,
        tally: ScanTally,
    ) -> bool:
        """Register a confirmed invoice in the owner's name and tell them once (R-I18)."""
        async with task.transaction() as conn:
            await self._registrar.lock(conn, task.owner)
            state = await records.lock_open(conn, row.id)
            if state not in ("pending", "seen"):
                # The admin took the mail while SUNAT answered. A link in progress can still be undone, so
                # the mail waits for the scan; a linked or ignored one is theirs for good.
                if state == "linking":
                    await records.defer_scan(conn, row.id)
                else:
                    await records.finish_scan(conn, row.id)
                return False
            holder = await self._holder(conn, invoice)  # another scan may have won while SUNAT answered
            if holder is not None:
                await records.log_read(
                    conn,
                    records.ReadLog(
                        row.message_id, candidate.position, "held", invoice.issuer, invoice.doc, holder
                    ),
                )
                await records.close_registered(conn, row.id, holder)
                return True
            if await records.registered_today(conn) >= self._settings.max_registered_per_day:
                await records.defer_scan(conn, row.id)
                tally.limit_hit = True
                return False
            channel = await store.last_inbound_channel(conn, task.owner) or DEFAULT_CHANNEL
            try:
                invoice_id = await self._registrar.register(
                    conn, task.owner, channel, candidate.file.data, ack=False
                )
            except InvoiceRefused:
                await records.log_read(conn, _read_log(row, candidate, "not_invoice"))
                return True
            await task.notify(
                conn,
                task.owner,
                texts_es.MAIL_INVOICE,
                sender=shown.address(row.sender) or task.texts[texts_es.NO_SENDER],
                subject=row.subject or task.texts[texts_es.NO_SUBJECT],
                id=invoice_id,
            )
            await records.log_read(conn, _read_log(row, candidate, "registered", invoice, invoice_id))
            await records.close_registered(conn, row.id, invoice_id)
            tally.registered += 1
            return True

    async def _log(self, task: TaskContext, read: records.ReadLog) -> None:
        async with task.transaction() as conn:
            await records.log_read(conn, read)

    async def _later(self, task: TaskContext, row: records.ScanRow, *, give_up_note: str | None) -> None:
        async with task.transaction() as conn:
            await records.retry_scan(conn, row.id, give_up_note=give_up_note)

    async def _end(self, task: TaskContext, row: records.ScanRow) -> None:
        async with task.transaction() as conn:
            await records.finish_scan(conn, row.id)
