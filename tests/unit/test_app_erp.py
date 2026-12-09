"""The composition of the expenses module's outside seams (R-G2, R-K17, E-D049)."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

import httpx
import pyrage
import pytest
import pytest_asyncio
import yaml

from integration.expenses_fakes import SETTINGS, FakeFolders, FakeSheet
from invoicebot import app as app_module
from invoicebot import cli
from invoicebot.auth.msal_cache import AuthRequired
from invoicebot.config.loader import load_config
from invoicebot.config.models import Config
from invoicebot.erp_google.drive import GoogleFolders
from invoicebot.erp_google.mail import GmailSearch
from invoicebot.erp_google.sheets import GoogleSheetRows
from invoicebot.erp_seams import LateSeams, SeamInputs, with_expenses
from invoicebot.filetext import HelperReader
from invoicebot.kernel.files import MediaSlot
from invoicebot.kernel.storage import StorageRefused, StorageUnavailable
from invoicebot.kernel.wiring import ModuleDeps, erp_registry
from invoicebot.modules import AVAILABLE
from invoicebot.queue.worker import HEAVY
from invoicebot.secrets import SecretStore
from invoicebot.settings import Settings

_EXAMPLE_CONFIG = Path(__file__).parents[2] / "config" / "example.yaml"
_PORT = cast(Any, object())  # the modules only keep the SUNAT port


@pytest.fixture
def cfg() -> Config:
    return load_config(_EXAMPLE_CONFIG)


@pytest_asyncio.fixture
async def http() -> AsyncIterator[httpx.AsyncClient]:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise AssertionError(f"nothing may be sent: {request.url.host}")

    async with httpx.AsyncClient(transport=httpx.MockTransport(refuse)) as client:
        yield client


def _write_erp(config_dir: Path, *enabled: str) -> None:
    modules = {"expenses": {**SETTINGS, "account": "owner", "mailbox_account": "invoices_a"}}
    document = {"enabled": list(enabled), "modules": modules}
    (config_dir / "erp.yaml").write_text(json.dumps(document), encoding="utf-8")  # JSON is YAML


def _deps(data_dir: Path) -> ModuleDeps:
    return ModuleDeps(_PORT, "20000000001", media=MediaSlot(), data_dir=data_dir)


def _unsigned(cfg: Config, tmp_path: Path, http: httpx.AsyncClient) -> SeamInputs:
    """Return inputs with the app's own token providers over a data folder holding no token."""
    identity = tmp_path / "identity.txt"
    identity.write_text(str(pyrage.x25519.Identity.generate()), encoding="utf-8")
    settings = Settings(data_dir=tmp_path, age_identity_path=identity)
    store = SecretStore({"google_client_secret": "synthetic-client-secret"})
    tokens = app_module._google_tokens(settings, cfg, http, store, ("owner", "invoices_a"))
    return SeamInputs(cfg, tmp_path, http, tokens.__getitem__, ())


async def test_without_expenses_nothing_google_is_built(
    cfg: Config, tmp_path: Path, http: httpx.AsyncClient
) -> None:
    """R-K17: a module that is off asks for no account and no seam."""
    _write_erp(tmp_path, "admin")

    def no_tokens(account: str) -> Any:
        raise AssertionError(f"a token source was asked for {account}")

    deps = _deps(tmp_path)

    assert with_expenses(deps, SeamInputs(cfg, tmp_path, http, no_tokens, ())) is deps
    assert app_module._erp_google_accounts(Settings(config_path=tmp_path / "config.yaml")) == ()


async def test_with_expenses_every_seam_is_set(cfg: Config, tmp_path: Path, http: httpx.AsyncClient) -> None:
    """R-G2, R-G7: the reader waits in the same slot as every other heavy helper."""
    _write_erp(tmp_path, "expenses")

    deps = with_expenses(_deps(tmp_path), _unsigned(cfg, tmp_path, http))

    assert isinstance(deps.folders, GoogleFolders)
    assert isinstance(deps.sheets, GoogleSheetRows)
    assert isinstance(deps.mail, GmailSearch)
    assert isinstance(deps.reader, HelperReader)
    assert deps.reader.slot is HEAVY
    assert app_module._erp_google_accounts(Settings(config_path=tmp_path / "config.yaml")) == (
        "owner",
        "invoices_a",
    )


async def test_a_missing_sign_in_still_builds_the_module(
    cfg: Config, tmp_path: Path, http: httpx.AsyncClient
) -> None:
    """R-K17: no token stops nothing at startup; the Drive call fails as an unusable store."""
    _write_erp(tmp_path, "expenses")
    deps = with_expenses(_deps(tmp_path), _unsigned(cfg, tmp_path, http))

    built = erp_registry(tmp_path, cfg, AVAILABLE, deps=deps)

    assert built is not None
    assert deps.folders is not None
    with pytest.raises((StorageUnavailable, StorageRefused)):
        await deps.folders.children("folder")


async def test_without_google_config_the_modules_stay_off(
    cfg: Config, tmp_path: Path, http: httpx.AsyncClient
) -> None:
    """R-K17: the module refuses itself, and capture runs alone."""
    _write_erp(tmp_path, "expenses")
    without = cfg.model_copy(update={"google": None})

    deps = with_expenses(_deps(tmp_path), SeamInputs(without, tmp_path, http, cast(Any, None), ()))

    assert erp_registry(tmp_path, without, AVAILABLE, deps=deps) is None


async def test_a_bad_erp_file_builds_nothing(cfg: Config, tmp_path: Path, http: httpx.AsyncClient) -> None:
    """R-K17: ERP config never stops capture."""
    (tmp_path / "erp.yaml").write_text(yaml.safe_dump({"enabled": ["expenses"]}), encoding="utf-8")
    deps = _deps(tmp_path)

    assert with_expenses(deps, SeamInputs(cfg, tmp_path, http, cast(Any, None), ())) is deps


async def test_the_periodic_task_runs_in_the_background() -> None:
    """E-D050: the modules' loops start with the app's own."""

    async def loop() -> None:
        return None

    erp = cast(Any, type("Wiring", (), {"periodic": (loop,)}))

    assert app_module._optional_tasks(None, erp) == {"erp-periodic-0": loop}
    assert app_module._optional_tasks(None, None) == {}


async def test_the_menu_listing_keeps_expenses_on(cfg: Config, tmp_path: Path) -> None:
    """R-K15, R-K17: the CLI builds the registry as the app does."""
    _write_erp(tmp_path, "expenses")
    settings = Settings(config_path=tmp_path / "config.yaml", data_dir=tmp_path)

    built = await cli._menu_registry(settings, cfg, _PORT)

    assert built is not None
    registry, _erp = built
    assert registry.by_name("expenses").periodic


async def test_the_menu_registry_client_gets_the_configured_timeout(
    cfg: Config, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-K17: the HTTP client the menu listing builds has a timeout from config, not httpx's default."""
    timeouts: list[object] = []
    real = httpx.AsyncClient

    def make(*args: Any, **kwargs: Any) -> httpx.AsyncClient:
        timeouts.append(kwargs.get("timeout", "unset"))
        return real(*args, **kwargs)

    monkeypatch.setattr("invoicebot.cli.httpx.AsyncClient", make)
    _write_erp(tmp_path, "expenses")

    await cli._menu_registry(Settings(config_path=tmp_path / "config.yaml", data_dir=tmp_path), cfg, _PORT)

    assert timeouts == [float(cfg.sunat.timeout_seconds)]


async def test_late_tokens_serve_the_source_filled_in_after_the_build() -> None:
    """D135: the modules share the app's one token source, which is built after them."""

    class _Source:
        async def token(self) -> str:
            return "synthetic-access"

    late = LateSeams()
    source = late.tokens("owner")
    with pytest.raises(AuthRequired):
        await source.token()

    late.fill(cast(Any, object()), {"owner": _Source()})

    assert await source.token() == "synthetic-access"


@pytest.mark.parametrize(
    ("enabled", "drive", "on"),
    [(("sales", "exports"), True, True), (("exports",), True, False), (("sales", "exports"), False, False)],
    ids=["on", "without-sales", "without-drive"],
)
async def test_exports_needs_sales_and_drive(
    cfg: Config, tmp_path: Path, enabled: tuple[str, ...], drive: bool, on: bool
) -> None:
    """R-E1, R-K17: without either only exports stays off, and the app still starts."""
    document = {
        "enabled": ["admin", *enabled],
        "operations_folder_id": "example-operations-folder-id",
        "mail": {"account": "company"},
        "modules": {
            "sales": {"proforma_templates": {"es": "example-proforma-id"}, "proforma_tab": "Proforma"}
        },
    }
    (tmp_path / "erp.yaml").write_text(json.dumps(document), encoding="utf-8")
    deps = replace(
        _deps(tmp_path),
        folders=FakeFolders("root") if drive else None,
        sheets=FakeSheet() if drive else None,
        company_mail=cast(Any, object()),  # sales only holds it
    )

    built = erp_registry(tmp_path, cfg, AVAILABLE, deps=deps)

    assert built is not None
    registry, _erp = built
    assert registry.has("exports") is on
