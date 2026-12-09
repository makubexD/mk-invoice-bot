"""Integration tests for ``invoicebot module`` through the real command line and registry (R-A32)."""

import shutil
from collections.abc import Callable
from pathlib import Path

import pytest

from invoicebot import cli
from invoicebot.secrets import SecretStore
from invoicebot.settings import Settings
from invoicebot.sunat.fake import FakeSunat

EXAMPLE_CONFIG = Path(__file__).resolve().parents[2] / "config" / "example.yaml"

pytestmark = pytest.mark.usefixtures("db_pool", "empty_settings")


@pytest.fixture
def run(
    test_database_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Callable[..., tuple[int, list[str]]]:
    """Return a runner of ``module`` with an ``erp.yaml`` enabling the given modules."""
    shutil.copy(EXAMPLE_CONFIG, tmp_path / "config.yaml")
    monkeypatch.setattr(cli.SecretStore, "load", lambda *_paths: SecretStore({}))
    monkeypatch.setattr(cli, "build_port", lambda *_args, **_kwargs: FakeSunat({}, {}))
    settings = Settings(
        config_path=tmp_path / "config.yaml",
        data_dir=tmp_path,
        secrets_path=tmp_path / "secrets.age",
        age_identity_path=tmp_path / "identity.txt",
        database_url=test_database_url,
    )

    def runner(enabled: str, *argv: str) -> tuple[int, list[str]]:
        (tmp_path / "erp.yaml").write_text(f"enabled: [{enabled}]\n", encoding="utf-8")
        shown: list[str] = []
        return cli.main(["module", *argv], settings=settings, show=shown.append), shown

    return runner


def test_dry_run_of_a_module_the_file_enables_says_it_would_go_on(
    run: Callable[..., tuple[int, list[str]]],
) -> None:
    """R-A32: the command builds the registry as startup does, so an enabled catalog can be switched on."""
    assert run("admin, catalog", "on", "catalog", "--dry-run") == (
        0,
        ["dry run: catalog would go on; nothing stored"],
    )


def test_a_module_that_needs_another_is_refused_through_the_real_registry(
    run: Callable[..., tuple[int, list[str]]],
) -> None:
    """R-A32: results needs sales; with sales off the real registry refuses it and says so."""
    code, shown = run("admin", "on", "results", "--dry-run")

    assert code == 1
    assert len(shown) == 1
    assert shown[0].startswith("results would not start: ")
