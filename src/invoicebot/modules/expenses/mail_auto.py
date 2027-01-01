"""Whether a receipt from abroad in a listed address's mail registers by itself, or asks (R-G81, E-D894).

:func:`decide` is pure: it takes what the caller found and says ``Auto`` or ``Ask(reason)``. Every doubt asks;
nothing here guesses. The file's text, names and the subject are data: only the amount, currency, date, number
and seller name the reader found are used, and none of them ever picks the seller (the listed address does),
the account or the category (the vendor's last expense does).
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Final

from invoicebot.modules.expenses import mail_receipt, reading

#: The actor an automatic registration is made by: the expense's ``created_by`` and the mail's ``decided_by``.
#: It is how "the last amount a PERSON confirmed" tells an automatic expense from one a person made (R-G81).
AUTO_ACTOR: Final = "mail:abroad"

# Why a mail asks. The first three are silent: the mail only keeps its card button (R-I24) or its warning.
UNVERIFIED: Final = "unverified"
UNLISTED: Final = "unlisted"
OLD: Final = "old"
TWO_VENDORS: Final = "two_vendors"
NOT_TO_US: Final = "not_to_us"
UNPAID: Final = "unpaid"
UNREADABLE: Final = "unreadable"
SELLER: Final = "seller"
DATE_ODD: Final = "date_odd"
CURRENCY: Final = "currency"
NUMBER_TAKEN: Final = "number_taken"
NUMBER_IN_BOOK: Final = "number_in_book"
NO_LAST: Final = "no_last"
AMOUNT_LIMIT: Final = "amount_limit"
STALE_LAST: Final = "stale_last"
BANK_MONTH: Final = "bank_month"
OPEN_SAME: Final = "open_same"
REFUSED_NUMBER: Final = "refused_number"
#: What a mail that asks is not told to the admin for: it is not theirs to decide, or it was never offered.
SILENT: Final = frozenset({UNVERIFIED, UNLISTED, OLD})

#: A paid date more than this before the mail came in, or after it, is doubted (a misread year, a wrong day).
_DATE_BEFORE: Final = timedelta(days=45)
_DATE_AFTER: Final = timedelta(days=1)
#: The most of a paper's text that is read for the seller's name.
_TEXT_MAX: Final = 200_000
#: Words that end a company's name and say nothing about which company it is.
_LEGAL = frozenset(
    {"inc", "llc", "ltd", "limited", "corp", "corporation", "co", "company", "pbc", "plc", "sas", "sa", "srl"}
    | {"gmbh", "ag", "bv", "bvba", "pte", "pty", "lp", "llp", "the", "de", "del", "la", "el", "y", "and", "e"}
)


@dataclass(frozen=True)
class Holder:
    """A visible vendor that lists the mail's sender address, as the catalog says it (E-D894)."""

    party_id: int
    names: tuple[str, ...]
    has_ruc: bool
    listed_at: datetime | None


@dataclass(frozen=True)
class MailFacts:
    """What the inbox and the catalog say about the mail, before any file is read."""

    verified: bool
    received_at: datetime | None
    holders: tuple[Holder, ...]
    #: The mail's To and Cc addresses in lower case; None when they were not kept.
    recipients: tuple[str, ...] | None = None
    #: The company mailbox's own address in lower case; "" when it is not known.
    company_address: str = ""


@dataclass(frozen=True)
class Last:
    """What the seller's earlier expenses give (R-G81); the caller reads it, never stores it twice.

    ``confirmed`` and ``currency`` are those of the seller's last receipt a PERSON confirmed; the account and
    the category are those of its last expense of any kind, each None when it is no longer valid.
    """

    currency: str | None
    confirmed: Decimal | None
    account_code: str | None
    category_id: int | None


@dataclass(frozen=True)
class Auto:
    """Register this receipt with no tap."""

    party_id: int
    name: str
    receipt_no: str
    amount: Decimal
    currency: str
    paid_on: date
    account_code: str
    category_id: int


@dataclass(frozen=True)
class Ask:
    """Do not register; ``reason`` is one of the constants above."""

    reason: str

    @property
    def silent(self) -> bool:
        """Whether the admin is not told (the mail only keeps its button or its warning)."""
        return self.reason in SILENT


def check_sender(mail: MailFacts) -> Ask | Holder:
    """Return the one vendor this mail may register for, or why it may not (before any file is read).

    An unverified sender, an unlisted address, a mail older than its listing and an address on two vendors
    each ask, and so does a mail the company's own address is not among the To or Cc of (or whose
    recipients were not kept): a receipt resent from another customer's mailbox is not ours.
    """
    if not mail.verified:
        return Ask(UNVERIFIED)
    if not mail.holders:
        return Ask(UNLISTED)
    if len(mail.holders) > 1:
        return Ask(TWO_VENDORS)
    (holder,) = mail.holders
    # Only a vendor with no RUC (its papers are not SUNAT's) and an address with a recorded moment of listing.
    if holder.has_ruc or holder.listed_at is None:
        return Ask(UNLISTED)
    if mail.received_at is None or mail.received_at <= holder.listed_at:
        return Ask(OLD)
    # Sent to the company's own address, in To or Cc; a mail with no recipients kept asks.
    to_us = bool(mail.company_address) and mail.company_address in (mail.recipients or ())
    return holder if to_us else Ask(NOT_TO_US)


def _words(name: str) -> frozenset[str]:
    """The words of a company name, folded and without its legal form."""
    plain = "".join(ch if ch.isalnum() else " " for ch in reading.fold(name))
    return frozenset(word for word in plain.split() if word not in _LEGAL and len(word) > 1)


def names_seller(text: str, names: Iterable[str]) -> bool:
    """Whether the paper's text names the listed vendor: every word of one of its names is in the text.

    The address the admin listed proves who sent the mail; this only catches a paper that is about ANOTHER
    seller, or none (a shared sender such as a payment processor). "Anthropic, PBC" is "Anthropic".
    """
    paper = _words(text[:_TEXT_MAX])
    return any((known := _words(name)) and known <= paper for name in names if name)


def _within_limit(amount: Decimal, confirmed: Decimal, percent: int) -> bool:
    """Whether ``amount`` is within ``percent`` of ``confirmed`` (which is above zero)."""
    return abs(amount - confirmed) * 100 <= confirmed * percent


def _doubt_of_paper(mail: MailFacts, choice: mail_receipt.Choice, text: str, holder: Holder) -> Ask | None:
    """Why the paper itself asks, or None: a paid receipt whose every field was read, of the listed seller."""
    if choice.kind == mail_receipt.UNPAID:
        return Ask(UNPAID)
    found = choice.found
    if choice.kind != mail_receipt.FOUND or found is None or not found.paid:
        return Ask(UNREADABLE)
    if (
        found.receipt_no is None
        or found.amount is None
        or found.amount <= 0
        or found.currency is None
        or found.paid_on is None
        or found.other_amounts
    ):
        return Ask(UNREADABLE)
    if not names_seller(text, holder.names):
        return Ask(SELLER)
    received = mail.received_at
    if (
        received is not None
        and not received.date() - _DATE_BEFORE <= found.paid_on <= received.date() + _DATE_AFTER
    ):
        return Ask(DATE_ODD)
    return None


@dataclass(frozen=True)
class Book:
    """What the caller found in the books about this receipt (R-G81); each flag asks and saves nothing.

    ``number_taken``: the seller's number is on a standing expense. ``in_book``: a book row's concept holds
    it (a hand-typed row can). ``refused_number``: it was on an automatic expense the admin annulled or
    corrected, and must never come back by itself. ``open_same``: the seller has a standing expense of the
    same amount and currency, a few days apart, still without its invoice (it may be this very receipt,
    paid another way). ``closed_months``: the ``(account, year, month)`` the bank closed or matched.
    """

    number_taken: bool = False
    in_book: bool = False
    refused_number: bool = False
    open_same: bool = False
    closed_months: frozenset[tuple[str, int, int]] = frozenset()


def _doubt_of_number(book: Book) -> Ask | None:
    """Why the receipt's number asks, or None: no book holds it."""
    if book.number_taken:
        return Ask(NUMBER_TAKEN)
    if book.refused_number:
        return Ask(REFUSED_NUMBER)
    return Ask(NUMBER_IN_BOOK) if book.in_book else None


def _doubt_of_last(found: reading.ProofReading, last: Last | None, limit_percent: int) -> Ask | None:
    """Why the last receipt asks, or None: same currency, near the amount, account and category valid."""
    assert found.amount is not None  # noqa: S101  # nosec B101  # _doubt_of_paper asked otherwise
    if last is None or last.confirmed is None or last.confirmed <= 0 or last.currency is None:
        return Ask(NO_LAST)
    if last.currency != found.currency:
        return Ask(CURRENCY)
    if not _within_limit(found.amount, last.confirmed, limit_percent):
        return Ask(AMOUNT_LIMIT)
    if last.account_code is None or last.category_id is None:
        return Ask(STALE_LAST)
    return None


def _doubt_of_history(
    found: reading.ProofReading, last: Last | None, book: Book, limit_percent: int
) -> Ask | None:
    """Why the seller's history asks, or None: the number is new, and the receipt is like the last one."""
    assert found.amount is not None  # noqa: S101  # nosec B101  # _doubt_of_paper asked otherwise
    assert found.paid_on is not None  # noqa: S101  # nosec B101
    if (doubt := _doubt_of_number(book) or _doubt_of_last(found, last, limit_percent)) is not None:
        return doubt
    assert last is not None  # noqa: S101  # nosec B101  # _doubt_of_last asked otherwise
    assert last.account_code is not None  # noqa: S101  # nosec B101
    if (last.account_code, found.paid_on.year, found.paid_on.month) in book.closed_months:
        return Ask(BANK_MONTH)
    return Ask(OPEN_SAME) if book.open_same else None


def decide(  # noqa: PLR0913  # the facts of one decision, each needed by its own rule
    mail: MailFacts,
    choice: mail_receipt.Choice,
    text: str,
    last: Last | None,
    *,
    book: Book,
    limit_percent: int,
    untidy: bool = False,
) -> Auto | Ask:
    """Say whether the mail's receipt registers by itself, or why it asks (R-G81).

    ``text`` is the chosen paper's text, read only for the seller's name. ``book`` is what the books say
    about the receipt. ``untidy`` says the mail held more than one paid receipt, more PDFs than are read, or
    a PDF that was skipped; any of those asks, since what was not read may matter.
    """
    holder = check_sender(mail)
    if isinstance(holder, Ask):
        return holder
    if untidy:
        return Ask(UNREADABLE)
    doubt = _doubt_of_paper(mail, choice, text, holder)
    if doubt is not None:
        return doubt
    found = choice.found
    assert found is not None  # noqa: S101  # nosec B101  # _doubt_of_paper asked otherwise
    doubt = _doubt_of_history(found, last, book, limit_percent)
    if doubt is not None:
        return doubt
    assert last is not None  # noqa: S101  # nosec B101  # _doubt_of_history asked otherwise
    assert found.receipt_no is not None  # noqa: S101  # nosec B101
    assert found.amount is not None  # noqa: S101  # nosec B101
    assert found.currency is not None  # noqa: S101  # nosec B101
    assert found.paid_on is not None  # noqa: S101  # nosec B101
    assert last.account_code is not None  # noqa: S101  # nosec B101
    assert last.category_id is not None  # noqa: S101  # nosec B101
    return Auto(
        holder.party_id,
        holder.names[0],
        found.receipt_no,
        found.amount,
        found.currency,
        found.paid_on,
        last.account_code,
        last.category_id,
    )
