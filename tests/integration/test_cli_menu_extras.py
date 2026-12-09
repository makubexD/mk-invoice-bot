"""Integration tests for the module entries ``telegram commands`` publishes with the catalog on (R-K11)."""

from pathlib import Path
from typing import Any

import pytest
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from invoicebot import cli
from invoicebot.config.loader import load_config
from invoicebot.config.models import Config
from invoicebot.secrets import SecretStore
from invoicebot.settings import Settings
from invoicebot.store.db import Pool
from invoicebot.sunat.fake import FakeSunat

pytestmark = pytest.mark.asyncio(loop_scope="session")

EXAMPLE_CONFIG = Path(__file__).resolve().parents[2] / "config" / "example.yaml"


@pytest.fixture
def cfg() -> Config:
    """The synthetic example config."""
    return load_config(EXAMPLE_CONFIG)


@pytest.fixture
def built_with(monkeypatch: pytest.MonkeyPatch) -> list[Config]:
    """Fake the secret store and ``build_port``; return the configs ``build_port`` was called with."""
    calls: list[Config] = []

    def fake_build_port(cfg: Config, _store: SecretStore, _pool: Pool, *, lookups: bool | None) -> FakeSunat:
        calls.append(cfg)
        return FakeSunat({}, {})

    monkeypatch.setattr(cli.SecretStore, "load", lambda *_paths: SecretStore({}))
    monkeypatch.setattr(cli, "build_port", fake_build_port)
    return calls


def _settings(tmp_path: Path, database_url: str | None) -> Settings:
    """Build settings whose ``erp.yaml`` enables the admin module and the catalog."""
    (tmp_path / "erp.yaml").write_text("enabled: [admin, catalog]\n", encoding="utf-8")
    return Settings(
        config_path=tmp_path / "config.yaml",
        secrets_path=tmp_path / "secrets.age",
        age_identity_path=tmp_path / "identity.txt",
        database_url=database_url,
    )


async def test_module_menu_extras_with_catalog_on_keeps_the_admin_entries(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
    test_database_url: str,
    tmp_path: Path,
    cfg: Config,
    built_with: list[Config],
) -> None:
    """R-K11, R-C1: the owner gets the admin and catalog entries; the port is built once from ``cfg``."""
    extras, _people = await cli._module_menu_extras(_settings(tmp_path, test_database_url), cfg)

    assert extras[cfg.owner.profile] == [
        ("admin", "Personas y permisos"),
        ("guia_admin", "Guía del administrador"),
        ("catalogo", "Catálogo de proveedores, clientes y productos"),
    ]
    assert built_with == [cfg]


async def test_module_menu_extras_without_a_database_builds_no_port(
    tmp_path: Path, cfg: Config, built_with: list[Config]
) -> None:
    """R-K11 without a database there are no module entries and no SUNAT port."""
    result = await cli._module_menu_extras(_settings(tmp_path, None), cfg)

    assert result == ({}, {})
    assert built_with == []
