"""Tests for ``scripts/regress_telegram.py`` (D230)."""

from __future__ import annotations

import importlib.util
import re
import sys
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / "scripts"


def _load(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module  # dataclasses resolve annotations through sys.modules
    spec.loader.exec_module(module)
    return module


e2e = _load("e2e_telegram")
regress = _load("regress_telegram")


def _step(expect: tuple[str, ...] = (), reject: tuple[str, ...] = (), kind: str = "text") -> object:
    return regress.Step(e2e.Action(kind, "Ok"), expect, reject)


def test_load_scenario_one_step_of_each_action(tmp_path: Path) -> None:
    """D230: a valid scenario loads, defaults are filled and a send path resolves against base."""
    (tmp_path / "a.jpg").write_bytes(b"x")
    data = {
        "name": "demo",
        "steps": [
            {"send": "a.jpg", "as_file": True, "expect": ["hola"], "wait": 5, "idle": 2.5},
            {"text": "hi", "reject": ["error"]},
            {"press": "Confirmar"},
        ],
    }
    scenario = regress.load_scenario(data, tmp_path)
    first, second, third = scenario.steps
    assert scenario.name == "demo"
    assert first.action == e2e.Action("send", str((tmp_path / "a.jpg").resolve()), True, 5.0, 2.5)
    assert first.expect == ("hola",)
    assert second.action == e2e.Action("text", "hi")
    assert second.reject == ("error",)
    assert third.action.kind == "press"
    assert third.action.wait == e2e.DEFAULT_WAIT
    assert third.action.idle == e2e.DEFAULT_IDLE


@pytest.mark.parametrize(
    ("data", "needle"),
    [
        ({"steps": [{"text": "a"}]}, '"name"'),
        ({"name": " ", "steps": [{"text": "a"}]}, '"name"'),
        ({"name": "n"}, '"steps"'),
        ({"name": "n", "steps": []}, '"steps"'),
        ({"name": "n", "steps": [{"expect": ["a"]}]}, "step 1"),
        ({"name": "n", "steps": [{"text": "a"}, {"text": "a", "press": "b"}]}, "step 2"),
        ({"name": "n", "steps": [{"text": "a", "foo": "secret"}]}, 'step 1: unknown key "foo"'),
        ({"name": "n", "steps": [{"text": "a", "as_file": True}]}, 'step 1: "as_file"'),
        ({"name": "n", "steps": [{"text": "a", "as_file": "yes"}]}, 'step 1: "as_file"'),
        ({"name": "n", "steps": [{"text": "a", "expect": "x"}]}, 'step 1: "expect"'),
        ({"name": "n", "steps": [{"text": "a", "expect": [""]}]}, 'step 1: "expect"'),
        ({"name": "n", "steps": [{"text": "a", "reject": [1]}]}, 'step 1: "reject"'),
        ({"name": "n", "steps": [{"text": "a", "wait": 0}]}, 'step 1: "wait"'),
        ({"name": "n", "steps": [{"text": "a", "wait": True}]}, 'step 1: "wait"'),
        ({"name": "n", "steps": [{"text": "a", "idle": -1}]}, 'step 1: "idle"'),
        ({"name": "n", "steps": [{"text": "a", "idle": "5"}]}, 'step 1: "idle"'),
        ({"name": "n", "steps": [{"send": "missing.jpg"}]}, 'step 1: "send"'),
        ({"name": "n", "steps": [{"text": ""}]}, 'step 1: "text"'),
    ],
)
def test_load_scenario_errors_name_step_and_key(tmp_path: Path, data: dict[str, object], needle: str) -> None:
    """D230: each validation error names the step number and the key, never a value."""
    with pytest.raises(ValueError, match=re.escape(needle)) as err:
        regress.load_scenario(data, tmp_path)
    assert "secret" not in str(err.value)
    assert "missing.jpg" not in str(err.value)


def test_read_scenario_loads_yaml(tmp_path: Path) -> None:
    """D230: read_scenario parses the YAML file and resolves against its folder."""
    path = tmp_path / "s.yaml"
    path.write_text("name: demo\nsteps:\n  - text: hi\n    expect: [ok]\n", encoding="utf-8")
    scenario = regress.read_scenario(path)
    assert scenario.steps[0].expect == ("ok",)


def test_read_scenario_over_cap_raises(tmp_path: Path) -> None:
    """D230: a scenario file over 64 KiB is refused."""
    path = tmp_path / "big.yaml"
    path.write_text("#" * (regress.MAX_SCENARIO_BYTES + 1), encoding="utf-8")
    with pytest.raises(ValueError, match="over"):
        regress.read_scenario(path)


def test_read_scenario_not_a_mapping_raises(tmp_path: Path) -> None:
    """D230: a scenario file that is not a mapping is refused."""
    path = tmp_path / "list.yaml"
    path.write_text("- a\n", encoding="utf-8")
    with pytest.raises(ValueError, match="mapping"):
        regress.read_scenario(path)


def test_check_passes_ignoring_case() -> None:
    """D230: all expects present in a different case pass."""
    assert regress.check(_step(("HOLA", "mundo")), ["Hola", "el Mundo"]) == []


def test_check_missing_expect() -> None:
    """D230: an absent expect is reported as missing."""
    assert regress.check(_step(("hola", "adios")), ["Hola"]) == ['missing: "adios"']


def test_check_unexpected_reject() -> None:
    """D230: a present reject is reported as unexpected."""
    assert regress.check(_step(reject=("ERROR",)), ["un error"]) == ['unexpected: "ERROR"']


def test_check_no_button() -> None:
    """D230: None replies mean the button was not found."""
    assert regress.check(_step(kind="press"), None) == ['no button "Ok"']


def test_check_no_reply_with_expect() -> None:
    """D230: no replies with an expect gives no reply alone."""
    assert regress.check(_step(("a",), ("b",)), []) == ["no reply"]


def test_check_no_reply_without_expect() -> None:
    """D230: no replies without an expect passes."""
    assert regress.check(_step(), []) == []
