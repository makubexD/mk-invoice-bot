"""R-G36: ``invoicebot expenses-book-load`` refuses to run when it is not configured."""

from __future__ import annotations

from pathlib import Path

import pytest

from invoicebot.cli import main
from invoicebot.settings import Settings

ROOT = Path(__file__).resolve().parents[2]


def test_expenses_book_load_without_an_expenses_section_exits_2(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """R-G36: with no ``modules.expenses`` nothing is read."""
    config = tmp_path / "config.yaml"
    config.write_text((ROOT / "config" / "example.yaml").read_text())
    (tmp_path / "erp.yaml").write_text("enabled: [admin]\n")

    with pytest.raises(SystemExit) as exited:
        main(["expenses-book-load", "--dry-run"], settings=Settings(config_path=config))

    assert exited.value.code == 2
    assert "erp.yaml cannot be read for the load (ValueError)" in capsys.readouterr().err
