"""R-9.16: the ``reconcile-exceptions`` CLI: arguments, settings, wiring and report output."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, cast

import pytest

import invoicebot.cli as cli
import invoicebot.expenses_load as expenses_load
from invoicebot.config.models import Config
from invoicebot.expenses_load import ExceptionsRun
from invoicebot.kernel.config import ErpConfig
from invoicebot.modules.expenses.reconcile_compare import CsvExists
from invoicebot.settings import Settings
from invoicebot.sinks.google_api import GoogleError

REPO_ROOT = Path(__file__).resolve().parents[2]
EXAMPLE_CONFIG = REPO_ROOT / "config" / "example.yaml"
FOLDER_ID = "synthetic-csv-folder-id"
FIRST_MONTH = "2025-01"
LAST_MONTH = "2025-03"

ERP = ErpConfig(
    modules={
        "expenses": {
            "facturas_folder_id": "synthetic-facturas-folder",
            "book": {"spreadsheet_id": "synthetic-book-id", "tab": "2026"},
            "account": "drive-account",
            "mailbox_account": "mailbox-account",
            "accountants_copy": {"spreadsheet_id": "synthetic-copy-id", "tab": "2026"},
        }
    }
)


def _args(*, first: str = FIRST_MONTH, last: str = LAST_MONTH, folder: str = FOLDER_ID) -> list[str]:
    return ["reconcile-exceptions", "--from", first, "--to", last, "--csv-folder", folder]


def test_reconcile_exceptions_refuses_a_malformed_csv_folder(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """R-9.16: a malformed --csv-folder exits 2 before any request, without echoing the value."""
    with pytest.raises(SystemExit) as exited:
        cli.main(_args(folder="bad value!"), settings=Settings(config_path=EXAMPLE_CONFIG))

    assert exited.value.code == 2
    err = capsys.readouterr().err
    assert "--csv-folder must be a Drive folder id" in err
    assert "bad value!" not in err


@pytest.mark.parametrize(
    ("option", "value"),
    [
        ("--from", "2025-1"),
        ("--from", "2025-13"),
        ("--from", "not-a-month"),
        ("--to", "2025-00"),
        ("--to", "2025-12-01"),
    ],
)
def test_reconcile_exceptions_refuses_a_malformed_month(
    option: str, value: str, capsys: pytest.CaptureFixture[str]
) -> None:
    """R-9.16: a malformed --from or --to exits 2 with a parser error that does not echo the value."""
    args = _args(first=value) if option == "--from" else _args(last=value)

    with pytest.raises(SystemExit) as exited:
        cli.main(args, settings=Settings(config_path=EXAMPLE_CONFIG))

    assert exited.value.code == 2
    err = capsys.readouterr().err
    assert f"{option} must be a month (YYYY-MM)" in err
    assert value not in err


def test_reconcile_exceptions_requires_database_url(capsys: pytest.CaptureFixture[str]) -> None:
    """R-9.16: without DATABASE_URL the report exits 2 before any request."""
    with pytest.raises(SystemExit) as exited:
        cli.main(_args(), settings=Settings(config_path=EXAMPLE_CONFIG))

    assert exited.value.code == 2
    assert "DATABASE_URL must be set for the exceptions" in capsys.readouterr().err


def test_reconcile_exceptions_help_names_the_command(capsys: pytest.CaptureFixture[str]) -> None:
    """R-9.16: the top-level help lists the reconcile-exceptions command."""
    with pytest.raises(SystemExit) as stop:
        cli.main(["--help"])

    assert stop.value.code == 0
    assert "reconcile-exceptions" in capsys.readouterr().out


def test_reconcile_exceptions_passes_months_and_csv_folder_to_the_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """R-9.16: a valid run passes the month bounds and csv folder and returns its code."""
    recorded: list[ExceptionsRun] = []

    async def fake_run(
        settings: Settings,
        cfg: Config,
        erp: ErpConfig,
        run: ExceptionsRun,
        *,
        opener: object,
        show: object,
    ) -> int:
        recorded.append(run)
        return 0

    monkeypatch.setattr(cli, "_erp_in_use", lambda settings: ErpConfig())
    monkeypatch.setattr(cli, "run_exceptions_command", fake_run)
    settings = Settings(database_url="postgresql://synthetic/db", config_path=EXAMPLE_CONFIG)

    code = cli.main(_args(), settings=settings)

    assert code == 0
    assert recorded == [ExceptionsRun(FIRST_MONTH, LAST_MONTH, FOLDER_ID)]


class _Pool:
    def __init__(self) -> None:
        self.opened = False
        self.closed = False

    async def open(self, wait: bool) -> None:
        self.opened = True

    async def close(self) -> None:
        self.closed = True

    @asynccontextmanager
    async def connection(self) -> AsyncIterator[object]:
        yield object()


def _opener() -> Any:
    @asynccontextmanager
    async def opening(settings: Settings, cfg: Config, account: str) -> AsyncIterator[tuple[Any, Any]]:
        yield object(), object()

    return opening


def _use(monkeypatch: pytest.MonkeyPatch, run_exceptions: Any) -> tuple[_Pool, list[tuple[object, ...]]]:
    pool = _Pool()
    recorded: list[tuple[object, ...]] = []

    async def fake_run(
        conn: object,
        folders: object,
        csv_folder: str,
        escape: Any,
        first: str,
        last: str,
    ) -> dict[str, int]:
        recorded.append((csv_folder, first, last))
        return await run_exceptions(conn, folders, csv_folder, escape, first, last)

    monkeypatch.setattr(expenses_load, "create_pool", lambda url: pool)
    monkeypatch.setattr(expenses_load, "run_exceptions", fake_run)
    return pool, recorded


async def test_reconcile_exceptions_command_prints_counts_and_closes_the_pool(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """R-9.16: a successful run prints one ``kind: count`` line per kind and closes the pool."""
    pool, recorded = _use(monkeypatch, lambda *args: _counts({"orphan_row": 2, "missing_statement": 0}))
    shown: list[str] = []

    code = await expenses_load.run_exceptions_command(
        Settings(database_url="postgresql://synthetic/db"),
        cast(Config, object()),
        ERP,
        ExceptionsRun(FIRST_MONTH, LAST_MONTH, FOLDER_ID),
        opener=_opener(),
        show=shown.append,
    )

    assert code == 0
    assert shown == ["orphan_row: 2", "missing_statement: 0"]
    assert recorded == [(FOLDER_ID, FIRST_MONTH, LAST_MONTH)]
    assert pool.opened
    assert pool.closed


async def test_reconcile_exceptions_command_refuses_an_existing_csv(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """R-9.16: CsvExists shows its message and exits 1."""
    message = "reconcile_exceptions.csv already exists in that folder; remove it first"
    _use(monkeypatch, lambda *args: _raises(CsvExists(message)))
    shown: list[str] = []

    code = await expenses_load.run_exceptions_command(
        Settings(database_url="postgresql://synthetic/db"),
        cast(Config, object()),
        ERP,
        ExceptionsRun(FIRST_MONTH, LAST_MONTH, FOLDER_ID),
        opener=_opener(),
        show=shown.append,
    )

    assert code == 1
    assert shown == [message]


async def test_reconcile_exceptions_command_google_error_prints_class_name_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """R-9.16: a Google error exits 1 with the fixed failure line and only its class name."""
    pool, _ = _use(monkeypatch, lambda *args: _raises(GoogleError(500)))
    shown: list[str] = []

    code = await expenses_load.run_exceptions_command(
        Settings(database_url="postgresql://synthetic/db"),
        cast(Config, object()),
        ERP,
        ExceptionsRun(FIRST_MONTH, LAST_MONTH, FOLDER_ID),
        opener=_opener(),
        show=shown.append,
    )

    assert code == 1
    assert shown == ["reconcile-exceptions: the report could not run (GoogleError)"]
    assert pool.opened
    assert pool.closed


async def _counts(result: dict[str, int]) -> dict[str, int]:
    return result


async def _raises(error: Exception) -> dict[str, int]:
    raise error
