"""The mailbox search an ERP module uses to find an invoice's files (R-G2)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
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
