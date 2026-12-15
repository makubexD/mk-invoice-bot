"""R-E41, R-E47: a credit note reverses an invoice of its own environment only."""

from __future__ import annotations

from datetime import UTC, datetime

from invoicebot.modules.exports import issues
from invoicebot.modules.exports.screens_issue import _reversing, _standing_invoice

_NOW = datetime(2026, 12, 15, tzinfo=UTC)


def _issue(id_: int, kind: str, environment: str, data: dict[str, object] | None = None) -> issues.Issue:
    """An accepted attempt numbered F001-1, as both environments number from 1."""
    return issues.Issue(
        id=id_, operation_id=1, kind=kind, environment=environment, series="F001", number=1,
        state="accepted", data=data or {}, signed_xml=None, ticket=None, duplicate=False, cdr=None,
        pdf=None, sunat_code=None, sunat_text=None, sunat_notes=None, approved_by="a",
        approved_at=_NOW, sent_at=None, asked_at=None, unclear_at=None, unanswered_since=None,
        given_up_at=None, warned_at=None, answered_at=None, filed_at=None,
    )  # fmt: skip


def _history() -> list[issues.Issue]:
    """A test invoice reversed by a test credit note, then the real invoice with the same number."""
    return [
        _issue(1, "invoice", "test"),
        _issue(2, "credit_note", "test", {"invoice_doc": "F001-1"}),
        _issue(3, "invoice", "production"),
    ]


def test_a_test_credit_note_does_not_reverse_the_production_invoice() -> None:
    """R-E47: the production F001-1 still stands after the test F001-1 was reversed."""
    standing = _standing_invoice(_history(), "production")

    assert standing is not None
    assert standing.id == 3


def test_reversing_names_the_environment_of_each_reversed_invoice() -> None:
    """R-E47: the reversed set holds environment and document, not the bare number."""
    assert _reversing(_history()) == {("test", "F001-1")}
