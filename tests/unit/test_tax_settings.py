"""R-TX13, R-TX16, R-TX19: the tax mail settings, their defaults and their checks."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from invoicebot.modules.tax.settings import TaxSettings

_FOLDER = "example-folder-id"


def _settings(**values: str) -> TaxSettings:
    return TaxSettings.model_validate({"folder_id": _FOLDER, **values})


def test_defaults_find_no_mail() -> None:
    """R-TX19: with no sender set nothing matches; the words and the payment name have their defaults."""
    settings = _settings()
    assert settings.senders == ()
    assert not settings.sender_ok("accountant@example.com")
    assert settings.subject_words == ("impuesto",)
    assert settings.payment_name == "Pago impuestos SUNAT"


def test_addresses_and_domains_match() -> None:
    """R-TX13: a sender is an address or an @domain, compared in lower case."""
    settings = _settings(mail_senders="Accountant@Example.com, @firm.example.org")
    assert settings.senders == ("accountant@example.com", "@firm.example.org")
    assert settings.sender_ok("ACCOUNTANT@example.com")
    assert settings.sender_ok("someone@firm.example.org")
    assert not settings.sender_ok("someone@other.example.org")
    assert not settings.sender_ok("xaccountant@example.com")


def test_blanks_are_dropped() -> None:
    """R-TX19: empty items between commas are ignored."""
    assert _settings(mail_senders=" a@example.com ,, ").senders == ("a@example.com",)
    assert _settings(mail_subject_words="Impuesto, , Renta").subject_words == ("impuesto", "renta")


@pytest.mark.parametrize("bad", ["not an address", "@nodot", "a@example.com b@example.com", "@"])
def test_a_bad_sender_is_refused(bad: str) -> None:
    """R-TX19: a value that is neither a bare address nor an @domain is refused."""
    with pytest.raises(ValidationError):
        _settings(mail_senders=bad)


def test_the_payment_name_cannot_be_empty() -> None:
    """R-TX16: the book name of the payment has at least one character."""
    with pytest.raises(ValidationError):
        _settings(payment_name="")
