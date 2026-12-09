"""The fake issuer behind the Issuer port (R-E43 to R-E45, R-E48)."""

from __future__ import annotations

from dataclasses import replace
from datetime import date
from decimal import Decimal

import pytest

from invoicebot.sunat.fake_issuer import FakeIssuer, Scripted
from invoicebot.sunat.issue_port import (
    Invoice,
    InvoiceLine,
    IssueNotSent,
    IssueUnclear,
    Prepared,
)


def _invoice(number: int = 12) -> Invoice:
    return Invoice(
        series="F001",
        number=number,
        issued_on=date(2026, 12, 9),
        customer_name="Cliente Demo SA",
        customer_tax_id="00000000",
        customer_address="Calle Falsa 123",
        customer_country="NL",
        currency="USD",
        lines=(InvoiceLine(Decimal(10), "CS", "Mango", Decimal(5), Decimal(50)),),
        total=Decimal(50),
        observation="",
    )


def test_same_prepared_sent_twice_registers_one_document() -> None:
    """R-E43: sending the same Prepared twice never registers two documents."""
    issuer = FakeIssuer()
    prepared = issuer.prepare(_invoice())
    first = issuer.send(prepared)
    second = issuer.send(prepared)
    assert first.state == second.state == "accepted"
    assert list(issuer.registered) == ["F001-12"]
    assert len(issuer.sent) == 2


def test_status_of_never_sent_document_is_absent() -> None:
    """R-E45: SUNAT answers that it has no such document."""
    issuer = FakeIssuer()
    assert issuer.status(issuer.prepare(_invoice()), "").state == "absent"


def test_unclear_send_that_registered_is_accepted_by_status() -> None:
    """R-E45: an unclear send that did register is accepted when asked about."""
    issuer = FakeIssuer(send_script=[Scripted(IssueUnclear("T1"), registers=True)])
    prepared = issuer.prepare(_invoice())
    with pytest.raises(IssueUnclear) as unclear:
        issuer.send(prepared)
    assert unclear.value.ticket == "T1"
    answer = issuer.status(prepared, "T1")
    assert answer.state == "accepted"
    assert answer.matches is True


def test_status_flags_a_registered_document_with_different_xml() -> None:
    """R-E44: SUNAT's record that differs from the stored XML does not match."""
    issuer = FakeIssuer()
    issuer.send(issuer.prepare(_invoice()))
    other = issuer.prepare(replace(_invoice(), total=Decimal(51)))
    assert issuer.status(other, "").matches is False


def test_repr_of_prepared_holds_no_xml() -> None:
    """R-E48: a document's XML appears in no log or error."""
    prepared = FakeIssuer().prepare(_invoice())
    assert prepared.xml
    assert "<fake" not in repr(prepared)
    assert "Mango" not in repr(prepared)


def test_other_environment_is_refused() -> None:
    """R-E45: send and status refuse a Prepared of another environment."""
    issuer = FakeIssuer("test")
    foreign: Prepared = FakeIssuer("production").prepare(_invoice())
    with pytest.raises(IssueNotSent) as sent:
        issuer.send(foreign)
    assert sent.value.reason == "data"
    with pytest.raises(IssueNotSent):
        issuer.status(foreign, "")
    assert issuer.registered == {}


def test_scripted_not_sent_registers_nothing() -> None:
    """R-E44: nothing left the bot, so nothing is registered."""
    issuer = FakeIssuer(send_script=[Scripted(IssueNotSent("unavailable"))])
    with pytest.raises(IssueNotSent) as err:
        issuer.send(issuer.prepare(_invoice()))
    assert err.value.reason == "unavailable"
    assert issuer.registered == {}


def test_status_unavailable_is_scripted() -> None:
    """R-E45: status raises unavailable when SUNAT cannot be asked."""
    issuer = FakeIssuer(status_script=[IssueNotSent("unavailable")])
    with pytest.raises(IssueNotSent):
        issuer.status(issuer.prepare(_invoice()), "")
