"""A ``google_drive`` sink on the ERP's account needs no new sign-in (D265, brief 1229-1341)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from invoicebot.auth.providers import (
    DRIVE_FILE_SCOPE,
    DRIVE_SCOPE,
    GMAIL_READ_SCOPE,
    SHEETS_SCOPE,
    google_accounts,
    google_scopes_for,
)
from invoicebot.config.loader import load_config
from invoicebot.config.models import Config, GoogleDriveSink
from invoicebot.kernel.google_state import GoogleState, account_state

EXAMPLE = Path(__file__).resolve().parents[2] / "config" / "example.yaml"
ERP_NEEDS = {"invoices_a": [DRIVE_SCOPE, SHEETS_SCOPE]}  # what ``erp_google_scopes`` gives the Gastos account


@pytest.fixture(scope="module")
def example_config() -> Config:
    return load_config(EXAMPLE)


def _drive_sink(cfg: Config) -> GoogleDriveSink:
    return next(
        sink for flow in cfg.flows.values() for sink in flow.sinks if isinstance(sink, GoogleDriveSink)
    )


def test_example_sink_files_under_facturas_with_the_gastos_account(example_config: Config) -> None:
    """D265: the shipped example: the sink works in the owner's company tree, as the account that sees it."""
    sink = _drive_sink(example_config)

    assert sink.account == "invoices_a"
    assert sink.path == "{fecha:%Y}/{fecha:%m}/Compras - Pagos/00_Por registrar"


def test_the_sink_account_asks_for_both_drive_scopes(example_config: Config) -> None:
    """D265: the account holds the whole Drive from the ERP; the sink adds ``drive.file`` to the request."""
    scopes = google_scopes_for(example_config, "invoices_a", ERP_NEEDS)

    assert {DRIVE_FILE_SCOPE, DRIVE_SCOPE, SHEETS_SCOPE, GMAIL_READ_SCOPE} <= set(scopes)


class _Tokens:
    """An account already signed in with the ERP's scopes only."""

    def __init__(self, granted: frozenset[str]) -> None:
        self.granted_scopes = granted

    def is_signed_in(self) -> bool:
        return True

    async def check(self) -> None:
        return None


async def test_a_grant_of_the_whole_drive_covers_the_sink_without_a_new_sign_in(
    example_config: Config,
) -> None:
    """D265: the scope check counts ``drive`` as ``drive.file``: the existing grant needs nothing more."""
    needed = google_scopes_for(example_config, "invoices_a", ERP_NEEDS)
    tokens: Any = _Tokens(frozenset({DRIVE_SCOPE, SHEETS_SCOPE, GMAIL_READ_SCOPE}))

    state, missing = await account_state(tokens, needed)

    assert (state, missing) == (GoogleState.OK, ())


async def test_a_grant_without_the_whole_drive_is_still_missing_drive_file(example_config: Config) -> None:
    """D265: the cover is only the whole Drive's: a ``drive.file`` grant alone misses what the ERP needs."""
    needed = google_scopes_for(example_config, "invoices_a", ERP_NEEDS)
    tokens: Any = _Tokens(frozenset({DRIVE_FILE_SCOPE, GMAIL_READ_SCOPE}))

    state, missing = await account_state(tokens, needed)

    assert state is GoogleState.MISSING
    assert missing == (DRIVE_SCOPE, SHEETS_SCOPE)


def test_the_drives_are_built_for_every_account_that_has_tokens(example_config: Config) -> None:
    """D265: ``app.py`` builds one ``GoogleDrive`` per token account; ``invoices_a`` has a token."""
    assert "invoices_a" in google_accounts(example_config, ERP_NEEDS)
    assert "invoices_a" in google_accounts(example_config)  # its gmail inbox names it even without the ERP


def test_a_sink_on_an_unknown_account_is_refused(tmp_path: Path) -> None:
    """R-6.5: an account no ``google.accounts`` names fails config validation as before."""
    text = EXAMPLE.read_text(encoding="utf-8").replace(
        "account: invoices_a              #", "account: nobody                  #", 1
    )
    assert "account: nobody" in text
    path = tmp_path / "config.yaml"
    path.write_text(text, encoding="utf-8")

    with pytest.raises(ValueError, match="nobody"):
        load_config(path)
