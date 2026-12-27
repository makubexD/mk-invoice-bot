"""The drift check names what a live config folder lacks and never prints a value (spec 03 §15)."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType

import pytest

SCRIPT = Path(__file__).parents[2] / "scripts" / "check_config_drift.py"
SOL = "login:\n  url: https://sol.invalid\n  user: u\n"


def _script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("check_config_drift", SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _write(folder: Path, name: str, text: str) -> None:
    path = folder / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _check(tmp_path: Path, live: dict[str, str]) -> int:
    """Run the check of a repo holding the SOL site file against ``live``."""
    repo = tmp_path / "repo"
    _write(repo, "sunat_sol.yaml", SOL)
    _write(repo, "stores/shop.yaml", "ruc: x\n")  # cards are not compared (D258)
    _write(tmp_path / "live", "config.yaml", "{}\n")
    for name, text in live.items():
        _write(tmp_path / "live", name, text)
    script = _script()
    script.REPO_CONFIG = repo
    return int(script.main([str(tmp_path / "live" / "config.yaml")]))


def test_live_with_every_repo_key_is_ok(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Spec 03 §15: other values and extra live keys are the owner's edits, not drift."""
    code = _check(
        tmp_path,
        {
            "sunat_sol.yaml": "login:\n  url: https://other.invalid\n  user: v\n  note: mine\n",
            "stores/extra.yaml": "ruc: x\n",
        },
    )

    assert code == 0
    assert capsys.readouterr().out == "ok\n"


def test_missing_file_and_key_are_named_without_values(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Spec 03 §15: a missing file and a missing nested key are listed by name only."""
    assert _check(tmp_path, {}) == 1
    assert capsys.readouterr().out == "sunat_sol.yaml: file missing\n"

    code = _check(tmp_path, {"sunat_sol.yaml": "login:\n  url: https://live.invalid\n"})

    assert code == 1
    assert capsys.readouterr().out == "sunat_sol.yaml: login.user\n"


def test_unreadable_live_file_is_named_without_its_text(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Spec 03 §15: a parse error would quote the file, so only its class is printed."""
    code = _check(tmp_path, {"sunat_sol.yaml": "login: [private-value\n"})

    out = capsys.readouterr().out
    assert code == 1
    assert "sunat_sol.yaml: cannot be read (ParserError)" in out
    assert "private-value" not in out


def test_a_config_path_that_is_no_file_is_an_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Spec 03 §15: a mistyped path does not list every repo file as missing."""
    code = _script().main([str(tmp_path / "config.yaml")])

    captured = capsys.readouterr()
    assert code == 1
    assert captured.out == ""
    assert "is not a file" in captured.err


def test_a_tagged_value_that_fails_to_load_is_not_printed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Spec 03 §15: PyYAML's plain ValueError quotes the value, so it is caught too."""
    code = _check(tmp_path, {"sunat_sol.yaml": "login: !!int private-value\n"})

    captured = capsys.readouterr()
    assert code == 1
    assert "sunat_sol.yaml: cannot be read (ValueError)" in captured.out
    assert "private-value" not in captured.out + captured.err


@pytest.mark.parametrize(
    ("live", "missing"),
    [("", ["login"]), ("login:\n", ["login.url", "login.user"])],
    ids=["empty file", "null where the repo has a mapping"],
)
def test_a_live_value_that_is_no_mapping_lists_the_repo_keys(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], live: str, missing: list[str]
) -> None:
    """Spec 03 §15: what is not there under an empty or null value is listed."""
    _check(tmp_path, {"sunat_sol.yaml": live})

    assert capsys.readouterr().out.splitlines() == [f"sunat_sol.yaml: {key}" for key in missing]
