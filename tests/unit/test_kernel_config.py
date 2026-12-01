"""Tests for the ERP module config file and ``check_erp_config.py`` (R-K17)."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType

import pytest
from pydantic import ValidationError

from invoicebot.kernel.config import load_erp_config

ROOT = Path(__file__).resolve().parents[2]
EXAMPLE_DIR = ROOT / "config"
SCRIPT = ROOT / "scripts" / "check_erp_config.py"


def _load_script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("check_erp_config", SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


check_erp_config = _load_script()


def test_missing_file_gives_defaults(tmp_path: Path) -> None:
    """R-K17: a missing erp.yaml enables no module."""
    cfg = load_erp_config(tmp_path)
    assert cfg.enabled == ()
    assert cfg.focus_timeout_minutes == 120


def test_example_enables_admin(tmp_path: Path) -> None:
    """R-K17: the example file enables the admin module."""
    (tmp_path / "erp.yaml").write_text((EXAMPLE_DIR / "erp.example.yaml").read_text(encoding="utf-8"))
    assert load_erp_config(tmp_path).enabled == ("admin",)


def test_zero_timeout_is_invalid(tmp_path: Path) -> None:
    """R-K17: focus_timeout_minutes below 1 fails validation."""
    (tmp_path / "erp.yaml").write_text("focus_timeout_minutes: 0\n")
    with pytest.raises(ValidationError):
        load_erp_config(tmp_path)


def test_unknown_key_is_invalid(tmp_path: Path) -> None:
    """R-K17: an unknown key fails validation."""
    (tmp_path / "erp.yaml").write_text("bogus: 1\n")
    with pytest.raises(ValidationError):
        load_erp_config(tmp_path)


def test_script_accepts_the_example(capsys: pytest.CaptureFixture[str]) -> None:
    """R-K17: the check script exits 0 on the example file."""
    assert check_erp_config.main([str(EXAMPLE_DIR / "erp.example.yaml")]) == 0
    assert capsys.readouterr().out.strip() == "ok"


def test_script_rejects_a_bad_file(tmp_path: Path) -> None:
    """R-K17: the check script exits 1 on an invalid file."""
    bad = tmp_path / "erp.yaml"
    bad.write_text("focus_timeout_minutes: -5\n")
    assert check_erp_config.main([str(bad)]) == 1
