"""The kernel's mail ports: the invoice search of a module (R-G2) and the company mailbox (R-Q9, R-Q10)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from typing import Protocol

from invoicebot.kernel.files import MediaFile


@dataclass(frozen=True)
class MailMessage:
    """One mail that matched: the UTC date it arrived, its PDF and XML files, its sender and subject.

    ``sender`` and ``subject`` are untrusted text and may be empty.
    """

    received: date
    files: tuple[MediaFile, ...]
    sender: str = ""
    subject: str = ""


class MailSearch(Protocol):
    """A read-only mailbox search."""

    async def find(self, term: str, since: date) -> list[MailMessage]:
        """Return the recent messages matching ``term`` that arrived on ``since`` or later.

        Every message returned has at least one file, and every file is within the size limit.

        Raises:
            StorageUnavailable: the mailbox could not be read.
        """
        ...


class DraftGone(Exception):
    """The draft is no longer there: it was sent or deleted."""


class HistoryGone(Exception):
    """The mailbox no longer accepts the stored cursor, so the caller searches instead."""


@dataclass(frozen=True)
class MailDraft:
    """A mail to write: a new thread under ``subject``, or a reply in ``thread_id``.

    A reply takes its subject from the thread. ``html`` is the same mail as HTML, shown instead of
    ``body`` where it can be; whoever builds it escapes it. ``replaces`` is the
    saved draft a send writes over.
    """

    to: tuple[str, ...]
    body: str
    subject: str = ""
    cc: tuple[str, ...] = ()
    files: tuple[MediaFile, ...] = ()
    thread_id: str | None = None
    html: str = ""
    replaces: str | None = None


@dataclass(frozen=True)
class SavedDraft:
    """A draft in the mailbox and the thread it belongs to."""

    id: str
    thread_id: str


@dataclass(frozen=True)
class SentMail:
    """A sent message: its own id, which is not the draft's, and its thread."""

    message_id: str
    thread_id: str


@dataclass(frozen=True)
class ReadMail:
    """One message of the mailbox; every field but ``id``, ``thread_id`` and ``labels`` is untrusted.

    ``send_id`` is what the bot wrote on its own sends, and proves one only on a :attr:`sent` message,
    since anyone can write it on a mail to us. ``report`` is a delivery report of any kind, and
    ``bounced_id`` is the original's ``Message-ID`` when the mail system says delivery failed.
    """

    id: str
    thread_id: str
    labels: frozenset[str]
    received: datetime
    sender: str = ""
    subject: str = ""
    attachment_names: tuple[str, ...] = ()
    send_id: str = ""
    report: bool = False
    bounced_id: str = ""
    #: The addresses the report with a ``bounced_id`` says delivery failed for, lower-cased.
    failed_to: tuple[str, ...] = ()
    #: The report says every failed address does not exist.
    address_unknown: bool = False
    #: The plain text, cut; lines end in "\n". A mail with no plain-text part has none.
    body: str = ""
    #: The HTML part as text, cut, a table row on one line; a mail with no HTML part has none.
    html_text: str = ""
    #: The addresses of To and Cc, lower-cased, each once.
    recipients: tuple[str, ...] = ()
    #: ``recipients``, but none unless To and Cc are single, plain headers: what trust may use (R-G81).
    plain_recipients: tuple[str, ...] = ()
    #: Whether the mailbox's own authentication result vouches for ``sender``'s domain (R-E31).
    verified: bool = False
    #: Not verified, yet the verdict holds nothing against ``sender``: a short reason code, "" when the mail
    #: must not be shown to the admin to vouch for (R-TX13). Never an address.
    unproven: str = ""
    #: The start of the text, as one line.
    snippet: str = ""
    #: Too big to read: only the headers are known, so it has no text and no file names (E-D481).
    oversized: bool = False

    @property
    def sent(self) -> bool:
        """Whether the message left from this mailbox."""
        return "SENT" in self.labels and "DRAFT" not in self.labels


@dataclass(frozen=True)
class EveryFile:
    """All the files of one message, and whether that is really all of them (R-G79).

    ``complete`` is False when the message is gone, too large or cut at the part limit, when a file's name
    could not be parsed, or when a file may hold others inside (a zip, a saved message): what is in
    ``files`` may then miss some.
    """

    files: tuple[MediaFile, ...]
    complete: bool


@dataclass(frozen=True)
class NewMail:
    """The messages that arrived or left since a cursor, oldest first, and the cursor after them."""

    ids: tuple[str, ...]
    cursor: str


class CompanyMail(Protocol):
    """The company mailbox (R-Q9, R-Q10).

    A mail leaves only through :meth:`send_draft`, and a draft sends once. The ``send_id`` a draft is
    saved with stays on the sent message. Every method raises ``StorageUnavailable`` when a retry may
    help and ``StorageRefused`` when it cannot.
    """

    async def save_draft(self, draft: MailDraft, send_id: str, draft_id: str | None = None) -> SavedDraft:
        """Create a draft, or replace ``draft_id``.

        Raises:
            DraftGone: ``draft_id`` no longer exists.
            ValueError: an address or a header value is not one.
        """
        ...

    async def send_draft(self, draft_id: str) -> SentMail:
        """Send a saved draft.

        Raises:
            DraftGone: it was already sent or deleted.
        """
        ...

    async def find_sent(self, send_id: str, since: datetime | None, thread_id: str | None) -> SentMail | None:
        """Return the sent message carrying ``send_id``, looked for in the thread, then in Sent.

        Without ``since`` only the thread is looked at.
        """
        ...

    async def send_id_of(self, thread_id: str, message_id_header: str) -> str:
        """Return the ``send_id`` of the thread's sent message with that ``Message-ID``, or ``""``."""
        ...

    async def thread_messages(self, thread_id: str) -> tuple[str, ...]:
        """Return the ids of the thread's messages, drafts left out, oldest first; none when it is gone."""
        ...

    async def thread_headers(self, thread_id: str) -> tuple[ReadMail, ...]:
        """Return what :meth:`thread_messages` names, as their headers alone say it.

        No message is downloaded: each has its id, labels, time, sender, recipients, whether it is a
        delivery report and whether it is verified, and no subject, text or files.
        """
        ...

    async def read(self, message_id: str) -> ReadMail | None:
        """Return one message, or None when it is gone."""
        ...

    async def attachments(self, message_id: str, *, inline: bool = False) -> tuple[MediaFile, ...]:
        """Return a message's files in the order of ``attachment_names``, with their declared type.

        ``inline`` also returns the small images the body shows by Content-ID (a pasted screenshot, but also a
        logo), which ``attachment_names`` leaves out; the caller tells them apart.

        Names, types and bytes are untrusted. A message that is gone or over the size cap has none.
        """
        ...

    async def every_file(self, message_id: str) -> EveryFile:
        """Return every file part of a message, nested messages included, with no type or size filter.

        Names, types and bytes are untrusted. Say ``complete=False`` rather than leave a file out in silence.
        """
        ...

    async def cursor_now(self) -> str:
        """Return the cursor of this moment."""
        ...

    async def new_since(self, cursor: str) -> NewMail:
        """Return what is new since ``cursor``.

        Raises:
            HistoryGone: the mailbox no longer accepts ``cursor``.
        """
        ...

    async def search_since(self, day: date) -> tuple[str, ...]:
        """Return the ids of the messages of ``day`` and later, drafts left out, oldest first."""
        ...

    async def search_from(self, senders: tuple[str, ...], day: date) -> tuple[str, ...]:
        """Return the ids of the messages of ``day`` and later that the mailbox itself finds from ``senders``.

        A sender is an address or ``@domain``; drafts are left out, oldest first. The mailbox only narrows
        the list: the caller still checks each message it reads (R-TX13).
        """
        ...
