"""The Google scopes the ERP adds to capture's (E-D049, R-6.5)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from integration.expenses_fakes import SETTINGS
from invoicebot import cli
from invoicebot.auth.providers import (
    DRIVE_FILE_SCOPE,
    DRIVE_SCOPE,
    EMAIL_SCOPE,
    GMAIL_COMPOSE_SCOPE,
    GMAIL_READ_SCOPE,
    OPENID_SCOPE,
    SHEETS_SCOPE,
    google_accounts,
    google_scopes_for,
)
from invoicebot.config.loader import load_config
from invoicebot.config.models import Config
from invoicebot.google_scopes import erp_google_scopes
from invoicebot.settings import Settings

_IDENTITY = [OPENID_SCOPE, EMAIL_SCOPE]
_EXAMPLE_CONFIG = Path(__file__).parents[2] / "config" / "example.yaml"


@pytest.fixture
def example_config() -> Config:
    return load_config(_EXAMPLE_CONFIG)


def _needs(
    tmp_path: Path, *, account: str, mailbox: str, enabled: bool = True, mail: str | None = None
) -> dict[str, list[str]]:
    """Return the CLI's ERP needs for an ``erp.yaml`` naming these accounts."""
    erp: dict[str, object] = {
        "enabled": ["expenses"] if enabled else [],
        "modules": {"expenses": {**SETTINGS, "account": account, "mailbox_account": mailbox}},
    }
    if mail is not None:
        erp["mail"] = {"account": mail}
    (tmp_path / "erp.yaml").write_text(json.dumps(erp), encoding="utf-8")  # JSON is YAML
    return erp_google_scopes(tmp_path)


@pytest.mark.parametrize("account", ["owner", "invoices_a"])
def test_without_expenses_the_scopes_are_capture_s(
    example_config: Config, tmp_path: Path, account: str
) -> None:
    """E-D049: a module that is not enabled asks for nothing."""
    needs = _needs(tmp_path, account="erp", mailbox="mail", enabled=False)

    assert needs == {}
    assert google_accounts(example_config, needs) == google_accounts(example_config)
    assert google_scopes_for(example_config, account, needs) == google_scopes_for(example_config, account)


def test_the_two_accounts_get_their_own_scopes(example_config: Config, tmp_path: Path) -> None:
    """E-D049: Drive and Sheets for one account, reading mail for the other."""
    needs = _needs(tmp_path, account="erp", mailbox="mail")

    assert {"erp", "mail"} <= google_accounts(example_config, needs)
    assert google_scopes_for(example_config, "erp", needs) == [*_IDENTITY, DRIVE_SCOPE, SHEETS_SCOPE]
    assert google_scopes_for(example_config, "mail", needs) == [*_IDENTITY, GMAIL_READ_SCOPE]


def test_one_account_doing_both_gets_all_three(example_config: Config, tmp_path: Path) -> None:
    """E-D049: the same account may hold the Drive and the mailbox."""
    needs = _needs(tmp_path, account="erp", mailbox="erp")

    assert google_scopes_for(example_config, "erp", needs) == [
        *_IDENTITY,
        DRIVE_SCOPE,
        SHEETS_SCOPE,
        GMAIL_READ_SCOPE,
    ]


def test_a_capture_account_keeps_its_scopes_once_each(example_config: Config, tmp_path: Path) -> None:
    """E-D049, R-6.5: what capture and the ERP both need is asked once."""
    needs = _needs(tmp_path, account="owner", mailbox="owner")

    scopes = google_scopes_for(example_config, "owner", needs)

    assert scopes[:3] == [*_IDENTITY, DRIVE_FILE_SCOPE]
    assert sorted(scopes[3:]) == sorted([DRIVE_SCOPE, SHEETS_SCOPE, GMAIL_READ_SCOPE])
    assert len(scopes) == len(set(scopes))


def test_an_erp_account_that_is_not_pinned_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """D138, E-D049: no sign-in for an account whose mailbox ``google.accounts`` does not pin."""
    config = tmp_path / "config.yaml"
    config.write_text(_EXAMPLE_CONFIG.read_text(encoding="utf-8"), encoding="utf-8")
    _needs(tmp_path, account="erp", mailbox="erp")

    with pytest.raises(SystemExit) as exit_info:
        cli.main(["auth-google", "--account", "erp"], settings=Settings(config_path=config))

    assert exit_info.value.code == 2
    assert "missing from google.accounts" in capsys.readouterr().err


def test_the_company_mailbox_asks_its_scopes_without_a_module(tmp_path: Path) -> None:
    """R-Q9, P4: ``mail`` alone asks to read and to draft and send."""
    needs = _needs(tmp_path, account="erp", mailbox="erp", enabled=False, mail="company")

    assert needs == {"company": [GMAIL_READ_SCOPE, GMAIL_COMPOSE_SCOPE]}


def test_without_mail_no_account_may_draft_or_send(tmp_path: Path) -> None:
    """R-Q9: the compose scope is asked only when ``mail`` is set."""
    needs = _needs(tmp_path, account="erp", mailbox="mail")

    assert all(GMAIL_COMPOSE_SCOPE not in scopes for scopes in needs.values())


def test_a_mail_account_shared_with_expenses_gets_both_sets_once(tmp_path: Path) -> None:
    """R-Q9, E-D049: one account for expenses and the company mailbox asks each scope once."""
    needs = _needs(tmp_path, account="erp", mailbox="erp", mail="erp")

    assert needs == {"erp": [DRIVE_SCOPE, SHEETS_SCOPE, GMAIL_READ_SCOPE, GMAIL_COMPOSE_SCOPE]}
