"""R-G8: ``invoicebot expenses-month-move`` refuses to run when it is not configured, and needs a number."""

from __future__ import annotations

from pathlib import Path

import pytest

from invoicebot.cli import main
from invoicebot.settings import Settings

ROOT = Path(__file__).resolve().parents[2]


def test_month_move_without_an_expenses_section_exits_2(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """R-G8: with no ``modules.expenses`` nothing is read or moved."""
    config = tmp_path / "config.yaml"
    config.write_text((ROOT / "config" / "example.yaml").read_text())
    (tmp_path / "erp.yaml").write_text("enabled: [admin]\n")

    with pytest.raises(SystemExit) as exited:
        main(["expenses-month-move", "G-2026-12-02"], settings=Settings(config_path=config))

    assert exited.value.code == 2
    assert "erp.yaml cannot be read for the move (ValueError)" in capsys.readouterr().err


def test_month_move_needs_at_least_one_number(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """R-G8: no number, no move."""
    config = tmp_path / "config.yaml"
    config.write_text((ROOT / "config" / "example.yaml").read_text())

    with pytest.raises(SystemExit) as exited:
        main(["expenses-month-move"], settings=Settings(config_path=config))

    assert exited.value.code == 2
    assert "NUMBER" in capsys.readouterr().err


def test_month_renumber_without_an_expenses_section_exits_2(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """R-G8: with no ``modules.expenses`` nothing is read or renumbered."""
    config = tmp_path / "config.yaml"
    config.write_text((ROOT / "config" / "example.yaml").read_text())
    (tmp_path / "erp.yaml").write_text("enabled: [admin]\n")

    with pytest.raises(SystemExit) as exited:
        main(["expenses-month-renumber", "2026-12"], settings=Settings(config_path=config))

    assert exited.value.code == 2
    assert "erp.yaml cannot be read for the renumber (ValueError)" in capsys.readouterr().err


def test_month_renumber_needs_a_month(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """R-G8: no month, no renumber."""
    config = tmp_path / "config.yaml"
    config.write_text((ROOT / "config" / "example.yaml").read_text())

    with pytest.raises(SystemExit) as exited:
        main(["expenses-month-renumber"], settings=Settings(config_path=config))

    assert exited.value.code == 2
    assert "YYYY-MM" in capsys.readouterr().err
