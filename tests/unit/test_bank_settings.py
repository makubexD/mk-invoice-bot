"""R-G30: the ``modules.bank`` section of ``erp.yaml`` is validated at the boundary."""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import ValidationError

from invoicebot import secrets
from invoicebot.kernel.config import ErpConfig
from invoicebot.modules.bank.settings import BankSettings

BA: dict[str, Any] = {
    "code": "BA-PEN",
    "name": "Banco A",
    "currency": "PEN",
    "last4": "1234",
    "bank_folder": "Banco A",
    "currency_folder": "Soles",
    "format": "range",
    "first_month": "2026-01",
    "legacy_pattern": r"(?P<year>\d{4})-(?P<month>\d{2})",
    "sheet_code": "BA",
    "password_secret": "bank_ba_pen",
}
BB: dict[str, Any] = {
    "code": "BB-USD",
    "name": "Banco B",
    "currency": "USD",
    "last4": "5678",
    "bank_folder": "Banco B",
    "currency_folder": "Dolares",
    "format": "month",
    "first_month": "2026-03",
    "sheet_code": "BB",
}


def _erp(*accounts: dict[str, Any], **extra: Any) -> ErpConfig:
    section = {"statements_folder_id": "statements-folder-1", "accounts": list(accounts), **extra}
    return ErpConfig(modules={"bank": section})


def test_from_erp_two_accounts_are_read() -> None:
    """R-G30: two accounts load; ``first`` is the parsed first month."""
    settings = BankSettings.from_erp(_erp(BA, BB))
    assert [a.code for a in settings.accounts] == ["BA-PEN", "BB-USD"]
    account = settings.account("BA-PEN")
    assert account is not None
    assert account.first == (2026, 1)
    assert settings.account("nope") is None
    assert settings.reminder_day == 1


def test_from_erp_missing_section_raises_value_error() -> None:
    """R-G30: no ``modules.bank`` section is a ValueError."""
    with pytest.raises(ValueError, match=r"modules\.bank is missing"):
        BankSettings.from_erp(ErpConfig())


def test_unknown_key_is_rejected() -> None:
    """R-G30: an unknown key is a ValidationError."""
    with pytest.raises(ValidationError):
        BankSettings.from_erp(_erp(BA, extra_key=1))


@pytest.mark.parametrize(
    "change",
    [
        {"last4": "12a4"},
        {"currency": "EUR"},
        {"format": "week"},
        {"first_month": "2026-13"},
        {"first_month": "0206-01"},
        {"first_month": "2206-01"},
        {"bank_folder": "A/B"},
        {"currency_folder": ""},
        {"password_secret": "sol_clave"},
        {"password_secret": "telegram_token"},
        {"password_secret": "bank_"},
        {"legacy_pattern": "("},
        {"legacy_pattern": r"(?P<year>\d{4})"},
        {"name": ""},
        {"code": "ba pen"},
    ],
)
def test_bad_account_value_is_rejected(change: dict[str, Any]) -> None:
    """R-G30: each bad account field is a ValidationError."""
    with pytest.raises(ValidationError):
        BankSettings.from_erp(_erp({**BA, **change}))


def test_reminder_day_above_28_is_rejected() -> None:
    """R-G30: a reminder day past 28 is a ValidationError."""
    with pytest.raises(ValidationError):
        BankSettings.from_erp(_erp(BA, reminder_day=29))


def test_no_accounts_is_rejected() -> None:
    """R-G30: the section needs at least one account."""
    with pytest.raises(ValidationError):
        BankSettings.from_erp(_erp())


def test_repeated_code_is_rejected_by_name() -> None:
    """R-G30: two accounts with the same code give an error naming it."""
    with pytest.raises(ValidationError, match="BA-PEN"):
        BankSettings.from_erp(_erp(BA, {**BA, "last4": "9999"}))


def test_two_active_accounts_with_same_last4_and_currency_are_rejected() -> None:
    """R-G30: two active accounts never share ``(last4, currency)``."""
    with pytest.raises(ValidationError, match="1234 PEN"):
        BankSettings.from_erp(_erp(BA, {**BA, "code": "BA-2"}))


def test_same_pair_with_one_inactive_is_valid() -> None:
    """R-G30: an inactive account may share the pair."""
    settings = BankSettings.from_erp(_erp(BA, {**BA, "code": "BA-2", "active": False}))
    assert [a.code for a in settings.active_accounts] == ["BA-PEN"]


def test_a_sol_secret_name_is_rejected() -> None:
    """R-G30, E-D125: no SOL secret, as the secrets module names them, can be a statement password."""
    with pytest.raises(ValidationError):
        BankSettings.from_erp(_erp({**BA, "password_secret": f"{secrets.SOL_KEY_PREFIX}clave"}))


def test_two_active_accounts_with_same_sheet_code_and_currency_are_rejected() -> None:
    """R-G34: the book is looked up by sheet code and currency, so two active accounts cannot share them."""
    twin = {**BA, "code": "BA-2", "last4": "9999"}
    with pytest.raises(ValueError, match="share sheet code BA PEN"):
        BankSettings.from_erp(_erp(BA, twin))


def test_sheet_codes_that_differ_only_in_case_are_the_same_code() -> None:
    """R-G34, R-A27: "ba" and "BA" would split one book line in two."""
    twin = {**BA, "code": "BA-2", "last4": "9999", "sheet_code": "ba"}
    with pytest.raises(ValueError, match="share sheet code BA PEN"):
        BankSettings.from_erp(_erp(BA, twin))


@pytest.mark.parametrize(
    "folder_id", ["", "short", "https://drive.google.com/drive/folders/abc", "<id>", "a b c d e f g h i j"]
)
def test_a_malformed_statements_folder_is_refused_at_load(folder_id: str) -> None:
    """R-G30: the Drive folder id must look like one, so a pasted link or placeholder fails at load."""
    erp = ErpConfig(modules={"bank": {"statements_folder_id": folder_id, "accounts": [BA]}})

    with pytest.raises(ValueError, match="statements_folder_id"):
        BankSettings.from_erp(erp)


@pytest.mark.parametrize("folder_id", ["root", "1AbC_dEf-GhIjKlMnOp"])
def test_a_valid_statements_folder_loads(folder_id: str) -> None:
    """R-G30: "root" and a Drive-shaped id are accepted."""
    erp = ErpConfig(modules={"bank": {"statements_folder_id": folder_id, "accounts": [BA]}})

    assert BankSettings.from_erp(erp).statements_folder_id == folder_id


def test_mail_sender_empty_is_off() -> None:
    """R-G49: an absent or empty sender leaves mail off."""
    assert BankSettings.from_erp(_erp(BA)).mail_sender == ""
    assert BankSettings.from_erp(_erp(BA, mail_sender="  ")).mail_sender == ""


def test_mail_sender_is_stored_lower_cased() -> None:
    """R-G49: the sender is stored trimmed and lower-cased."""
    assert BankSettings.from_erp(_erp(BA, mail_sender=" A@B.PE ")).mail_sender == "a@b.pe"


@pytest.mark.parametrize("sender", ["Name <a@b.pe>", "a b", "a@"])
def test_a_malformed_mail_sender_is_refused(sender: str) -> None:
    """R-G49: only a bare mail address is accepted as the sender."""
    with pytest.raises(ValidationError, match="mail_sender"):
        BankSettings.from_erp(_erp(BA, mail_sender=sender))


def test_by_mail_defaults_false() -> None:
    """R-G49: an account without ``by_mail`` reads as off."""
    settings = BankSettings.from_erp(_erp(BA))

    assert settings.account("BA-PEN") is not None
    assert settings.account("BA-PEN").by_mail is False
