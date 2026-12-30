"""The port the inbox uses to judge a mailed PDF as an invoice for the company (R-I15, R-I16).

The ERP never imports capture's reader or SUNAT's check: the app hands in one object that does both.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Protocol


@dataclass(frozen=True)
class MailInvoice:
    """A PDF that reads as a factura or boleta made out to the company."""

    #: The issuer's RUC.
    issuer: str
    #: ``SERIE-NUMBER`` as capture stores it, so capture's held numbers match it.
    doc: str
    #: What the reader gave, for the SUNAT check; only the checker that made it opens it.
    reading: object


class Confirmation(Enum):
    """What SUNAT said about a mailed invoice."""

    CONFIRMED = "confirmed"
    #: SUNAT answered: not found, annulled, or not authorized.
    UNCONFIRMED = "unconfirmed"
    #: SUNAT gave no usable answer; asking again later may work.
    NO_ANSWER = "no_answer"


class MailInvoiceChecker(Protocol):
    """Reads a mailed PDF the way capture will, and asks SUNAT about it.

    Neither method raises for a file it cannot use or an answer it cannot get: they return ``None`` and
    ``NO_ANSWER``. Cancellation passes through. Nothing of the file's text is logged.
    """

    async def read(self, pdf: bytes) -> MailInvoice | None:
        """Return the invoice, or None when the PDF is not a factura or boleta to the company."""

    async def confirm(self, invoice: MailInvoice) -> Confirmation:
        """Ask SUNAT about ``invoice``; only ``CONFIRMED`` stands for it."""
