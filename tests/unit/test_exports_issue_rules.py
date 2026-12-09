"""R-E40, R-E41, E-D607, E-D609, E-D610: when "Emitir" is offered, per kind, from plain facts."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from invoicebot.modules.exports.issue_rules import (
    Attempt,
    Facts,
    Filed,
    credit_note_offered,
    guide_offered,
    invoice_offered,
)

NOW = datetime(2026, 12, 9, 12, 0, tzinfo=UTC)
ALL = frozenset({"guide", "invoice", "credit_note"})
FACTS = Facts(
    is_admin=True,
    closed=False,
    cancelled=False,
    sale_cancelled=False,
    kinds=ALL,
    environment="test",
    issuer_kinds=ALL,
    series="F001",
    now=NOW,
)
BOT_INVOICE = Filed("invoice", by_bot=True, environment="test", reversed=False)
SOL_INVOICE = Filed("invoice", by_bot=False, environment=None, reversed=False)
SOL_NOTE = Filed("credit_note", by_bot=False, environment=None, reversed=False)


def _guide(facts: Facts = FACTS, attempts=(), filed=(), done=False, port=False) -> bool:
    return guide_offered(facts, attempts, filed, guide_done=done, to_port=port)


def _invoice(facts: Facts = FACTS, attempts=(), filed=(), terms="Contado") -> bool:
    return invoice_offered(facts, attempts, filed, payment_terms=terms)


def _note(facts: Facts = FACTS, attempts=(), filed=(BOT_INVOICE,)) -> bool:
    return credit_note_offered(facts, attempts, filed)


def _given_up(hours: int, duplicate: bool = False) -> Attempt:
    return Attempt("abandoned", duplicate, NOW - timedelta(hours=hours))


@pytest.mark.parametrize("offer", [_guide, _invoice, _note])
@pytest.mark.parametrize(
    "change",
    [
        {"is_admin": False},
        {"kinds": frozenset()},
        {"issuer_kinds": frozenset()},
        {"closed": True},
        {"cancelled": True},
        {"sale_cancelled": True},
        {"series": ""},
    ],
)
def test_common_not_offered(offer, change) -> None:
    """R-E40, R-E41, E-D610: admin only, kind listed, issuer able, a series, an open live sale."""
    assert offer(replace(FACTS, **change)) is False


def test_kind_not_listed_is_per_kind() -> None:
    """R-E40: listing one kind does not offer another."""
    assert _invoice(replace(FACTS, kinds=frozenset({"guide"}))) is False
    assert _invoice(replace(FACTS, issuer_kinds=frozenset({"guide"}))) is False


@pytest.mark.parametrize("offer", [_guide, _invoice, _note])
def test_offered_by_default(offer) -> None:
    """R-E41: the plain case is offered."""
    assert offer() is True


@pytest.mark.parametrize("offer", [_guide, _invoice, _note])
@pytest.mark.parametrize("state", ["waiting", "sent", "ticketed", "unclear", "absent", "giving_up"])
def test_unresolved_attempt_not_offered(offer, state) -> None:
    """R-E41: an unresolved attempt of the kind blocks it."""
    assert offer(attempts=(Attempt(state, False, None),)) is False


@pytest.mark.parametrize("offer", [_guide, _invoice, _note])
def test_given_up_window(offer) -> None:
    """R-E41, R-E45: given up 23 hours ago blocks; 25 hours ago does not."""
    assert offer(attempts=(_given_up(23),)) is False
    assert offer(attempts=(_given_up(25),)) is True


@pytest.mark.parametrize("offer", [_guide, _invoice, _note])
def test_em555_blocks_at_any_age(offer) -> None:
    """R-E41, R-E44: an attempt ended with EM-555 ends "Emitir" for the kind, however old."""
    assert offer(attempts=(_given_up(24 * 90, duplicate=True),)) is False


@pytest.mark.parametrize("offer", [_guide, _invoice, _note])
def test_settled_attempts_do_not_block(offer) -> None:
    """R-E41: a rejected or not-sent attempt leaves the kind offered."""
    attempts = (Attempt("rejected", False, None), Attempt("not_sent", False, None))
    assert offer(attempts=attempts) is True


@pytest.mark.parametrize(
    "kwargs",
    [
        {"done": True},
        {"port": True},
        {"filed": (Filed("guide", by_bot=False, environment=None, reversed=False),)},
        {"filed": (Filed("guide", by_bot=True, environment="test", reversed=False),)},
    ],
)
def test_guide_not_offered(kwargs) -> None:
    """R-E41: guide step done, "Va al puerto" or a guide file filed."""
    assert _guide(**kwargs) is False


def test_guide_ignores_other_filed_kinds() -> None:
    """R-E41: an invoice on file does not stop the guide."""
    assert _guide(filed=(BOT_INVOICE,)) is True


@pytest.mark.parametrize(
    "filed",
    [
        (SOL_INVOICE,),
        (SOL_INVOICE, SOL_NOTE),
        (replace(SOL_INVOICE, reversed=True),),
        (BOT_INVOICE,),
        (Filed("invoice", by_bot=True, environment="test", reversed=True), SOL_INVOICE),
    ],
)
def test_invoice_not_offered(filed) -> None:
    """R-E41, E-D609: a SOL invoice (even with a SOL note) or a bot invoice not reversed ends it."""
    assert _invoice(filed=filed) is False


def test_invoice_terms_not_offered() -> None:
    """R-E41, E-D607: only "Contado"."""
    assert _invoice(terms="Crédito 30 días") is False


def test_invoice_offered_again_after_reversal() -> None:
    """R-E41: the bot's accepted credit note reversed the first invoice."""
    reversed_invoice = Filed("invoice", by_bot=True, environment="test", reversed=True)
    note = Filed("credit_note", by_bot=True, environment="test", reversed=False)
    assert _invoice(filed=(reversed_invoice, note)) is True


@pytest.mark.parametrize(
    "filed",
    [
        (),
        (SOL_INVOICE,),
        (BOT_INVOICE, SOL_NOTE),
        (SOL_INVOICE, SOL_NOTE),
        (Filed("invoice", by_bot=True, environment="production", reversed=False),),
        (Filed("invoice", by_bot=True, environment="test", reversed=True),),
        (BOT_INVOICE, SOL_INVOICE),
        (BOT_INVOICE, BOT_INVOICE),
    ],
)
def test_credit_note_not_offered(filed) -> None:
    """R-E41, E-D607, E-D609: no invoice, a SOL invoice or note, other environment, reversed, ambiguous."""
    assert _note(filed=filed) is False


def test_credit_note_follows_the_switch_environment() -> None:
    """R-E41: a production invoice allows a note when the switch is on production."""
    invoice = Filed("invoice", by_bot=True, environment="production", reversed=False)
    assert _note(replace(FACTS, environment="production"), filed=(invoice,)) is True
    assert _note(filed=(invoice,)) is False
