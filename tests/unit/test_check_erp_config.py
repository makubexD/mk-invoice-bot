"""The config check names every module that would stay off (admin spec R-A29)."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType

import pytest

SCRIPT = Path(__file__).parents[2] / "scripts" / "check_erp_config.py"


@pytest.fixture(autouse=True)
def _no_database(monkeypatch: pytest.MonkeyPatch) -> None:
    """These tests judge the file alone, whatever the shell exports."""
    monkeypatch.delenv("DATABASE_URL", raising=False)


def _script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("check_erp_config", SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _check(tmp_path: Path, capsys: pytest.CaptureFixture[str], text: str) -> tuple[int, list[str]]:
    path = tmp_path / "erp.yaml"
    path.write_text(text, encoding="utf-8")
    code = int(_script().main([str(path)]))
    return code, capsys.readouterr().out.splitlines()


@pytest.mark.parametrize("name", ["receipts", "sales", "purchases", "exports", "results"])
def test_check_enabled_module_that_cannot_start_is_named(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], name: str
) -> None:
    """R-A29 ``ok`` means every enabled module would start."""
    code, lines = _check(tmp_path, capsys, f"enabled: [admin, {name}]\n")

    assert code == 1
    assert [line.split(":")[0] for line in lines] == [f"modules.{name}"]


def test_check_several_problems_prints_each(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """R-A29 one run says everything that is wrong."""
    code, lines = _check(tmp_path, capsys, "enabled: [receipts, results, nope]\n")

    assert code == 1
    assert lines[0] == "enabled: there is no module 'nope'"
    assert {line.split(":")[0] for line in lines[1:]} == {"modules.receipts", "modules.results"}
    assert "modules.receipts: needs expenses" in lines


def test_check_pasted_link_names_the_key(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """R-A29 a bad shared key is reported although /admin would still start."""
    code, lines = _check(tmp_path, capsys, "enabled: [admin]\noperations_folder_id: https://x\n")

    assert code == 1
    assert any("operations_folder_id" in line for line in lines)


def test_check_unreadable_database_fails_without_naming_it(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """R-A29, E-D520 a database that cannot be read is a problem, and its address stays private."""
    path = tmp_path / "erp.yaml"
    path.write_text("enabled: [admin]\n", encoding="utf-8")
    monkeypatch.setenv("DATABASE_URL", "postgresql://someone@127.0.0.1:1/nothing")

    assert _script().main([str(path)]) == 1
    said = capsys.readouterr()
    assert said.out == "database: what /admin stored could not be read (OperationalError)\n"
    assert "127.0.0.1" not in said.err + caplog.text
    assert "someone" not in said.err + caplog.text


def test_check_a_bad_send_address_is_refused_by_key_without_its_value(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Q38: a bad ``mail.send_only_to`` address fails the check, names the key and never echoes the value."""
    text = (
        "mail:\n  account: company\n  send_enabled: true\n"
        "  send_only_to: [cliente@example.com, not-an-address]\n"
    )

    code, lines = _check(tmp_path, capsys, text)

    assert code == 1
    assert [line.split(":")[0] for line in lines] == ["mail.send_only_to"]
    assert "not-an-address" not in "\n".join(lines)


def test_check_good_send_keys_are_accepted(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Q38: ``send_enabled`` and a list of plain addresses pass."""
    text = "mail:\n  account: company\n  send_enabled: true\n  send_only_to: [cliente@example.com]\n"

    assert _check(tmp_path, capsys, text) == (0, ["ok"])
