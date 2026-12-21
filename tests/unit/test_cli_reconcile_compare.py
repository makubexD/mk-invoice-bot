"""R-9.16: the ``reconcile-compare`` CLI: arguments, settings and wiring."""

from __future__ import annotations

import argparse
from pathlib import Path

import pytest

import invoicebot.cli as cli
from invoicebot.config.models import Config
from invoicebot.expenses_load import CompareRun
from invoicebot.kernel.config import ErpConfig
from invoicebot.modules.expenses.reconcile_compare import SheetSpec
from invoicebot.settings import Settings

REPO_ROOT = Path(__file__).resolve().parents[2]
EXAMPLE_CONFIG = REPO_ROOT / "config" / "example.yaml"
SHEET_ID = "synthetic-spreadsheet-id"
FOLDER_ID = "synthetic-csv-folder-id"
MONTH = "2026-01"


@pytest.mark.parametrize(
    "sheet",
    [
        f"{SHEET_ID}Gastos7",
        "short:Gastos:7",
        f"{SHEET_ID}::7",
        f"{SHEET_ID}:Gastos:seven",
    ],
    ids=["no colon", "not a Drive id", "empty tab", "non-numeric first row"],
)
def test_reconcile_compare_refuses_a_malformed_sheet(sheet: str, capsys: pytest.CaptureFixture[str]) -> None:
    """R-9.16: a malformed --sheet exits 2 before any request."""
    with pytest.raises(SystemExit) as exited:
        cli.main(
            [
                "reconcile-compare",
                "--month",
                MONTH,
                "--sheet",
                sheet,
                "--csv-folder",
                FOLDER_ID,
            ],
            settings=Settings(config_path=EXAMPLE_CONFIG),
        )

    assert exited.value.code == 2
    assert "--sheet must be SPREADSHEET_ID:TAB:FIRST_ROW" in capsys.readouterr().err


def test_reconcile_compare_refuses_a_malformed_csv_folder(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """R-9.16: a malformed --csv-folder exits 2 before any request."""
    with pytest.raises(SystemExit) as exited:
        cli.main(
            [
                "reconcile-compare",
                "--month",
                MONTH,
                "--sheet",
                f"{SHEET_ID}:Gastos:7",
                "--csv-folder",
                "bad value!",
            ],
            settings=Settings(config_path=EXAMPLE_CONFIG),
        )

    assert exited.value.code == 2
    err = capsys.readouterr().err
    assert "--csv-folder must be a Drive folder id" in err
    assert "bad value!" not in err


def test_reconcile_compare_requires_database_url(capsys: pytest.CaptureFixture[str]) -> None:
    """R-9.16: without DATABASE_URL the comparison exits 2 before any request."""
    with pytest.raises(SystemExit) as exited:
        cli.main(
            [
                "reconcile-compare",
                "--month",
                MONTH,
                "--sheet",
                f"{SHEET_ID}:Gastos:7",
                "--csv-folder",
                FOLDER_ID,
            ],
            settings=Settings(config_path=EXAMPLE_CONFIG),
        )

    assert exited.value.code == 2
    assert "DATABASE_URL must be set for the comparison" in capsys.readouterr().err


def test_reconcile_compare_passes_parsed_sheets_to_the_run(monkeypatch: pytest.MonkeyPatch) -> None:
    """R-9.16: a valid run passes the month, parsed SheetSpecs and csv folder and returns its code."""
    recorded: list[CompareRun] = []

    async def fake_run(
        settings: Settings,
        cfg: Config,
        erp: ErpConfig,
        run: CompareRun,
        *,
        opener: object,
        show: object,
    ) -> int:
        recorded.append(run)
        return 0

    monkeypatch.setattr(cli, "_erp_in_use", lambda settings: ErpConfig())
    monkeypatch.setattr(cli, "run_compare_command", fake_run)
    settings = Settings(database_url="postgresql://synthetic/db", config_path=EXAMPLE_CONFIG)

    code = cli.main(
        [
            "reconcile-compare",
            "--month",
            MONTH,
            "--sheet",
            f"{SHEET_ID}:Gastos:7",
            "--sheet",
            f"{SHEET_ID}:Movimientos RK:7",
            "--csv-folder",
            FOLDER_ID,
        ],
        settings=settings,
    )

    assert code == 0
    assert len(recorded) == 1
    run = recorded[0]
    assert run.month == MONTH
    assert run.csv_folder == FOLDER_ID
    assert list(run.specs) == [
        SheetSpec(SHEET_ID, "Gastos", 7),
        SheetSpec(SHEET_ID, "Movimientos RK", 7),
    ]


def test_reconcile_compare_sheet_spec_keeps_a_tab_with_a_colon() -> None:
    """R-9.16: only the last colon separates the first row, so tab A:B stays intact."""
    parser = argparse.ArgumentParser(prog="invoicebot")

    spec = cli._sheet_spec(parser, f"{SHEET_ID}:A:B:9")

    assert spec == SheetSpec(SHEET_ID, "A:B", 9)
    assert isinstance(spec.first_row, int)
