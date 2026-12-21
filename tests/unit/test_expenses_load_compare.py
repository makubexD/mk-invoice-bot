"""R-9.16: exit paths of the ``reconcile-compare`` command."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any, cast

import pytest

import invoicebot.expenses_load as expenses_load
from invoicebot.config.models import Config
from invoicebot.expenses_load import CompareRun, run_compare_command
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.storage import StorageUnavailable
from invoicebot.modules.expenses.reconcile_compare import CsvExists
from invoicebot.settings import Settings
from invoicebot.sinks.google_api import GoogleError

SECTION: dict[str, Any] = {
    "facturas_folder_id": "facturas-folder",
    "book": {"spreadsheet_id": "book-sheet-id", "tab": "2026"},
    "account": "g",
    "mailbox_account": "m",
    "accountants_copy": {"spreadsheet_id": "copy-sheet-id", "tab": "2026"},
}
RUN = CompareRun(month="2026-01", specs=[], csv_folder="csv-folder")
SETTINGS = Settings(database_url="postgresql://synthetic/db")


class _FakePool:
    """An async pool fake that records open and close and yields a dummy connection."""

    def __init__(self) -> None:
        self.opened = False
        self.closed = False

    async def open(self, *, wait: bool = False) -> None:
        """Mark the pool open."""
        self.opened = wait

    async def close(self) -> None:
        """Mark the pool closed."""
        self.closed = True

    @asynccontextmanager
    async def connection(self) -> AsyncIterator[object]:
        """Yield a dummy connection."""
        yield object()


def _erp() -> ErpConfig:
    return ErpConfig.model_validate({"enabled": ["admin"], "modules": {"expenses": SECTION}})


def _opener() -> Any:
    @asynccontextmanager
    async def open_seams(*_: object) -> AsyncIterator[tuple[object, object]]:
        yield object(), object()

    return open_seams


def _fake_pool(monkeypatch: pytest.MonkeyPatch) -> _FakePool:
    pool = _FakePool()
    monkeypatch.setattr(expenses_load, "create_pool", lambda _url: pool)
    return pool


async def test_compare_command_existing_csv_returns_1_and_shows_message(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """R-9.16: CsvExists returns 1 and shows its message."""
    _fake_pool(monkeypatch)

    async def fake_run(*_: object) -> dict[str, int]:
        raise CsvExists("reconcile_compare_2026-01.csv already exists in that folder; remove it first")

    monkeypatch.setattr(expenses_load, "run_compare", fake_run)
    shown: list[str] = []

    code = await run_compare_command(
        SETTINGS,
        cast("Config", None),  # only the opener reads it
        _erp(),
        RUN,
        opener=_opener(),
        show=shown.append,
    )

    assert code == 1
    assert shown == ["reconcile_compare_2026-01.csv already exists in that folder; remove it first"]


@pytest.mark.parametrize(
    ("error", "kind"),
    [
        (StorageUnavailable("secret detail"), "StorageUnavailable"),
        (GoogleError(500), "GoogleError"),
    ],
)
async def test_compare_command_google_failure_returns_1_and_shows_only_class_name(
    monkeypatch: pytest.MonkeyPatch, error: Exception, kind: str
) -> None:
    """R-9.16: a Google failure returns 1 and shows only the error's class name."""
    pool = _fake_pool(monkeypatch)

    async def fake_run(*_: object) -> dict[str, int]:
        raise error

    monkeypatch.setattr(expenses_load, "run_compare", fake_run)
    shown: list[str] = []

    code = await run_compare_command(
        SETTINGS,
        cast("Config", None),  # only the opener reads it
        _erp(),
        RUN,
        opener=_opener(),
        show=shown.append,
    )

    assert code == 1
    assert shown == [f"reconcile-compare: the comparison could not run ({kind})"]
    assert pool.closed is True


async def test_compare_command_success_returns_0_and_shows_one_line_per_kind(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """R-9.16: a successful run returns 0 and shows one line per finding kind."""
    pool = _fake_pool(monkeypatch)
    counts = {
        "only_sheet": 2,
        "only_db": 1,
        "amount": 0,
        "orphan_file": 0,
        "orphan_row": 3,
    }

    async def fake_run(*_: object) -> dict[str, int]:
        return counts

    monkeypatch.setattr(expenses_load, "run_compare", fake_run)
    shown: list[str] = []

    code = await run_compare_command(
        SETTINGS,
        cast("Config", None),  # only the opener reads it
        _erp(),
        RUN,
        opener=_opener(),
        show=shown.append,
    )

    assert code == 0
    assert shown == [f"{kind}: {count}" for kind, count in counts.items()]
    assert pool.closed is True


async def test_compare_command_without_database_url_raises_value_error() -> None:
    """R-9.16: without DATABASE_URL the command raises ValueError before creating a pool."""
    with pytest.raises(ValueError, match="DATABASE_URL"):
        await run_compare_command(
            Settings(),
            cast("Config", None),  # only the opener reads it
            _erp(),
            RUN,
            opener=_opener(),
            show=lambda _line: None,
        )
