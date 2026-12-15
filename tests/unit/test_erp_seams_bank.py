"""The composition of the bank module's outside seams (R-G29, R-K17, E-D120)."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Mapping
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import httpx
import pytest
import pytest_asyncio

from integration.expenses_fakes import SETTINGS
from invoicebot import app as app_module
from invoicebot import cli
from invoicebot.auth.providers import DRIVE_SCOPE
from invoicebot.config.loader import load_config
from invoicebot.config.models import Config
from invoicebot.erp_google.drive import GoogleFolders
from invoicebot.erp_seams import SeamInputs, with_bank, with_expenses
from invoicebot.google_scopes import erp_google_scopes
from invoicebot.kernel.files import MediaSlot
from invoicebot.kernel.setting_store import StoredSetting
from invoicebot.kernel.wiring import ModuleDeps, erp_registry
from invoicebot.modules import AVAILABLE
from invoicebot.pdfunlock.unlock import HelperUnlocker
from invoicebot.secrets import SecretStore
from invoicebot.settings import Settings

_EXAMPLE_CONFIG = Path(__file__).parents[2] / "config" / "example.yaml"
_PORT = cast(Any, object())  # the modules only keep the SUNAT port
_BANK = {
    "statements_folder_id": "eecc-statements-folder",
    "accounts": [
        {
            "code": "BA-PEN",
            "name": "Banco A",
            "currency": "PEN",
            "last4": "1234",
            "bank_folder": "Banco A",
            "currency_folder": "Soles",
            "format": "range",
            "first_month": "2026-01",
            "sheet_code": "BCA",
            "password_secret": "bank_ba_pen",
        }
    ],
}


@pytest.fixture
def cfg() -> Config:
    return load_config(_EXAMPLE_CONFIG)


@pytest_asyncio.fixture
async def http() -> AsyncIterator[httpx.AsyncClient]:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise AssertionError(f"nothing may be sent: {request.url.host}")

    async with httpx.AsyncClient(transport=httpx.MockTransport(refuse)) as client:
        yield client


def _write_erp(
    config_dir: Path, *enabled: str, account: str | None = "owner", bank: Mapping[str, Any] = _BANK
) -> None:
    expenses = {**SETTINGS, "mailbox_account": "invoices_a"}
    expenses.pop("account", None)
    if account is not None:
        expenses["account"] = account
    document = {"enabled": list(enabled), "modules": {"bank": bank, "expenses": expenses}}
    (config_dir / "erp.yaml").write_text(json.dumps(document), encoding="utf-8")  # JSON is YAML


def _deps(data_dir: Path) -> ModuleDeps:
    return ModuleDeps(_PORT, "20000000001", media=MediaSlot(), data_dir=data_dir)


def _inputs(
    cfg: Config, config_dir: Path, http: httpx.AsyncClient, helper_prefix: tuple[str, ...] = ("sandbox",)
) -> SeamInputs:
    return SeamInputs(cfg, config_dir, http, cast(Any, lambda account: object()), helper_prefix)


class _Unlockers:
    def __init__(self) -> None:
        self.sections: list[Mapping[str, Any]] = []

    def __call__(self, section: Mapping[str, Any]) -> HelperUnlocker:
        self.sections.append(section)
        return HelperUnlocker(read_password=lambda _name: None)


async def test_bank_alone_gets_drive_and_the_unlocker(
    cfg: Config, tmp_path: Path, http: httpx.AsyncClient
) -> None:
    """R-G29, E-D120: bank starts without expenses, on the ERP's Drive account."""
    _write_erp(tmp_path, "bank")
    unlockers = _Unlockers()

    deps = with_bank(_deps(tmp_path), _inputs(cfg, tmp_path, http), unlockers)

    assert isinstance(deps.folders, GoogleFolders)
    assert deps.pdf_unlocker is not None
    [section] = unlockers.sections
    assert [a["password_secret"] for a in section["accounts"]] == ["bank_ba_pen"]
    built = erp_registry(tmp_path, cfg, AVAILABLE, deps=deps)
    assert built is not None
    assert built[0].by_name("bank").daily
    assert app_module._erp_google_accounts(Settings(config_path=tmp_path / "config.yaml")) == ("owner",)


@pytest.mark.parametrize(("enabled", "account"), [(("admin",), "owner"), (("bank",), None)])
async def test_bank_off_or_without_an_account_builds_nothing(
    cfg: Config, tmp_path: Path, http: httpx.AsyncClient, enabled: tuple[str, ...], account: str | None
) -> None:
    """R-K17, E-D120: no password is read for a bank that cannot start."""
    _write_erp(tmp_path, *enabled, account=account)
    unlockers = _Unlockers()
    deps = _deps(tmp_path)

    assert with_bank(deps, _inputs(cfg, tmp_path, http), unlockers) is deps
    assert unlockers.sections == []


async def test_the_unlocker_gets_the_validated_section(
    cfg: Config, tmp_path: Path, http: httpx.AsyncClient
) -> None:
    """E-D120: an account switched off with a quoted "false" is off for the passwords too."""
    bank = {**_BANK, "accounts": [{**_BANK["accounts"][0], "active": "false"}]}
    _write_erp(tmp_path, "bank", bank=bank)
    unlockers = _Unlockers()

    with_bank(_deps(tmp_path), _inputs(cfg, tmp_path, http), unlockers)

    assert [a["active"] for a in unlockers.sections[0]["accounts"]] == [False]


@pytest.mark.parametrize(
    "case",
    [
        (None, _BANK, True, "modules.expenses.account"),
        ("owner", {}, True, "config is invalid"),
        ("owner", _BANK, False, "google config"),
    ],
    ids=["no-account", "bad-section", "no-google"],
)
async def test_a_bank_that_cannot_start_says_why(
    cfg: Config,
    tmp_path: Path,
    http: httpx.AsyncClient,
    caplog: pytest.LogCaptureFixture,
    case: tuple[str | None, dict[str, Any], bool, str],
) -> None:
    """E-D120: the log names what is missing, and no password is read."""
    account, bank, google, said = case
    _write_erp(tmp_path, "bank", account=account, bank=bank)
    if not google:
        cfg = cfg.model_copy(update={"google": None})
    unlockers = _Unlockers()
    deps = _deps(tmp_path)

    assert with_bank(deps, _inputs(cfg, tmp_path, http), unlockers) is deps
    assert unlockers.sections == []
    assert [said in record.getMessage() for record in caplog.records] == [True]


async def test_bank_and_expenses_share_one_drive(
    cfg: Config, tmp_path: Path, http: httpx.AsyncClient
) -> None:
    """E-D120: one Drive adapter serves both modules."""
    _write_erp(tmp_path, "bank", "expenses")
    inputs = _inputs(cfg, tmp_path, http)
    expenses = with_expenses(_deps(tmp_path), inputs)

    deps = with_bank(expenses, inputs, _Unlockers())

    assert deps.folders is expenses.folders
    assert deps.pdf_unlocker is not None


async def test_the_menu_listing_keeps_every_module_with_bank_on(cfg: Config, tmp_path: Path) -> None:
    """R-K15, R-K17: the CLI builds bank too, without loading a password."""
    _write_erp(tmp_path, "admin", "bank", "expenses")
    settings = Settings(config_path=tmp_path / "config.yaml", data_dir=tmp_path)

    built = await cli._menu_registry(settings, cfg, _PORT)

    assert built is not None
    assert built[0].by_name("bank").daily
    assert built[0].by_name("expenses").periodic


async def test_a_module_switched_on_in_the_chat_gets_its_seams(
    cfg: Config, tmp_path: Path, http: httpx.AsyncClient
) -> None:
    """R-K17: ``app._erp_deps`` reads the ERP config in use, so a choice turns a module's seams on."""
    _write_erp(tmp_path, "admin")
    choice = StoredSetting("switch/bank", True, "owner", datetime(2026, 12, 9, tzinfo=UTC))
    bare = replace(_deps(tmp_path), choices=(choice,))
    store = SecretStore({"bank_ba_pen": "synthetic"})

    deps = app_module._erp_deps(bare, _inputs(cfg, tmp_path, http), store)

    assert isinstance(deps.folders, GoogleFolders)
    assert deps.pdf_unlocker is not None
    assert app_module._erp_deps(_deps(tmp_path), _inputs(cfg, tmp_path, http), store).pdf_unlocker is None


def test_signing_in_for_bank_asks_for_the_full_drive(tmp_path: Path) -> None:
    """E-D049: bank files into folders the owner made."""
    _write_erp(tmp_path, "bank")

    assert erp_google_scopes(tmp_path) == {"owner": [DRIVE_SCOPE]}


async def test_bank_without_the_helper_sandbox_reads_no_password(
    cfg: Config, tmp_path: Path, http: httpx.AsyncClient, caplog: pytest.LogCaptureFixture
) -> None:
    """R-9.1, E-D127: the helper that gets the passwords never runs on a statement outside its sandbox."""
    _write_erp(tmp_path, "bank")
    unlockers = _Unlockers()

    deps = with_bank(_deps(tmp_path), _inputs(cfg, tmp_path, http, ()), unlockers)

    assert (deps.pdf_unlocker, unlockers.sections) == (None, [])
    assert "bank needs the helper sandbox" in caplog.text
