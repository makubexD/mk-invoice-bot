"""R-G53: the reminder says per account what to do while the mail is on."""

from __future__ import annotations

import pytest

from invoicebot.modules.bank.reminder import status_message
from invoicebot.modules.bank.settings import BankAccount, BankSettings
from invoicebot.modules.bank.texts_es import BANK

TEXTS = BANK.entries
_MAIL = "statements@example.pe"
_BASE = {
    "name": "Banco A",
    "currency": "PEN",
    "bank_folder": "Banco A",
    "currency_folder": "Soles",
    "format": "range",
    "first_month": "2026-01",
    "sheet_code": "BA",
}
MAIL = BankAccount.model_validate({**_BASE, "code": "BA-PEN", "last4": "1234", "by_mail": True})
HAND = BankAccount.model_validate(
    {**_BASE, "code": "BB-PEN", "name": "Banco B", "last4": "5678", "sheet_code": "BB"}
)
LAST = (2026, 11)
LABEL_MAIL = f"{MAIL.name} · {TEXTS['BA-510']}"
LABEL_HAND = f"{HAND.name} · {TEXTS['BA-510']}"


def _settings(*accounts: BankAccount, mail_sender: str = "") -> BankSettings:
    return BankSettings(statements_folder_id="statements-folder", accounts=accounts, mail_sender=mail_sender)


def test_reminder_with_mail_off_is_unchanged_for_last_month() -> None:
    """R-G53: with no mail sender the last-month list is only the account labels."""
    status = status_message(TEXTS, {"BA-PEN": [LAST]}, LAST, _settings(MAIL), mail_wired=True)
    assert status.text_id == "BA-001"
    assert status.values["lines"] == LABEL_MAIL


def test_reminder_with_mail_off_is_unchanged_for_older_months() -> None:
    """R-G53: with no mail sender an older-months line has no action appended."""
    status = status_message(
        TEXTS, {"BA-PEN": [(2026, 9)]}, LAST, _settings(MAIL, mail_sender=""), mail_wired=True
    )
    assert status.values["lines"] == f"{LABEL_MAIL}: set"


def test_reminder_with_sender_set_but_mail_not_wired_is_unchanged() -> None:
    """R-G53: with the sender set but no mailbox wired, the lines stay old and there is no BA-519."""
    status = status_message(
        TEXTS, {"BA-PEN": [LAST]}, LAST, _settings(MAIL, mail_sender=_MAIL), mail_wired=False
    )
    assert status.text_id == "BA-001"
    assert status.values["lines"] == LABEL_MAIL


def test_reminder_mail_on_only_mail_accounts_ask_in_the_app_and_add_ba_519() -> None:
    """R-G53: a by_mail gap asks in the app and the note BA-519 follows the list."""
    status = status_message(
        TEXTS, {"BA-PEN": [LAST]}, LAST, _settings(MAIL, mail_sender=_MAIL), mail_wired=True
    )
    assert status.text_id == "BA-043"
    assert status.values["lines"] == f"{LABEL_MAIL}: {TEXTS['BA-517']}\n{TEXTS['BA-519']}"


def test_reminder_mail_on_with_a_mix_of_accounts() -> None:
    """R-G53: each missing account gets its own action, mail in the app and hand download."""
    gaps = {"BA-PEN": [LAST], "BB-PEN": [LAST]}
    status = status_message(TEXTS, gaps, LAST, _settings(MAIL, HAND, mail_sender=_MAIL), mail_wired=True)
    assert status.values["lines"] == (
        f"{LABEL_MAIL}: {TEXTS['BA-517']}\n{LABEL_HAND}: {TEXTS['BA-518']}\n{TEXTS['BA-519']}"
    )


def test_reminder_mail_on_only_hand_accounts_have_no_ba_519() -> None:
    """R-G53: hand-only gaps get BA-518 on each line and no mail note."""
    status = status_message(
        TEXTS, {"BB-PEN": [LAST]}, LAST, _settings(HAND, mail_sender=_MAIL), mail_wired=True
    )
    assert status.values["lines"] == f"{LABEL_HAND}: {TEXTS['BA-518']}"


def test_reminder_mail_on_older_months_appends_the_action_per_line() -> None:
    """R-G53: older-months lines end with the account's action and BA-519 follows when one is by_mail."""
    gaps = {"BA-PEN": [(2026, 9)], "BB-PEN": [(2026, 10), LAST]}
    status = status_message(TEXTS, gaps, LAST, _settings(MAIL, HAND, mail_sender=_MAIL), mail_wired=True)
    assert status.text_id == "BA-003"
    assert status.values["lines"] == (
        f"{LABEL_MAIL}: set · {TEXTS['BA-517']}\n{LABEL_HAND}: oct · {TEXTS['BA-518']}\n{TEXTS['BA-519']}"
    )


def test_reminder_mail_on_older_months_with_only_hand_accounts_have_no_ba_519() -> None:
    """R-G53: older hand-only gaps get BA-518 per line and no BA-519 note."""
    status = status_message(
        TEXTS, {"BB-PEN": [(2026, 9)]}, LAST, _settings(HAND, mail_sender=_MAIL), mail_wired=True
    )
    assert status.values["lines"] == f"{LABEL_HAND}: set · {TEXTS['BA-518']}"


@pytest.mark.parametrize("by_mail", [True, False])
def test_reminder_ba_018_no_totals_branch_is_unchanged(by_mail: bool) -> None:
    """R-G53: the no-totals BA-018 branch keeps its plain label list even with mail on."""
    account = BankAccount.model_validate({**MAIL.model_dump(), "by_mail": by_mail})
    status = status_message(
        TEXTS, {}, LAST, _settings(account, mail_sender=_MAIL), {"BA-PEN": [LAST]}, mail_wired=True
    )
    assert status.text_id == "BA-018"
    assert status.values["lines"] == LABEL_MAIL


def test_reminder_ba_519_survives_the_line_cap() -> None:
    """R-G53: BA-519 is a last line after capped(), so a cut list still ends with it."""
    accounts = [
        BankAccount.model_validate(
            {**_BASE, "code": f"A{n}", "last4": f"{n:04d}", "sheet_code": f"S{n}", "by_mail": n == 0}
        )
        for n in range(12)
    ]
    gaps = {a.code: [(2026, 5)] for a in accounts}
    status = status_message(TEXTS, gaps, LAST, _settings(*accounts, mail_sender=_MAIL), mail_wired=True)
    lines = str(status.values["lines"]).split("\n")
    assert len(lines) == 11
    assert lines[-1] == TEXTS["BA-519"]
