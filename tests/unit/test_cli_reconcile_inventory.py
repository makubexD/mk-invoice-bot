"""R-9.16: the ``reconcile-inventory`` CLI run: count output, refusals and Google failures."""

from __future__ import annotations

import argparse
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any, cast

import pytest

import invoicebot.cli as cli
from invoicebot.config.models import Config
from invoicebot.erp_google.drive_walk import WalkedFile
from invoicebot.ops.reconcile_inventory import CSV_NAME
from invoicebot.settings import Settings
from invoicebot.sinks.google_api import GoogleError

TREE = {
    ("root", "Empresa"): "empresa",
    ("empresa", "Facturas"): "facturas",
    ("facturas", "2024"): "facturas-2024",
    ("facturas", "2025"): "facturas-2025",
    ("empresa", "EECC"): "eecc",
    ("empresa", "Exportaciones"): "exportaciones",
}

FILES: dict[str, tuple[WalkedFile, ...]] = {
    "facturas-2024": (
        WalkedFile("synthetic-1", "Factura_F005-3500.pdf", "", "2024-01-02T03:04:05.000Z", 1234),
    ),
    "facturas-2025": (WalkedFile("synthetic-2", "FACTURA_E001-828.pdf", "", None, None),),
    "eecc": (WalkedFile("synthetic-3", "10000000006-31-EG01-001.pdf", "", None, None),),
    "exportaciones": (WalkedFile("synthetic-4", "scan 001.pdf", "", None, None),),
}

COUNTS = ["EECC: 1", "Exportaciones: 1", "Facturas/2024: 1", "Facturas/2025: 1"]


@dataclass(frozen=True)
class _Entry:
    id: str


class _Folders:
    def __init__(self, tree: dict[tuple[str, str], str], *, fail: bool = False) -> None:
        self._tree = tree
        self._fail = fail
        self.calls: list[tuple[str, ...]] = []

    async def child(self, parent_id: str, name: str) -> _Entry | None:
        self.calls.append(("child", parent_id, name))
        if self._fail:
            raise GoogleError(500)
        found = self._tree.get((parent_id, name))
        return None if found is None else _Entry(found)

    async def put_file(self, folder_id: str, name: str, data: bytes, mime: str) -> str:
        self.calls.append(("put_file", folder_id, name, mime))
        return "synthetic-csv-id"


def _walker(files: dict[str, tuple[WalkedFile, ...]]) -> Callable[[str], AsyncIterator[WalkedFile]]:
    async def walking(root_id: str) -> AsyncIterator[WalkedFile]:
        for found in files.get(root_id, ()):
            yield found

    return walking


class _Transaction:
    async def __aenter__(self) -> _Transaction:
        return self

    async def __aexit__(self, *args: object) -> bool:
        return False


class _Conn:
    async def execute(self, *args: object) -> None:
        pass

    def transaction(self) -> _Transaction:
        return _Transaction()


class _Pool:
    def __init__(self) -> None:
        self.conn = _Conn()
        self.opened = False
        self.closed = False

    async def open(self, wait: bool) -> None:
        self.opened = True

    async def close(self) -> None:
        self.closed = True

    @asynccontextmanager
    async def connection(self) -> AsyncIterator[_Conn]:
        yield self.conn


def _settings() -> Settings:
    return Settings(database_url="postgresql://synthetic/db")


def _use(
    monkeypatch: pytest.MonkeyPatch,
    folders: _Folders,
    files: dict[str, tuple[WalkedFile, ...]] = FILES,
    entered_ids: frozenset[str] = frozenset(),
) -> _Pool:
    pool = _Pool()
    walker = _walker(files)

    @asynccontextmanager
    async def open_drive(
        settings: Settings,
        cfg: Config,
        account: str,
        *,
        transport: Any = None,
        entered: set[str] | None = None,
    ) -> AsyncIterator[tuple[_Folders, Callable[[str], AsyncIterator[WalkedFile]]]]:
        if entered is not None:
            entered.update(entered_ids)
        yield folders, walker

    monkeypatch.setattr(cli, "_open_reconcile_drive", open_drive)
    monkeypatch.setattr(cli, "create_pool", lambda url: pool)
    return pool


async def test_reconcile_inventory_run_prints_only_count_lines(monkeypatch: pytest.MonkeyPatch) -> None:
    """R-9.16: a successful run prints only the count lines and closes the pool."""
    pool = _use(monkeypatch, _Folders(TREE))
    shown: list[str] = []

    code = await cli._run_reconcile_inventory(
        _settings(), cast(Config, object()), "synthetic-google", None, show=shown.append, transport=None
    )

    assert code == 0
    assert shown == COUNTS
    assert pool.opened
    assert pool.closed


async def test_reconcile_inventory_run_refuses_a_csv_folder_the_walk_entered(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """R-9.16: the folder ids the walk enters reach run_inventory, so a walked subfolder is refused."""
    folders = _Folders(TREE)
    _use(monkeypatch, folders, entered_ids=frozenset({"deep-subfolder"}))
    shown: list[str] = []

    code = await cli._run_reconcile_inventory(
        _settings(),
        cast(Config, object()),
        "synthetic-google",
        "deep-subfolder",
        show=shown.append,
        transport=None,
    )

    assert code == 1
    assert shown
    assert not [call for call in folders.calls if call[0] == "put_file"]


async def test_reconcile_inventory_run_google_error_prints_class_name_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """R-9.16: a Google error exits 1 with only its class name, never Google's message."""
    pool = _use(monkeypatch, _Folders(TREE, fail=True))
    shown: list[str] = []

    code = await cli._run_reconcile_inventory(
        _settings(), cast(Config, object()), "synthetic-google", None, show=shown.append, transport=None
    )

    assert code == 1
    assert shown == ["reconcile-inventory: the inventory could not be read (GoogleError)"]
    assert pool.opened
    assert pool.closed


async def test_reconcile_inventory_run_shows_a_refusal_message(monkeypatch: pytest.MonkeyPatch) -> None:
    """R-9.16: a refused CSV folder shows its fixed message and exits 1."""
    _use(monkeypatch, _Folders(TREE))
    shown: list[str] = []

    code = await cli._run_reconcile_inventory(
        _settings(),
        cast(Config, object()),
        "synthetic-google",
        "facturas-2024",
        show=shown.append,
        transport=None,
    )

    assert code == 1
    assert shown == ["the CSV folder must be a private folder outside Empresa"]


async def test_reconcile_inventory_run_refuses_an_existing_csv(monkeypatch: pytest.MonkeyPatch) -> None:
    """R-9.16: an existing CSV in csv_folder shows its message and exits 1."""
    _use(monkeypatch, _Folders({**TREE, ("private-folder", CSV_NAME): "existing-csv"}))
    shown: list[str] = []

    code = await cli._run_reconcile_inventory(
        _settings(),
        cast(Config, object()),
        "synthetic-google",
        "private-folder",
        show=shown.append,
        transport=None,
    )

    assert code == 1
    assert shown == [f"{CSV_NAME} already exists in that folder; remove it first"]


def test_reconcile_inventory_cli_refuses_a_malformed_csv_folder(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """R-9.16: a malformed --csv-folder exits 2 with a parser error that does not echo the value."""
    parser = argparse.ArgumentParser(prog="invoicebot")
    args = argparse.Namespace(csv_folder="bad value!")

    with pytest.raises(SystemExit) as exited:
        cli._reconcile_inventory(
            parser,
            Settings(),
            cast(Config, object()),
            args,
            show=lambda line: None,
            transport=None,
        )

    assert exited.value.code == 2
    err = capsys.readouterr().err
    assert "--csv-folder must be a Drive folder id" in err
    assert "bad value!" not in err
