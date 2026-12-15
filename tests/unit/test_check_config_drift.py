"""The drift check names what a live config folder lacks and never prints a value (spec 03 §15)."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType

import pytest

SCRIPT = Path(__file__).parents[2] / "scripts" / "check_config_drift.py"
PORTAL = "url: https://repo.invalid\ncaptcha:\n  kind: image\n  life_s: 90\n"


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
    """Run the check of a repo holding one portal and the SOL site against ``live``."""
    repo = tmp_path / "repo"
    _write(repo, "portals/shop.yaml", PORTAL)
    _write(repo, "sunat_sol.yaml", "login:\n  url: https://sol.invalid\n")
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
            "portals/shop.yaml": PORTAL.replace("90", "30") + "note: mine\n",
            "sunat_sol.yaml": "login:\n  url: https://other.invalid\n",
            "portals/extra.yaml": "url: https://extra.invalid\n",
        },
    )

    assert code == 0
    assert capsys.readouterr().out == "ok\n"


def test_missing_file_and_key_are_named_without_values(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Spec 03 §15: a missing file and a missing nested key are listed by name only."""
    code = _check(tmp_path, {"portals/shop.yaml": "url: https://live.invalid\ncaptcha:\n  kind: image\n"})

    assert code == 1
    assert capsys.readouterr().out == "portals/shop.yaml: captcha.life_s\nsunat_sol.yaml: file missing\n"


def test_unreadable_live_file_is_named_without_its_text(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Spec 03 §15: a parse error would quote the file, so only its class is printed."""
    code = _check(tmp_path, {"portals/shop.yaml": "url: [private-value\n", "sunat_sol.yaml": "login: {}\n"})

    out = capsys.readouterr().out
    assert code == 1
    assert "portals/shop.yaml: cannot be read (ParserError)" in out
    assert "sunat_sol.yaml: login.url" in out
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
    code = _check(tmp_path, {"portals/shop.yaml": "url: !!int private-value\n", "sunat_sol.yaml": PORTAL})

    captured = capsys.readouterr()
    assert code == 1
    assert "portals/shop.yaml: cannot be read (ValueError)" in captured.out
    assert "private-value" not in captured.out + captured.err


@pytest.mark.parametrize(
    ("live", "missing"),
    [("", ["url", "captcha"]), ("url: x\ncaptcha:\n", ["captcha.kind", "captcha.life_s"])],
    ids=["empty file", "null where the repo has a mapping"],
)
def test_a_live_value_that_is_no_mapping_lists_the_repo_keys(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], live: str, missing: list[str]
) -> None:
    """Spec 03 §15: what is not there under an empty or null value is listed."""
    _check(tmp_path, {"portals/shop.yaml": live, "sunat_sol.yaml": "login:\n  url: y\n"})

    assert capsys.readouterr().out.splitlines() == [f"portals/shop.yaml: {key}" for key in missing]
