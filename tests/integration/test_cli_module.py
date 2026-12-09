"""Integration test for ``invoicebot module`` through the real command line and registry (R-A32)."""

import shutil
from pathlib import Path

import pytest

from invoicebot import cli
from invoicebot.secrets import SecretStore
from invoicebot.settings import Settings
from invoicebot.sunat.fake import FakeSunat

EXAMPLE_CONFIG = Path(__file__).resolve().parents[2] / "config" / "example.yaml"


def test_dry_run_of_a_module_the_file_enables_says_it_would_go_on(
    test_database_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-A32: the command builds the registry as startup does, so an enabled catalog can be switched on."""
    shutil.copy(EXAMPLE_CONFIG, tmp_path / "config.yaml")
    (tmp_path / "erp.yaml").write_text("enabled: [admin, catalog]\n", encoding="utf-8")
    monkeypatch.setattr(cli.SecretStore, "load", lambda *_paths: SecretStore({}))
    monkeypatch.setattr(cli, "build_port", lambda *_args, **_kwargs: FakeSunat({}, {}))
    settings = Settings(
        config_path=tmp_path / "config.yaml",
        data_dir=tmp_path,
        secrets_path=tmp_path / "secrets.age",
        age_identity_path=tmp_path / "identity.txt",
        database_url=test_database_url,
    )
    shown: list[str] = []

    code = cli.main(["module", "on", "catalog", "--dry-run"], settings=settings, show=shown.append)

    assert (code, shown) == (0, ["dry run: catalog would go on; nothing stored"])
