"""R-9.16: the `reconcile-month-done` CLI: month and URL checks, output and exit code (brief H-1222)."""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import psycopg
import pytest

import invoicebot.cli as cli
from invoicebot.kernel.config import ErpConfig
from invoicebot.ops.reconcile_month_done import Check, MonthDone
from invoicebot.settings import Settings

REPO_ROOT = Path(__file__).resolve().parents[2]
EXAMPLE_CONFIG = REPO_ROOT / "config" / "example.yaml"
MONTH = "2026-01"
ERP: dict[str, Any] = {
    "modules": {
        "bank": {
            "statements_folder_id": "synthetic-eecc-folder",
            "accounts": [
                {
                    "code": "BANCO-A",
                    "name": "Banco Uno",
                    "currency": "PEN",
                    "last4": "1234",
                    "bank_folder": "Banco A",
                    "currency_folder": "Soles",
                    "first_month": "2025-12",
                    "sheet_code": "banco a",
                },
                {
                    "code": "BANCO-B",
                    "name": "Banco Dos",
                    "currency": "USD",
                    "last4": "5678",
                    "bank_folder": "Banco B",
                    "currency_folder": "Dólares",
                    "first_month": "2026-01",
                    "sheet_code": "banco b",
                    "active": False,
                },
            ],
        }
    }
}
ACCOUNT_FIRSTS = {"BANCO-A": (2025, 12)}
ALL_PASS = MonthDone(
    open_lines=Check("open_lines", 0),
    without_document=Check("without_document", 0),
    totals=Check("totals", 0),
    compare_findings=Check("compare_findings", 0),
)
ONE_FAIL = MonthDone(
    open_lines=Check("open_lines", 3),
    without_document=Check("without_document", 0),
    totals=Check("totals", 0),
    compare_findings=Check("compare_findings", 0),
)


@dataclass
class _Conn:
    events: list[tuple[str, bool | None]]
    committed: bool = False
    rolled_back: bool = False

    async def commit(self) -> None:
        self.events.append(("commit", None))
        self.committed = True

    async def rollback(self) -> None:
        self.events.append(("rollback", None))
        self.rolled_back = True

    async def set_read_only(self, value: bool) -> None:
        self.events.append(("set_read_only", value))


class _Pool:
    def __init__(self) -> None:
        self.events: list[tuple[str, bool | None]] = []
        self.conn = _Conn(events=self.events)
        self.opened = False
        self.closed = False

    async def open(self, wait: bool) -> None:
        self.opened = True

    async def close(self) -> None:
        self.closed = True

    @asynccontextmanager
    async def connection(self) -> AsyncIterator[_Conn]:
        yield self.conn


def _use(monkeypatch: pytest.MonkeyPatch, done: MonthDone) -> _Pool:
    pool = _Pool()
    erp = ErpConfig.model_validate(ERP)

    async def fake_month_done(
        conn: object,
        month: str,
        *,
        open_answers: tuple[str, ...],
        account_firsts: Mapping[str, tuple[int, int]],
        pending_mark: object,
        photo_label: object,
    ) -> MonthDone:
        assert conn is pool.conn
        assert month == MONTH
        assert open_answers == ("later", "expense", "sale", "gone")
        assert account_firsts == ACCOUNT_FIRSTS
        pool.events.append(("month_done", None))
        return done

    monkeypatch.setattr(cli, "_erp_in_use", lambda settings: erp)
    monkeypatch.setattr(cli, "create_pool", lambda url: pool)
    monkeypatch.setattr(cli, "month_done", fake_month_done)
    return pool


def test_reconcile_month_done_bad_month_exits_2(capsys: pytest.CaptureFixture[str]) -> None:
    """R-9.16: a --month that is not YYYY-MM exits 2 before touching the database."""
    settings = Settings(database_url="postgresql://synthetic/db", config_path=EXAMPLE_CONFIG)

    with pytest.raises(SystemExit) as exited:
        cli.main(["reconcile-month-done", "--month", "2026-13"], settings=settings)

    assert exited.value.code == 2
    assert "--month must be a month (YYYY-MM)" in capsys.readouterr().err


def test_reconcile_month_done_requires_database_url(capsys: pytest.CaptureFixture[str]) -> None:
    """R-9.16: without DATABASE_URL the command exits 2 before opening a connection."""
    with pytest.raises(SystemExit) as exited:
        cli.main(["reconcile-month-done", "--month", MONTH], settings=Settings(config_path=EXAMPLE_CONFIG))

    assert exited.value.code == 2
    assert "DATABASE_URL must be set for the month check" in capsys.readouterr().err


def test_reconcile_month_done_unreadable_erp_exits_2(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """R-9.16: an erp.yaml without modules.bank exits 2 before opening a connection."""
    monkeypatch.setattr(cli, "_erp_in_use", lambda settings: ErpConfig())
    settings = Settings(database_url="postgresql://synthetic/db", config_path=EXAMPLE_CONFIG)

    with pytest.raises(SystemExit) as exited:
        cli.main(["reconcile-month-done", "--month", MONTH], settings=settings)

    assert exited.value.code == 2
    assert "erp.yaml cannot be read for the month check (ValueError)" in capsys.readouterr().err


def test_reconcile_month_done_all_pass_returns_0_and_prints_four_lines(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """R-9.16: with all four checks at 0 it rolls back, shows four pass lines and returns 0."""
    pool = _use(monkeypatch, ALL_PASS)
    settings = Settings(database_url="postgresql://synthetic/db", config_path=EXAMPLE_CONFIG)

    code = cli.main(["reconcile-month-done", "--month", MONTH], settings=settings)

    assert code == 0
    assert pool.events == [("set_read_only", True), ("month_done", None), ("rollback", None)]
    assert pool.opened
    assert pool.closed
    assert not pool.conn.committed
    assert pool.conn.rolled_back
    lines = capsys.readouterr().out.splitlines()
    assert lines == [
        "open_lines: pass (0)",
        "without_document: pass (0)",
        "totals: pass (0)",
        "compare_findings: pass (0)",
        "wrong_month: pass (0)",
        "number_gaps: pass (0)",
        "outdated_names: pass (0)",
    ]


def test_reconcile_month_done_one_fail_returns_1(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """R-9.16: with one failing check it rolls back, prints the fail count and returns 1."""
    pool = _use(monkeypatch, ONE_FAIL)
    settings = Settings(database_url="postgresql://synthetic/db", config_path=EXAMPLE_CONFIG)

    code = cli.main(["reconcile-month-done", "--month", MONTH], settings=settings)

    assert code == 1
    assert pool.events == [("set_read_only", True), ("month_done", None), ("rollback", None)]
    assert not pool.conn.committed
    assert pool.conn.rolled_back
    lines = capsys.readouterr().out.splitlines()
    assert lines == [
        "open_lines: fail (3)",
        "without_document: pass (0)",
        "totals: pass (0)",
        "compare_findings: pass (0)",
        "wrong_month: pass (0)",
        "number_gaps: pass (0)",
        "outdated_names: pass (0)",
    ]


def test_reconcile_month_done_database_error_exits_2(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """R-9.16: an unreadable database exits 2, not 1, so it is not read as 'month not done'."""
    pool = _use(monkeypatch, ALL_PASS)

    async def failing_open(wait: bool) -> None:
        raise psycopg.OperationalError("synthetic")

    monkeypatch.setattr(pool, "open", failing_open)
    settings = Settings(database_url="postgresql://synthetic/db", config_path=EXAMPLE_CONFIG)

    with pytest.raises(SystemExit) as exited:
        cli.main(["reconcile-month-done", "--month", MONTH], settings=settings)

    assert exited.value.code == 2
    assert "could not read the database (OperationalError)" in capsys.readouterr().err
