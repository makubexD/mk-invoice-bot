"""The ERP's SUNAT issuing doorway: documents, errors and the ``Issuer`` Protocol (R-E43 to R-E45).

It imports only the standard library, so any module may import it. Documents are
plain data; building and signing the XML belongs to an adapter.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import Literal, Protocol

IssueState = Literal["accepted", "rejected", "pending", "absent"]
NotSentReason = Literal["unavailable", "access", "data"]


@dataclass(frozen=True)
class InvoiceLine:
    """One line of an invoice."""

    quantity: Decimal
    unit: str
    description: str
    unit_price: Decimal
    amount: Decimal


@dataclass(frozen=True)
class Invoice:
    """The data of an invoice (kind ``invoice``)."""

    series: str
    number: int
    issued_on: date
    customer_name: str
    customer_tax_id: str
    customer_address: str
    customer_country: str
    currency: str
    lines: tuple[InvoiceLine, ...]
    total: Decimal
    observation: str


@dataclass(frozen=True)
class CreditNote:
    """A credit note reversing the whole of ``invoice`` (kind ``credit_note``)."""

    series: str
    number: int
    issued_on: date
    invoice_doc: str
    invoice: Invoice


@dataclass(frozen=True)
class Plate:
    """A vehicle plate and its TUC."""

    plate: str
    tuc: str


@dataclass(frozen=True)
class Guide:
    """The data of a transport guide (kind ``guide``)."""

    series: str
    number: int
    issued_at: datetime
    origin_address: str
    origin_annex: str
    terminal_name: str
    terminal_ruc: str
    terminal_address: str
    dam: str
    container: str
    seals: tuple[str, ...]
    gross_kg: Decimal
    pallets: int
    cases: int
    carrier_name: str
    carrier_ruc: str
    carrier_mtc: str
    plates: tuple[Plate, ...]
    driver_name: str
    driver_dni: str
    driver_licence: str


Document = Invoice | CreditNote | Guide


@dataclass(frozen=True)
class Prepared:
    """A built and signed document, ready to send. The XML never shows in ``repr``."""

    doc: str
    kind: str
    environment: str
    xml: bytes = field(repr=False)
    sha256: str


@dataclass(frozen=True)
class Answer:
    """What SUNAT said about a document.

    ``matches``: whether SUNAT's record is the XML asked about; ``None`` when it cannot tell.
    """

    state: IssueState
    code: str = ""
    message: str = ""
    notes: tuple[str, ...] = ()
    cdr: bytes | None = field(default=None, repr=False)
    pdf: bytes | None = field(default=None, repr=False)
    ticket: str = ""
    matches: bool | None = None


class IssueError(Exception):
    """Base of every error an ``Issuer`` raises."""


class IssueNotSent(IssueError):
    """Nothing left the bot, or SUNAT cannot be asked.

    ``reason``: ``unavailable`` (connection or outage), ``access`` (credentials or
    certificate) or ``data`` (SUNAT or the issuer refused the data).
    """

    def __init__(self, reason: NotSentReason) -> None:
        """Keep the reason."""
        super().__init__(reason)
        self.reason = reason


class IssueUnclear(IssueError):
    """The document may have left, or SUNAT says its number is already registered.

    ``duplicate``: SUNAT answered that the number is already registered.
    """

    def __init__(self, ticket: str = "", *, duplicate: bool = False) -> None:
        """Keep the ticket, if any, and the duplicate flag."""
        super().__init__("unclear")
        self.ticket = ticket
        self.duplicate = duplicate


class Issuer(Protocol):
    """Issues documents through SUNAT, for one environment.

    Invariants every implementer keeps:

    - Sending the same ``Prepared`` twice never registers two documents (the fake
      shows it; the real one depends on L9).
    - ``send`` and ``status`` refuse a ``Prepared`` of another environment than the
      issuer's, with ``IssueNotSent("data")``.
    - ``status`` raises ``IssueNotSent("unavailable")`` when SUNAT cannot be asked.
    - Neither a document's XML nor a secret appears in a log or an error.
    """

    def kinds(self) -> frozenset[str]:
        """The kinds (``guide``, ``invoice``, ``credit_note``) this issuer can issue."""
        ...

    def prepare(self, document: Document) -> Prepared:
        """Build and sign the document. Raises only ``IssueNotSent``."""
        ...

    def send(self, prepared: Prepared) -> Answer:
        """Send it to SUNAT. Raises ``IssueNotSent`` or ``IssueUnclear``."""
        ...

    def status(self, prepared: Prepared, ticket: str) -> Answer:
        """Ask SUNAT about that document or ticket."""
        ...
