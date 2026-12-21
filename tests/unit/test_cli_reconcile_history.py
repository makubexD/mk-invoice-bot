"""H-1221: the ``reconcile-history`` CLI: dry run, apply, report and transaction."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import pytest

import invoicebot.cli as cli
from invoicebot.ops.reconcile_history import (
    DUPLICATE_NUMBER,
    Conflict,
    Counts,
    HistoryPlan,
    QuoteRecord,
    ShipmentRecord,
    render_report,
)
from invoicebot.settings import Settings

REPO_ROOT = Path(__file__).resolve().parents[2]
EXAMPLE_CONFIG = REPO_ROOT / "config" / "example.yaml"
FOLDER_PATH = "Exportaciones/2026/Cliente A"
FILE_NAME = "Prof 7.pdf"
DAY = date(2026, 2, 1)
PLAN = HistoryPlan(
    quotes=(
        QuoteRecord(
            number="Prof7",
            source_drive_id="synthetic-drive-id",
            folder_path=FOLDER_PATH,
            file_name=FILE_NAME,
            document_date=DAY,
        ),
    ),
    shipments=(
        ShipmentRecord(
            source_folder=FOLDER_PATH,
            year="2026",
            file_count=1,
            first_date=DAY,
            last_date=DAY,
        ),
    ),
    conflicts=(Conflict(drive_id="synthetic-drive-id", reason=DUPLICATE_NUMBER),),
)
EXISTING = Counts(quotes=1, shipments=0)
REPORT = render_report(PLAN, EXISTING)


@dataclass
class _Conn:
    committed: bool = False
    rolled_back: bool = False

    async def commit(self) -> None:
        self.committed = True

    async def rollback(self) -> None:
        self.rolled_back = True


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


def _use(
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[_Pool, list[bool], list[tuple[str, bool | None]]]:
    pool = _Pool()
    calls: list[bool] = []
    events: list[tuple[str, bool | None]] = []

    async def fake_run_history(conn: object, *, apply: bool) -> HistoryPlan:
        calls.append(apply)
        events.append(("run_history", apply))
        return PLAN

    async def fake_count_existing(conn: object, plan: HistoryPlan) -> Counts:
        events.append(("count_existing", None))
        return EXISTING

    monkeypatch.setattr(cli, "create_pool", lambda url: pool)
    monkeypatch.setattr(cli, "run_history", fake_run_history)
    monkeypatch.setattr(cli, "count_existing", fake_count_existing)
    return pool, calls, events


def test_reconcile_history_without_apply_is_a_dry_run(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """H-1221: without --apply it plans with apply=False, rolls back and heads the report as a dry run."""
    pool, calls, _ = _use(monkeypatch)
    settings = Settings(database_url="postgresql://synthetic/db", config_path=EXAMPLE_CONFIG)

    code = cli.main(["reconcile-history"], settings=settings)

    assert code == 0
    assert calls == [False]
    assert pool.opened
    assert pool.closed
    assert not pool.conn.committed
    assert pool.conn.rolled_back
    lines = capsys.readouterr().out.splitlines()
    assert lines == ["dry run, nothing written", *REPORT.splitlines()]


def test_reconcile_history_apply_reports_what_existed_and_commits(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """H-1221: --apply counts before inserting, applies once and commits in the same transaction."""
    pool, calls, events = _use(monkeypatch)
    settings = Settings(database_url="postgresql://synthetic/db", config_path=EXAMPLE_CONFIG)

    code = cli.main(["reconcile-history", "--apply"], settings=settings)

    assert code == 0
    assert calls == [False, True]
    assert events == [
        ("run_history", False),
        ("count_existing", None),
        ("run_history", True),
    ]
    assert pool.conn.committed
    assert not pool.conn.rolled_back
    lines = capsys.readouterr().out.splitlines()
    assert lines == ["applied", *REPORT.splitlines()]


def test_reconcile_history_report_holds_no_path_or_file_name(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """H-1221: the printed report has counts only, never an inventory path or file name."""
    _use(monkeypatch)
    settings = Settings(database_url="postgresql://synthetic/db", config_path=EXAMPLE_CONFIG)

    cli.main(["reconcile-history"], settings=settings)

    out = capsys.readouterr().out
    assert "quotes: 1" in out
    assert "shipments: 1" in out
    assert "quotes already exist: 1" in out
    assert FOLDER_PATH not in out
    assert "Cliente A" not in out
    assert FILE_NAME not in out


def test_reconcile_history_requires_database_url(capsys: pytest.CaptureFixture[str]) -> None:
    """H-1221: without DATABASE_URL the command exits 2 before opening a connection."""
    with pytest.raises(SystemExit) as exited:
        cli.main(["reconcile-history"], settings=Settings(config_path=EXAMPLE_CONFIG))

    assert exited.value.code == 2
    assert "DATABASE_URL must be set to import the history" in capsys.readouterr().err
