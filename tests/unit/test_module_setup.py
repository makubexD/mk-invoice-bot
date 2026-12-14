"""The ERP config in use: ``erp.yaml`` with the admin's module choices on top (E-D520)."""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast

import pytest
from fastapi import FastAPI

from invoicebot import app as app_module
from invoicebot.auth.providers import DRIVE_SCOPE, SHEETS_SCOPE
from invoicebot.config.loader import load_config
from invoicebot.erp_seams import LateSeams
from invoicebot.google_scopes import erp_google_scopes
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.live_settings import LiveSettings
from invoicebot.kernel.module_control import SunatFacts
from invoicebot.kernel.module_setup import apply, effective_erp_config, sunat_lookups
from invoicebot.kernel.registry import ModuleProblem
from invoicebot.kernel.setting_store import StoredSetting
from invoicebot.modules import AVAILABLE
from invoicebot.settings import Settings

_EXAMPLE_CONFIG = Path(__file__).parents[2] / "config" / "example.yaml"
_START = datetime(2026, 12, 8, tzinfo=UTC)


def _rows(*pairs: tuple[str, Any]) -> list[StoredSetting]:
    return [
        StoredSetting(key, value, "owner", _START + timedelta(seconds=number))
        for number, (key, value) in enumerate(pairs)
    ]


def test_without_a_choice_the_file_is_in_use() -> None:
    """E-D520: other stored settings change nothing here."""
    erp = ErpConfig(enabled=("admin",))
    assert apply(erp, _rows(("bank.reminder_day", 3))) is erp


def test_a_switch_turns_a_module_on_or_off() -> None:
    """E-D520: ``switch/<module>`` wins over ``enabled`` of the file."""
    erp = ErpConfig(enabled=("admin", "bank"))
    rows = _rows(("switch/bank", False), ("switch/sales", True), ("switch/admin", True))
    assert apply(erp, rows).enabled == ("admin", "sales")


def test_a_setup_value_replaces_the_same_key_of_the_file() -> None:
    """E-D520: the other keys of the section stay."""
    erp = ErpConfig(modules={"expenses": {"account": "owner", "mailbox_account": "box"}})
    rows = _rows(("setup/modules.expenses.account", "other"), ("setup/modules.receipts.account", "box"))
    assert apply(erp, rows).modules == {
        "expenses": {"account": "other", "mailbox_account": "box"},
        "receipts": {"account": "box"},
    }


def test_a_setup_value_makes_the_section_it_needs() -> None:
    """E-D520: a section the file does not have."""
    effective = apply(ErpConfig(), _rows(("setup/mail.account", "box")))
    assert effective.mail is not None
    assert effective.mail.account == "box"


def test_a_refused_value_is_left_out_and_named(caplog: pytest.LogCaptureFixture) -> None:
    """R-K17: a bad stored value never stops the ERP, and the log has no value."""
    rows = _rows(("setup/operations_folder_id", "not a folder!"), ("setup/mail.account", "box"))
    with caplog.at_level(logging.WARNING):
        effective = apply(ErpConfig(), rows)
    assert effective.operations_folder_id is None
    assert effective.mail is not None
    assert "setup/operations_folder_id" in caplog.text
    assert "not a folder!" not in caplog.text


def test_a_value_over_a_scalar_of_the_file_makes_a_section() -> None:
    """R-K17: a path through a key the file wrote as text does not fail."""
    erp = ErpConfig(modules={"expenses": {"sheet": "text"}})
    effective = apply(erp, _rows(("setup/modules.expenses.sheet.tab", "Gastos")))
    assert effective.modules["expenses"]["sheet"] == {"tab": "Gastos"}


def test_a_chosen_value_answers_a_key_the_file_got_wrong(tmp_path: Path) -> None:
    """R-K17: a left-out key stays named until a choice replaces it."""
    (tmp_path / "erp.yaml").write_text(
        "mail: {poll_minutes: 0}\noperations_folder_id: 'bad id!'\n", encoding="utf-8"
    )
    effective = effective_erp_config(tmp_path, _rows(("setup/mail.account", "box")))
    assert effective.rejected == ("operations_folder_id",)


def test_choices_are_not_reported_as_unused_settings() -> None:
    """E-D520: Ajustes knows these rows are read elsewhere."""
    rows = _rows(("switch/bank", True), ("setup/mail.account", "box"), ("gone.key", 1))
    assert LiveSettings(()).load(rows) == ["gone.key"]


def _control(config_dir: Path) -> app_module._AppModuleControl:
    settings = Settings(config_path=config_dir / "config.yaml", data_dir=config_dir)
    return app_module._AppModuleControl(
        FastAPI(),
        load_config(_EXAMPLE_CONFIG),
        settings,
        cast(Any, object()),
        cast(Any, object()),
        cast(Any, object()),
        (),
        SunatFacts(real=False, paid=False, starts=True, low_credits=20),
        LateSeams(),
        None,
    )


@pytest.mark.parametrize("section", ["{}", "{nonsense: 1}", "text"], ids=["empty", "broken", "not-a-map"])
@pytest.mark.parametrize("module", sorted(set(AVAILABLE) - {"admin"}))
def test_a_switched_on_module_never_stops_the_others(tmp_path: Path, module: str, section: str) -> None:
    """R-A32, R-K17: whatever its section holds, the module starts or says why, and admin stays."""
    (tmp_path / "erp.yaml").write_text(
        f"enabled: [admin]\nmodules: {{{module}: {section}}}\n", encoding="utf-8"
    )
    rows = _rows((f"switch/{module}", True))

    off = _control(tmp_path).would_be_off(rows)

    assert "admin" not in off
    assert set(off) <= {module}


def test_receipts_runs_on_top_of_expenses_and_says_when_it_cannot(tmp_path: Path) -> None:
    """R-U2, R-A32: the check behind "Encender" and "Apagar" builds receipts as startup does."""
    sheet = "{spreadsheet_id: aaaaaaaaaaaaaaaaaaaa, tab: R}"
    (tmp_path / "erp.yaml").write_text(
        "enabled: [admin, expenses, receipts]\n"
        "modules:\n"
        "  expenses:\n"
        "    account: owner\n"
        "    mailbox_account: owner\n"
        "    facturas_folder_id: example-folder-id\n"
        f"    book: {sheet}\n"
        "    accountants_copy: {spreadsheet_id: bbbbbbbbbbbbbbbbbbbb, tab: R}\n",
        encoding="utf-8",
    )
    control = _control(tmp_path)

    assert control.would_be_off([]) == {}
    assert control.would_be_off(_rows(("switch/expenses", False))) == {
        "receipts": ModuleProblem("needs", ("expenses",))
    }


def test_sign_in_covers_a_module_that_is_still_half_filled(tmp_path: Path) -> None:
    """R-A33: the account saved from /admin can be signed in before its module is on."""
    (tmp_path / "erp.yaml").write_text("enabled: [admin, expenses]\n", encoding="utf-8")
    rows = _rows(("setup/modules.expenses.account", "box"))

    assert erp_google_scopes(tmp_path, rows) == {"box": [DRIVE_SCOPE, SHEETS_SCOPE]}


def test_an_account_choice_adds_one_or_replaces_it_by_code() -> None:
    """R-A34: the file's other accounts stay."""
    erp = ErpConfig(modules={"bank": {"accounts": [{"code": "A", "name": "uno"}]}})
    now = datetime(2026, 12, 8, tzinfo=UTC)
    rows = [
        StoredSetting("setup/modules.bank.accounts.B", {"code": "B", "name": "dos"}, "p", now),
        StoredSetting("setup/modules.bank.accounts.A", {"code": "A", "name": "otro"}, "p", now),
    ]

    accounts = apply(erp, rows).modules["bank"]["accounts"]

    assert [(a["code"], a["name"]) for a in accounts] == [("A", "otro"), ("B", "dos")]


def test_an_account_choice_makes_the_list_it_needs() -> None:
    """R-A34: the first account of a bank with no section yet."""
    row = StoredSetting(
        "setup/modules.bank.accounts.A", {"code": "A"}, "p", datetime(2026, 12, 8, tzinfo=UTC)
    )

    assert apply(ErpConfig(), [row]).modules["bank"]["accounts"] == [{"code": "A"}]


def test_a_chosen_value_answers_a_section_the_file_got_wrong() -> None:
    """R-A33: a module whose section was rejected can still be filled from the chat."""
    erp = ErpConfig()
    erp._rejected = ("modules.bank",)
    row = StoredSetting(
        "setup/modules.bank.statements_folder_id", "folder", "p", datetime(2026, 12, 8, tzinfo=UTC)
    )

    assert apply(erp, [row]).rejected == ()


@pytest.mark.parametrize(("value", "choice"), [(True, True), (False, False), ("on", None)])
def test_the_sunat_switch_is_not_a_module_choice(value: object, choice: bool | None) -> None:
    """R-A37, E-D528: ``sunat/lookups`` enables no module and is not reported as unused."""
    rows = _rows(("sunat/lookups", value))
    erp = ErpConfig(enabled=("admin",))

    assert sunat_lookups(rows) is choice
    assert apply(erp, rows) == erp
    assert LiveSettings([]).load(rows) == []


def test_the_server_facts_carry_the_configured_low_credits_level() -> None:
    """R-S13, R-A37: the card warns at ``sunat.perunio_low_credits``, not at a built-in number."""
    cfg = load_config(_EXAMPLE_CONFIG)
    cfg = cfg.model_copy(update={"sunat": cfg.sunat.model_copy(update={"perunio_low_credits": 7})})

    facts = app_module._sunat_facts(cfg, cast(Any, object()))

    assert facts.low_credits == 7
