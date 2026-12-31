"""The ``email_inbox`` fetcher: find an invoice's files in the flow's mailboxes (S11.9, R-5.2).

A flow's mailboxes are searched at the same time and their mails are read as one list, so every
rule below holds across them (D278). Each one is searched for the invoice's exact and
zero-padded name, then by serie; only recent messages with a matching serie-numero attachment
are looked at. Each XML download is capped and tried in turn, and the first one that matches the
invoice wins. The PDF beside that XML is taken too. The fetcher never raises for an expected
outcome: a missing mail or a sign-in need is a reason code.
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Awaitable, Sequence
from dataclasses import dataclass, replace
from datetime import date, timedelta
from pathlib import Path
from typing import Literal, Protocol

import httpx

from invoicebot.auth.msal_cache import AuthRequired
from invoicebot.config.models import InboxAccount, MediaMaxBytes
from invoicebot.extract.ubl import XmlRejected, matches_invoice, parse_invoice_xml
from invoicebot.fetchers.base import (
    FetchedFile,
    FetchInvoice,
    FetchReason,
    FetchResult,
    MailboxError,
    is_pdf,
)
from invoicebot.fetchers.graph_mail import MailAttachment, MailMessage
from invoicebot.fetchers.pdf_match import names_invoice
from invoicebot.fetchers.portal import invoice_reading, sha256_hex
from invoicebot.kernel.files import FileReader

logger = logging.getLogger(__name__)

#: The newest messages Graph is asked for; the invoice's own mail is near the top (S11.9).
SEARCH_TOP = 25
#: XML attachments downloaded per fetch before the fetcher gives up (S11.9).
MAX_XML_DOWNLOADS = 5
#: PDF downloads tried to find one that names the invoice (D242). Each read may take the helper's whole
#: timeout, so the count keeps the search inside the job's lease.
MAX_PDF_DOWNLOADS = 3
#: How far before the invoice date a message may have arrived (S11.9).
DATE_SLACK = timedelta(days=1)
#: How long one mailbox may take to search, so a slow search leaves time for the others (D278).
#: shortcut: listings and downloads have only the client's timeout per call; the worker's lease ends the rest.
SEARCH_TIMEOUT_S = 120


class Mailbox(Protocol):
    """One flow's mailbox, read through an injected client (S11.9, R-5.2)."""

    async def search(self, term: str, top: int) -> list[MailMessage]:
        """Return up to ``top`` recent messages with attachments that match ``term``."""
        ...

    async def attachments(self, message_id: str) -> list[MailAttachment]:
        """Return the file attachments of ``message_id``."""
        ...

    async def download(self, message_id: str, attachment_id: str, max_bytes: int) -> bytes:
        """Return one attachment's bytes.

        Raises:
            ValueError: the attachment is larger than ``max_bytes``; the fetcher skips it.
        """
        ...


@dataclass(frozen=True)
class _Match:
    """The message whose XML matched, with the attachments already listed for it."""

    message: MailMessage
    attachment: MailAttachment
    data: bytes
    attachments: tuple[MailAttachment, ...]
    #: The PDF that belongs with the XML, once it was looked for.
    pdf: bytes | None = None


@dataclass
class _XmlTally:
    """What one look at the XMLs used up and saw, beside the match itself."""

    downloaded: int = 0
    #: PDFs beside a matching XML that did not serve; they count against ``MAX_PDF_DOWNLOADS``.
    pdfs_tried: int = 0
    #: The last rejection, or the mismatch once there was one.
    reason: FetchReason | None = None
    #: A matching name was left unread at the cap, so what it says is not known.
    unread: bool = False

    def reject(self, reason: FetchReason) -> None:
        """Note why an XML was not used."""
        self.reason = _keep_mismatch(self.reason, reason)


@dataclass(frozen=True)
class NamedMailbox:
    """One of a flow's mailboxes, with the account to name when it needs a sign-in (D278)."""

    inbox: InboxAccount
    mailbox: Mailbox


class _MailboxDown(Exception):
    """A mailbox stopped answering; the pool has already noted which one and why (D278)."""


class _Pool:
    """A flow's mailboxes read as one during one fetch (D278).

    A message id carries its mailbox's position, so equal ids of two mailboxes stay apart. A
    mailbox that fails is noted and its messages leave the pool. Attachment lists are kept, so
    a message is listed once however many times it is looked at.
    """

    def __init__(self, mailboxes: Sequence[NamedMailbox]) -> None:
        self._mailboxes = mailboxes
        self._found: dict[int, list[MailMessage]] = {}
        self._attachments: dict[str, list[MailAttachment]] = {}
        self._down: dict[int, FetchReason] = {}
        #: The mailboxes that returned mail, even if they failed later.
        self._showed_mail: set[int] = set()

    async def search(self, terms: Sequence[str]) -> None:
        """Search every mailbox at the same time, each for every term; a failed one is noted."""
        async with asyncio.TaskGroup() as group:
            for index in range(len(self._mailboxes)):
                group.create_task(self._search_one(index, terms))

    async def _search_one(self, index: int, terms: Sequence[str]) -> None:
        """Keep one mailbox's messages, once each, unless it fails."""
        mailbox = self._mailboxes[index].mailbox
        searches: list[list[MailMessage]] = []
        try:
            async with asyncio.timeout(SEARCH_TIMEOUT_S):
                for term in terms:
                    searches.append(await self._answer(index, mailbox.search(term, SEARCH_TOP)))
                    if searches[-1]:
                        self._showed_mail.add(index)
        except _MailboxDown:
            return
        except TimeoutError as err:
            self._note_technical(index, err)
            return
        self._found[index] = [
            replace(message, id=f"{index}:{message.id}") for message in _merge_messages(searches)
        ]

    def messages(self) -> list[MailMessage]:
        """Return the messages of the mailboxes that still answer, the main one's first."""
        return [
            message
            for index, messages in sorted(self._found.items())
            if index not in self._down
            for message in messages
        ]

    async def attachments(self, message_id: str) -> list[MailAttachment]:
        """Return the file attachments of ``message_id``, asking its mailbox only once."""
        if message_id not in self._attachments:
            index, own_id = _split_id(message_id)
            listing = self._mailboxes[index].mailbox.attachments(own_id)
            self._attachments[message_id] = await self._answer(index, listing)
        return self._attachments[message_id]

    async def download(self, message_id: str, attachment: MailAttachment, max_bytes: int) -> bytes | None:
        """Return the attachment's bytes, or ``None`` when it is over ``max_bytes`` (R-5.6)."""
        index, own_id = _split_id(message_id)
        try:
            return await self._answer(
                index, self._mailboxes[index].mailbox.download(own_id, attachment.id, max_bytes)
            )
        except ValueError:
            return None

    async def _answer[T](self, index: int, call: Awaitable[T]) -> T:
        """Return a mailbox's answer, or note why it failed and raise ``_MailboxDown``."""
        try:
            return await call
        except AuthRequired as err:
            self._down[index] = FetchReason.AUTH_REQUIRED
            raise _MailboxDown from err
        except (MailboxError, httpx.HTTPError) as err:
            self._note_technical(index, err)
            raise _MailboxDown from err

    def _note_technical(self, index: int, err: Exception) -> None:
        """Note and log that a mailbox broke, naming it: the log is the only trace when another answers."""
        inbox = self._mailboxes[index].inbox
        self._down[index] = FetchReason.TECHNICAL
        logger.warning(
            "email inbox fetch failed",
            extra={"error": type(err).__name__, "provider": inbox.provider, "account": inbox.account},
        )

    def failure(self) -> FetchReason | None:
        """Return why no mailbox answers, or ``None`` while one does.

        A sign-in wins over a technical failure: it waits on the whole retry schedule.
        """
        if len(self._down) < len(self._mailboxes):
            return None
        needs_sign_in = FetchReason.AUTH_REQUIRED in self._down.values()
        return FetchReason.AUTH_REQUIRED if needs_sign_in else FetchReason.TECHNICAL

    def may_hide_a_pdf(self) -> bool:
        """Whether a failed mailbox may hold a PDF or XML that contradicts the one found (D242, D278).

        One that broke may answer at the next look, and one that showed mail before it failed holds
        something unread. One that only needs a sign-in can stay so for weeks, so nothing waits for it.
        """
        return any(
            reason is FetchReason.TECHNICAL or index in self._showed_mail
            for index, reason in self._down.items()
        )

    def sign_ins(self) -> tuple[InboxAccount, ...]:
        """Return the mailboxes that need a sign-in, the main one first."""
        return tuple(
            self._mailboxes[index].inbox
            for index, reason in sorted(self._down.items())
            if reason is FetchReason.AUTH_REQUIRED
        )


class EmailInboxFetcher:
    """Find an invoice's XML and PDF in a flow's mailboxes (S11.9, R-5.2, D278)."""

    def __init__(
        self,
        mailboxes: Sequence[NamedMailbox],
        max_bytes: MediaMaxBytes,
        reader: FileReader | None = None,
    ) -> None:
        self._mailboxes = mailboxes
        self._max_bytes = max_bytes
        self._reader = reader

    async def fetch(self, invoice: FetchInvoice, out_dir: Path) -> FetchResult:
        """Fetch ``invoice`` from the mailboxes and report why (S11.9, R-5.2).

        A mailbox that fails is left out and the others still count (D278).
        """
        pool = _Pool(self._mailboxes)
        await pool.search(_search_terms(invoice))
        result = await self._fetch(pool, invoice, out_dir)
        return replace(result, sign_ins=pool.sign_ins())

    async def _fetch(self, pool: _Pool, invoice: FetchInvoice, out_dir: Path) -> FetchResult:
        """Match over the mailboxes that answer, again without one that fails on the way."""
        while (failure := pool.failure()) is None:
            try:
                return await self._match(pool, invoice, out_dir)
            except _MailboxDown:
                continue
        return _result(failure)

    async def _match(self, pool: _Pool, invoice: FetchInvoice, out_dir: Path) -> FetchResult:
        """Match and write the files.

        Raises:
            _MailboxDown: a mailbox failed; the pool no longer holds its messages.
        """
        messages = _newest_first(pool.messages(), invoice.fecha)
        pattern = _name_pattern(invoice)
        match, tally = await self._find_xml(pool, messages, invoice, pattern)
        pdf = None if match is None else match.pdf
        # A mailed XML that contradicts the reading, or that nobody read, is evidence against a PDF alone.
        doubtful = tally.reason is FetchReason.XML_MISMATCH or tally.unread or pool.may_hide_a_pdf()
        if pdf is None and (match is None or invoice.pdf_required) and not doubtful:
            pdf = await self._find_pdf(pool, messages, invoice, pattern, tally.pdfs_tried)
        if match is not None and pdf is None and invoice.pdf_required and pool.may_hide_a_pdf():
            # The flow would drop an XML alone for good, while the failed mailbox may hold the PDF.
            return _result(FetchReason.NOT_FOUND_YET)
        files = [] if match is None else [_write("xml", match.data, out_dir)]
        if pdf is not None:
            files.append(_write("pdf", pdf, out_dir))
        if not files:
            return _result(tally.reason if tally.reason is not None else FetchReason.NOT_FOUND_YET)
        return FetchResult(FetchReason.OK, tuple(files), None)

    async def _find_pdf(
        self,
        pool: _Pool,
        messages: list[MailMessage],
        invoice: FetchInvoice,
        pattern: re.Pattern[str],
        tried: int,
    ) -> bytes | None:
        """Return the one PDF that names the invoice, when no XML is needed (R-5.2, D242).

        Mail is unsigned, so two different PDFs that both pass leave neither. ``tried`` is how many
        PDF downloads this look already used.
        """
        reader = self._reader
        if reader is None or invoice.xml_required:
            return None
        found: set[bytes] = set()
        for message in messages:
            for attachment in await pool.attachments(message.id):
                if not _matches(attachment, ".pdf", pattern) or attachment.size > self._max_bytes.pdf:
                    continue
                if tried >= MAX_PDF_DOWNLOADS:
                    # One left unread could differ from the one found.
                    return None
                tried += 1
                data = await pool.download(message.id, attachment, self._max_bytes.pdf)
                if data is None or not is_pdf(data):
                    continue
                if await names_invoice(reader, data, invoice, need_issuer=True):
                    found.add(data)
        return _only(found)

    async def _find_xml(
        self,
        pool: _Pool,
        messages: list[MailMessage],
        invoice: FetchInvoice,
        pattern: re.Pattern[str],
    ) -> tuple[_Match | None, _XmlTally]:
        """Return the first matching XML, preferring one with its PDF when a PDF is needed (R-5.6, D278)."""
        tally = _XmlTally()
        bare: _Match | None = None
        for message in messages:
            match = await self._xml_in_message(pool, message, invoice, pattern, tally)
            if match is not None:
                match = replace(match, pdf=await self._pdf(pool, match, invoice, pattern))
                if match.pdf is not None or not invoice.pdf_required:
                    return match, tally
                bare = bare or match
                tally.pdfs_tried += any(_name_is_pdf(attachment) for attachment in match.attachments)
            if tally.unread or tally.pdfs_tried >= MAX_PDF_DOWNLOADS:
                break
        return bare, tally

    async def _xml_in_message(
        self,
        pool: _Pool,
        message: MailMessage,
        invoice: FetchInvoice,
        pattern: re.Pattern[str],
        tally: _XmlTally,
    ) -> _Match | None:
        """Return one message's matching XML, noting in ``tally`` what was read and refused."""
        attachments = await pool.attachments(message.id)
        for attachment in attachments:
            if not _matches(attachment, ".xml", pattern):
                continue
            if attachment.size > self._max_bytes.xml:
                tally.reject(FetchReason.XML_INVALID)
                continue
            if tally.downloaded >= MAX_XML_DOWNLOADS:
                tally.unread = True
                return None
            data = await pool.download(message.id, attachment, self._max_bytes.xml)
            if data is None:
                tally.reject(FetchReason.XML_INVALID)
                continue
            tally.downloaded += 1
            reason = _xml_outcome(data, invoice)
            if reason is None:
                return _Match(message, attachment, data, tuple(attachments))
            tally.reject(reason)
        return None

    async def _pdf(
        self, pool: _Pool, match: _Match, invoice: FetchInvoice, pattern: re.Pattern[str]
    ) -> bytes | None:
        """Return the PDF that belongs with the matching XML, or ``None`` (R-5.6).

        Where no XML is required the XML is dropped later, so a PDF its name does not tie to the invoice
        must name it in its own text.
        """
        pdfs = [attachment for attachment in match.attachments if _matches(attachment, ".pdf", pattern)]
        if not pdfs:
            only = [attachment for attachment in match.attachments if _name_is_pdf(attachment)]
            if len(only) != 1:
                return None
            pdfs = only
        attachment = pdfs[0]
        if attachment.size > self._max_bytes.pdf:
            return None
        data = await pool.download(match.message.id, attachment, self._max_bytes.pdf)
        if data is None or not is_pdf(data):
            return None
        reader = self._reader
        if reader is None or invoice.xml_required or _matches(attachment, ".pdf", pattern):
            return data
        return data if await names_invoice(reader, data, invoice, need_issuer=True) else None


def _keep_mismatch(current: FetchReason | None, new: FetchReason) -> FetchReason:
    """Return ``new``, unless a mismatch was already seen: a later unreadable XML must not hide it."""
    return current if current is FetchReason.XML_MISMATCH else new


def _only(found: set[bytes]) -> bytes | None:
    """Return the single PDF found, or ``None`` when there is none or they differ."""
    return next(iter(found)) if len(found) == 1 else None


def _search_terms(invoice: FetchInvoice) -> tuple[str, ...]:
    """Return the terms to search, in order and without a repeated one (R-5.2).

    The stored numero has no leading zeros, so the exact term misses a name padded to eight
    digits; the padded term finds it. The serie alone is the broad fallback, because a serie
    search only returns the newest ``SEARCH_TOP`` mails.
    """
    terms = (
        f"{invoice.serie}-{invoice.numero}",
        f"{invoice.serie}-{invoice.numero:0>8}",
        invoice.serie,
    )
    return tuple(dict.fromkeys(terms))


def _split_id(message_id: str) -> tuple[int, str]:
    """Return the mailbox position and the mailbox's own id behind a pooled message id (D278)."""
    index, _, own_id = message_id.partition(":")
    return int(index), own_id


def _merge_messages(searches: list[list[MailMessage]]) -> list[MailMessage]:
    """Merge the searches' messages by id, keeping the order each one is first seen (R-5.2)."""
    seen: set[str] = set()
    merged: list[MailMessage] = []
    for messages in searches:
        for message in messages:
            if message.id in seen:
                continue
            seen.add(message.id)
            merged.append(message)
    return merged


def _name_pattern(invoice: FetchInvoice) -> re.Pattern[str]:
    """Compile the serie-numero name match once per fetch (S11.9)."""
    return re.compile(rf"(?<![A-Z0-9]){re.escape(invoice.serie.upper())}-0*{int(invoice.numero)}(?!\d)")


def _newest_first(messages: list[MailMessage], fecha: date) -> list[MailMessage]:
    """Return the messages received no earlier than ``fecha`` minus a day, newest first (S11.9)."""
    earliest = fecha - DATE_SLACK
    recent = [message for message in messages if message.received_at.date() >= earliest]
    return sorted(recent, key=lambda message: message.received_at, reverse=True)


def _matches(attachment: MailAttachment, extension: str, pattern: re.Pattern[str]) -> bool:
    """Return whether the attachment has ``extension`` and its name matches the invoice (S11.9)."""
    return attachment.name.lower().endswith(extension) and pattern.search(attachment.name.upper()) is not None


def _name_is_pdf(attachment: MailAttachment) -> bool:
    """Return whether the attachment is a PDF by its name's extension, case-insensitively."""
    return attachment.name.lower().endswith(".pdf")


def _xml_outcome(data: bytes, invoice: FetchInvoice) -> FetchReason | None:
    """Return why the XML is unusable, or ``None`` when it matches the invoice (R-5.6)."""
    try:
        reading = parse_invoice_xml(data)
    except XmlRejected:
        return FetchReason.XML_INVALID
    if not matches_invoice(reading, invoice_reading(invoice)):
        return FetchReason.XML_MISMATCH
    return None


def _write(kind: Literal["pdf", "xml"], data: bytes, out_dir: Path) -> FetchedFile:
    """Write ``data`` as ``out_dir/<kind>.<kind>`` and return it with its digest (R-5.6)."""
    path = out_dir / f"{kind}.{kind}"
    path.write_bytes(data)
    return FetchedFile(kind, path, len(data), sha256_hex(path))


def _result(reason: FetchReason) -> FetchResult:
    """Return a result that carries no files."""
    return FetchResult(reason, (), None)
