"""H-1221: the ``reconcile-history`` CLI: dry run, apply, report and transaction."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

import invoicebot.cli as cli
from invoicebot.ops.reconcile_history import (
    DUPLICATE_NUMBER,
    Conflict,
    Counts,
    HistoricRow,
    HistoryPlan,
    QuoteRecord,
    ShipmentRecord,
    render_report,
)
from invoicebot.ops.reconcile_inventory import COMPANY_FOLDER, EXPORTACIONES_FOLDER
from invoicebot.settings import Settings

REPO_ROOT = Path(__file__).resolve().parents[2]
EXAMPLE_CONFIG = REPO_ROOT / "config" / "example.yaml"
FOLDER_PATH = f"{COMPANY_FOLDER}/{EXPORTACIONES_FOLDER}/2026/Cliente A"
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
    events: list[tuple[str, bool | None]]
    committed: bool = False
    rolled_back: bool = False

    async def commit(self) -> None:
        self.events.append(("commit", None))
        self.committed = True

    async def rollback(self) -> None:
        self.events.append(("rollback", None))
        self.rolled_back = True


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


def _use(
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[_Pool, list[tuple[str, bool | None]]]:
    pool = _Pool()
    rows = [
        HistoricRow(
            drive_id="synthetic-drive-id",
            folder_path=FOLDER_PATH,
            name=FILE_NAME,
            modified_at=datetime(2026, 2, 1, 12, tzinfo=UTC),
            historic=True,
        )
    ]

    async def fake_load_rows(conn: object) -> list[HistoricRow]:
        pool.events.append(("load", None))
        return rows

    def fake_plan_history(loaded: list[HistoricRow]) -> HistoryPlan:
        assert loaded == rows
        pool.events.append(("plan", None))
        return PLAN

    async def fake_apply_plan(conn: object, plan: HistoryPlan) -> None:
        assert plan == PLAN
        pool.events.append(("apply", None))

    async def fake_count_existing(conn: object, plan: HistoryPlan) -> Counts:
        pool.events.append(("count", None))
        return EXISTING

    monkeypatch.setattr(cli, "create_pool", lambda url: pool)
    monkeypatch.setattr(cli, "load_rows", fake_load_rows)
    monkeypatch.setattr(cli, "plan_history", fake_plan_history)
    monkeypatch.setattr(cli, "apply_plan", fake_apply_plan)
    monkeypatch.setattr(cli, "count_existing", fake_count_existing)
    return pool, pool.events


def test_reconcile_history_without_apply_is_a_dry_run(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """H-1221: without --apply it reads once, never applies, rolls back and heads the report as a dry run."""
    pool, events = _use(monkeypatch)
    settings = Settings(database_url="postgresql://synthetic/db", config_path=EXAMPLE_CONFIG)

    code = cli.main(["reconcile-history"], settings=settings)

    assert code == 0
    assert events == [
        ("load", None),
        ("plan", None),
        ("count", None),
        ("rollback", None),
    ]
    assert pool.opened
    assert pool.closed
    assert not pool.conn.committed
    assert pool.conn.rolled_back
    lines = capsys.readouterr().out.splitlines()
    assert lines == ["dry run, nothing written", *REPORT.splitlines()]


def test_reconcile_history_apply_reports_what_existed_and_commits(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """H-1221: --apply loads once, counts before inserting, applies and commits in the same transaction."""
    pool, events = _use(monkeypatch)
    settings = Settings(database_url="postgresql://synthetic/db", config_path=EXAMPLE_CONFIG)

    code = cli.main(["reconcile-history", "--apply"], settings=settings)

    assert code == 0
    assert events == [
        ("load", None),
        ("plan", None),
        ("count", None),
        ("apply", None),
        ("commit", None),
    ]
    assert pool.conn.committed
    assert not pool.conn.rolled_back
    lines = capsys.readouterr().out.splitlines()
    assert lines == ["applied", *REPORT.splitlines()]


def test_reconcile_history_requires_database_url(capsys: pytest.CaptureFixture[str]) -> None:
    """H-1221: without DATABASE_URL the command exits 2 before opening a connection."""
    with pytest.raises(SystemExit) as exited:
        cli.main(["reconcile-history"], settings=Settings(config_path=EXAMPLE_CONFIG))

    assert exited.value.code == 2
    assert "DATABASE_URL must be set to import the history" in capsys.readouterr().err
