"""Integration tests for ``invoicebot module`` through the real command line and registry (R-A32)."""

import shutil
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import psycopg
import pytest

from invoicebot import cli
from invoicebot.secrets import SecretStore
from invoicebot.settings import Settings
from invoicebot.sunat.fake import FakeSunat

EXAMPLE_CONFIG = Path(__file__).resolve().parents[2] / "config" / "example.yaml"
OWNER_AUDIT = "SELECT action, subject, detail FROM k_audit WHERE detail->>'via' = 'cli' ORDER BY id"

pytestmark = pytest.mark.usefixtures("db_pool", "empty_settings")
type Run = Callable[..., tuple[int, list[str]]]


@pytest.fixture
def run(test_database_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Run:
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


@pytest.fixture
def cli_audit(test_database_url: str) -> Iterator[Callable[[], list[tuple[Any, ...]]]]:
    """Read the audit rows the command wrote (a plain connection: the command runs its own event loop)."""

    def read() -> list[tuple[Any, ...]]:
        with psycopg.connect(test_database_url) as conn:
            return conn.execute(OWNER_AUDIT).fetchall()

    yield read
    with psycopg.connect(test_database_url) as conn:
        conn.execute("DELETE FROM k_audit WHERE detail->>'via' = 'cli'")


def test_without_yes_a_module_is_only_looked_at(run: Run) -> None:
    """R-A32: the default is a dry run; it says what would happen and how to apply it."""
    assert run("admin", "on", "catalog") == (
        0,
        ["dry run: catalog would go on; nothing stored. Add --yes to apply"],
    )


def test_yes_stores_the_switch_of_a_module_the_file_does_not_enable(
    run: Run, cli_audit: Callable[[], list[tuple[Any, ...]]]
) -> None:
    """R-A32: with erp.yaml enabling only admin, `on catalog --yes` stores the switch and audits it."""
    code, shown = run("admin", "on", "catalog", "--yes")

    assert (code, shown) == (0, ["catalog: on. Restart the bot for it to apply"])
    assert cli_audit() == [
        ("module_switched", "switch/catalog", {"before": None, "after": True, "via": "cli"})
    ]


def test_a_module_that_needs_another_is_refused_through_the_real_registry(run: Run) -> None:
    """R-A32: results needs sales; with sales off the real registry refuses it and says so."""
    code, shown = run("admin", "on", "results", "--yes")

    assert code == 1
    assert len(shown) == 1
    assert shown[0].startswith("results would not start: ")
