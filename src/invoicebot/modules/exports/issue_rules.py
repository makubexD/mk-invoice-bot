"""When "Emitir" is offered for a guide, an invoice or a credit note (R-E40, R-E41, E-D607, E-D609, E-D610).

One pure function per kind over plain facts. Nothing here reads the database or sums anything: the
invoice and credit-note rules look only at who issued each filed document, because a document made in
SOL ends "Emitir" for its kind on that operation.
"""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass
from datetime import datetime

from invoicebot.modules.exports.issues import GIVING_UP_WATCH, UNRESOLVED, Environment, Kind

#: The only payment terms an invoice is issued for (E-D607).
PAYMENT_TERMS = "Contado"


def is_cash(payment_terms: str) -> bool:
    """Whether the payment terms setting is "Contado", however its capitals or spaces were typed."""
    return unicodedata.normalize("NFKC", payment_terms).strip().casefold() == PAYMENT_TERMS.casefold()


@dataclass(frozen=True, slots=True)
class Facts:
    """What the operation, the switch and the person say, the same for every kind."""

    is_admin: bool
    closed: bool
    cancelled: bool
    sale_cancelled: bool
    kinds: frozenset[str]  # the switch's ``kinds``
    environment: Environment  # the switch's environment
    issuer_kinds: frozenset[str]  # ``Issuer.kinds()``
    series: str  # the kind's series setting; empty means "falta"
    now: datetime


@dataclass(frozen=True, slots=True)
class Attempt:
    """One earlier attempt of the kind on this operation."""

    state: str
    duplicate: bool  # ended with EM-555 when also given up
    given_up_at: datetime | None


@dataclass(frozen=True, slots=True)
class Filed:
    """One document filed on the operation: its kind, and who made it."""

    kind: str
    by_bot: bool
    environment: str | None  # the bot's environment; None for a document made in SOL
    reversed: bool  # an invoice the bot issued that an accepted credit note of the bot reverses


def _blocked_by_attempts(attempts: tuple[Attempt, ...], now: datetime) -> bool:
    """An unresolved attempt, one given up inside the watch window, or one ended with EM-555."""
    for attempt in attempts:
        if attempt.state in UNRESOLVED:
            return True
        if attempt.state == "abandoned":
            if attempt.duplicate:
                return True
            if attempt.given_up_at is not None and now - attempt.given_up_at < GIVING_UP_WATCH:
                return True
    return False


def _open(kind: Kind, facts: Facts, attempts: tuple[Attempt, ...]) -> bool:
    """The rules every kind shares: admin, switched on, a series, an open operation, no blocking attempt."""
    return (
        facts.is_admin
        and kind in facts.kinds
        and kind in facts.issuer_kinds
        and bool(facts.series)
        and not (facts.closed or facts.cancelled or facts.sale_cancelled)
        and not _blocked_by_attempts(attempts, facts.now)
    )


def guide_offered(
    facts: Facts, attempts: tuple[Attempt, ...], filed: tuple[Filed, ...], *, guide_done: bool, to_port: bool
) -> bool:
    """A guide, while the guide step is open, the load is not "Va al puerto" and no guide file is filed."""
    return (
        _open("guide", facts, attempts)
        and not guide_done
        and not to_port
        and not any(doc.kind == "guide" for doc in filed)
    )


def invoice_offered(
    facts: Facts, attempts: tuple[Attempt, ...], filed: tuple[Filed, ...], *, payment_terms: str
) -> bool:
    """An invoice, when no invoice is filed or each is the bot's and reversed by its accepted credit note."""
    return (
        _open("invoice", facts, attempts)
        and is_cash(payment_terms)
        and all(doc.by_bot and doc.reversed for doc in filed if doc.kind == "invoice")
    )


def credit_note_offered(facts: Facts, attempts: tuple[Attempt, ...], filed: tuple[Filed, ...]) -> bool:
    """A credit note for the one invoice the bot issued here and nothing reversed, with no SOL note filed."""
    if not _open("credit_note", facts, attempts):
        return False
    if any(doc.kind == "credit_note" and not doc.by_bot for doc in filed):
        return False
    standing = [doc for doc in filed if doc.kind == "invoice" and not doc.reversed]
    return len(standing) == 1 and standing[0].by_bot and standing[0].environment == facts.environment
