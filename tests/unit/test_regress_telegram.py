"""Tests for ``scripts/regress_telegram.py`` (D230)."""

from __future__ import annotations

import contextlib
import importlib.util
import re
import sys
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType
from typing import Any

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


def test_read_scenario_directory_is_refused(tmp_path: Path) -> None:
    """D230: a scenario path that is not a regular file is refused."""
    with pytest.raises(ValueError, match="regular file"):
        regress.read_scenario(tmp_path)


@pytest.mark.parametrize("name", ["a.txt", "a", "a.gif"])
def test_send_path_bad_suffix_is_refused(tmp_path: Path, name: str) -> None:
    """D230: a send path outside the allowed suffixes names the step and key only."""
    (tmp_path / name).write_bytes(b"x")
    with pytest.raises(ValueError, match='step 1: "send"') as err:
        regress.load_scenario({"name": "n", "steps": [{"send": name}]}, tmp_path)
    assert name not in str(err.value).replace("a.jpg", "")


def test_send_path_suffix_is_case_insensitive(tmp_path: Path) -> None:
    """D230: an upper-case allowed suffix is accepted."""
    (tmp_path / "A.PDF").write_bytes(b"x")
    scenario = regress.load_scenario({"name": "n", "steps": [{"send": "A.PDF"}]}, tmp_path)
    assert scenario.steps[0].action.value.endswith("A.PDF")


def test_send_path_directory_is_refused(tmp_path: Path) -> None:
    """D230: a directory named like an image is not a file."""
    (tmp_path / "d.jpg").mkdir()
    with pytest.raises(ValueError, match='step 1: "send"'):
        regress.load_scenario({"name": "n", "steps": [{"send": "d.jpg"}]}, tmp_path)


def test_send_path_over_size_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """D230: a send file over the size cap is refused."""
    monkeypatch.setattr(regress, "MAX_SEND_BYTES", 3)
    (tmp_path / "a.jpg").write_bytes(b"xxxx")
    with pytest.raises(ValueError, match='step 1: "send" file is over'):
        regress.load_scenario({"name": "n", "steps": [{"send": "a.jpg"}]}, tmp_path)


def test_send_path_in_config_dir_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """D230: a send path under the credentials folder is refused, even through a relative step path."""
    config = tmp_path / "cfg"
    config.mkdir()
    (config / "a.jpg").write_bytes(b"x")
    monkeypatch.setattr(regress.e2e_telegram, "CONFIG_DIR", config)
    with pytest.raises(ValueError, match='step 1: "send" path must not'):
        regress.load_scenario({"name": "n", "steps": [{"send": "cfg/a.jpg"}]}, tmp_path)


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


# --- run, reset, report, main ---

RESET_OK = "Reinicio terminado: borré 3 comprobantes."


def _scripted(replies: dict[str, list[str] | None]) -> tuple[Any, list[Any]]:
    calls: list[Any] = []

    async def perform(action: Any) -> list[str] | None:
        calls.append(action)
        return replies.get(action.value, [])

    return perform, calls


def _scenario(name: str, *texts: str, expect: tuple[str, ...] = ("ok",)) -> object:
    steps = tuple(regress.Step(e2e.Action("text", t), expect, ()) for t in texts)
    return regress.Scenario(name, steps)


async def test_run_scenarios_stops_failing_scenario_and_continues() -> None:
    """D230: a failing step ends its scenario; the next scenario still runs."""
    perform, calls = _scripted({"a1": ["bad"], "b1": ["ok"], "b2": ["ok"]})
    results: list[Any] = []
    await regress.run_scenarios(perform, [_scenario("A", "a1", "a2"), _scenario("B", "b1", "b2")], results)
    assert [(r.scenario, r.number, bool(r.failures)) for r in results] == [
        ("A", 1, True),
        ("B", 1, False),
        ("B", 2, False),
    ]
    assert [c.value for c in calls] == ["a1", "b1", "b2"]


async def test_run_reset_passes_on_done_reply_and_fails_on_busy() -> None:
    """D230: the reset passes when a reply starts with the reset-done prefix, else fails."""
    perform, calls = _scripted({"/reiniciar BORRAR": ["  " + RESET_OK]})
    assert await regress.run_reset(perform) == []
    assert (calls[0].wait, calls[0].idle) == (300.0, 60.0)
    busy, _ = _scripted({"/reiniciar BORRAR": ["Estoy ocupado, intenta luego."]})
    assert await regress.run_reset(busy) == ["reset not confirmed"]


def test_format_report_failing_step_has_failure_and_replies() -> None:
    """D230: a failing step shows a FAIL line, its failure and its replies."""
    step = regress.Step(e2e.Action("text", "hola"), ("ok",), ())
    result = regress.StepResult("A", 1, step, ("bad reply",), ('missing: "ok"',))
    report = regress.format_report([result], ["reset not confirmed"])
    assert "FAIL" in report
    assert 'missing: "ok"' in report
    assert "bad reply" in report
    assert "## Reset" in report


def _write_scenario(tmp_path: Path, name: str = "s", text: str = "hola") -> Path:
    path = tmp_path / f"{name}.yaml"
    path.write_text(f"name: {name}\nsteps:\n  - text: {text}\n    expect: [ok]\n", encoding="utf-8")
    return path


def _fake_world(monkeypatch: pytest.MonkeyPatch, replies: list[str]) -> list[object]:
    calls: list[object] = []

    @contextlib.asynccontextmanager
    async def connect(credentials: object) -> AsyncIterator[object]:
        yield object()

    async def perform(client: object, bot: str, action: object) -> list[str]:
        calls.append(action)
        return replies

    monkeypatch.setattr(regress.e2e_telegram, "read_document", dict)
    monkeypatch.setattr(
        regress.e2e_telegram, "load_credentials", lambda data: e2e.Credentials(1, "h", "bot", "s")
    )
    monkeypatch.setattr(regress.e2e_telegram, "connect", connect)
    monkeypatch.setattr(regress.e2e_telegram, "perform", perform)
    return calls


def test_main_bad_scenario_returns_2_without_connecting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """D230: a bad scenario file is exit 2 before any client is built."""
    bad = tmp_path / "bad.yaml"
    bad.write_text("name: x\n", encoding="utf-8")

    def boom(*args: object) -> None:
        raise AssertionError("connected")

    monkeypatch.setattr(regress.e2e_telegram, "connect", boom)
    assert regress.main(["--report-dir", str(tmp_path / "r"), str(bad)]) == 2
    assert f"error: {bad}:" in capsys.readouterr().err


def test_main_all_pass_returns_0_and_writes_private_report(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """D230: all steps pass gives 0 and a 0600 report in the report dir."""
    _fake_world(monkeypatch, ["ok"])
    reports = tmp_path / "reports"
    assert regress.main(["--report-dir", str(reports), str(_write_scenario(tmp_path))]) == 0
    (report,) = reports.glob("*.md")
    assert report.stat().st_mode & 0o777 == 0o600
    assert reports.stat().st_mode & 0o777 == 0o700
    out = capsys.readouterr().out
    assert "PASS s#1" in out
    assert f"report: {report}" in out


def test_main_error_mid_run_keeps_results_and_writes_stopped_report(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """D230: an exception on step 2 keeps step 1, writes a Stopped section and exits 1."""
    _fake_world(monkeypatch, ["ok"])
    seen: list[object] = []

    async def perform(client: object, bot: str, action: object) -> list[str]:
        seen.append(action)
        if len(seen) == 2:
            raise RuntimeError("boom")
        return ["ok"]

    monkeypatch.setattr(regress.e2e_telegram, "perform", perform)
    path = tmp_path / "s.yaml"
    path.write_text("name: s\nsteps:\n  - text: a\n    expect: [ok]\n  - text: b\n    expect: [ok]\n")
    reports = tmp_path / "r"
    assert regress.main(["--report-dir", str(reports), str(path)]) == 1
    out = capsys.readouterr().out
    assert "ERROR run stopped: RuntimeError: boom" in out
    assert "PASS s#1" in out
    (report,) = reports.glob("*.md")
    text = report.read_text(encoding="utf-8")
    assert "PASS: text `a`" in text
    assert "## Stopped\n\nRuntimeError: boom" in text


def test_main_setup_error_is_exit_2(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """D230: a failure before the client connects is exit 2 and writes no report."""

    def bad_credentials() -> dict[str, object]:
        raise ValueError("no credentials")

    monkeypatch.setattr(regress.e2e_telegram, "read_document", bad_credentials)
    reports = tmp_path / "r"
    assert regress.main(["--report-dir", str(reports), str(_write_scenario(tmp_path))]) == 2
    assert "error: no credentials" in capsys.readouterr().err
    assert not reports.exists()


def test_write_report_leaves_existing_dir_mode_and_uses_microseconds(tmp_path: Path) -> None:
    """D230: an existing report folder keeps its mode and the file name carries microseconds."""
    folder = tmp_path / "keep"
    folder.mkdir(mode=0o755)
    folder.chmod(0o755)
    path = regress.write_report(folder, "x", datetime(2026, 1, 2, 3, 4, 5, 678, tzinfo=UTC))
    assert folder.stat().st_mode & 0o777 == 0o755
    assert path.name == "20260102T030405000678Z.md"


def test_main_one_failure_returns_1(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """D230: a failing step gives exit 1 and a FAIL line."""
    _fake_world(monkeypatch, ["nope"])
    assert regress.main(["--report-dir", str(tmp_path / "r"), str(_write_scenario(tmp_path))]) == 1
    assert "FAIL s#1" in capsys.readouterr().out


def test_main_reset_failure_skips_scenarios(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """D230: when the reset is not confirmed no scenario runs and the exit is 1."""
    calls = _fake_world(monkeypatch, ["busy"])
    assert regress.main(["--reset", "--report-dir", str(tmp_path / "r"), str(_write_scenario(tmp_path))]) == 1
    assert len(calls) == 1


def test_example_scenario_loads() -> None:
    """D230: the synthetic example scenario in the repo is valid."""
    scenario = regress.read_scenario(ROOT / "scripts" / "regress" / "example.yaml")
    assert scenario.name == "help"
    assert [step.action.kind for step in scenario.steps] == ["text"]


# --- capture (D231) ---


def _capture_scenario(name: str, later: str = "/estado {id}") -> regress.Scenario:
    first = regress.Step(e2e.Action("text", "foto"), (), (), (("id", r"#(\d+)"),))
    return regress.Scenario(name, (first, regress.Step(e2e.Action("text", later), (), ())))


async def test_capture_value_fills_later_step() -> None:
    """D231: a captured value replaces {id} in a later text."""
    perform, calls = _scripted({"foto": ["Recibido el comprobante #77."]})
    results: list[Any] = []
    await regress.run_scenarios(perform, [_capture_scenario("A")], results)
    assert [c.value for c in calls] == ["foto", "/estado 77"]
    assert results[0].captured == (("id", "77"),)
    assert not any(r.failures for r in results)


async def test_capture_no_match_fails_step_and_stops() -> None:
    """D231: a regex with no match fails the step and the scenario stops."""
    perform, calls = _scripted({"foto": ["sin numero"]})
    results: list[Any] = []
    await regress.run_scenarios(perform, [_capture_scenario("A")], results)
    assert len(results) == 1
    assert results[0].failures == ('capture: "id" not found',)
    assert [c.value for c in calls] == ["foto"]


@pytest.mark.parametrize("pattern", [r"(?:#(\d+))?", r"ok|#(\d+)"])
async def test_capture_empty_group_counts_as_not_found(pattern: str) -> None:
    """D231: a match whose group holds no value fails the step instead of crashing the run."""
    first = regress.Step(e2e.Action("text", "foto"), (), (), (("id", pattern),))
    later = regress.Step(e2e.Action("text", "/estado {id}"), (), ())
    perform, calls = _scripted({"foto": ["ok, sin numero"]})
    results: list[Any] = []
    await regress.run_scenarios(perform, [regress.Scenario("A", (first, later))], results)
    assert results[0].failures == ('capture: "id" not found',)
    assert [c.value for c in calls] == ["foto"]


async def test_capture_partial_failure_keeps_nothing() -> None:
    """D231: when one of a step's captures fails, none of its values is kept or reported."""
    captures = (("id", r"#(\d+)"), ("serie", r"(F\d{3})"))
    step = regress.Step(e2e.Action("text", "foto"), (), (), captures)
    perform, _ = _scripted({"foto": ["#77"]})
    results: list[Any] = []
    await regress.run_scenarios(perform, [regress.Scenario("A", (step,))], results)
    assert results[0].failures == ('capture: "serie" not found',)
    assert results[0].captured == ()


async def test_capture_unknown_name_fails_without_sending() -> None:
    """D231: an unknown {name} fails the step and perform is not called for it."""
    perform, calls = _scripted({"foto": ["#77"]})
    results: list[Any] = []
    await regress.run_scenarios(perform, [_capture_scenario("A", "/estado {nope}")], results)
    assert results[1].failures == ('unknown capture "nope"',)
    assert [c.value for c in calls] == ["foto"]


async def test_capture_does_not_cross_scenarios() -> None:
    """D231: a capture from scenario A is unknown in scenario B."""
    perform, _ = _scripted({"foto": ["#77"]})
    only_use = regress.Scenario("B", (regress.Step(e2e.Action("text", "/estado {id}"), (), ()),))
    results: list[Any] = []
    await regress.run_scenarios(perform, [_capture_scenario("A"), only_use], results)
    assert results[-1].scenario == "B"
    assert results[-1].failures == ('unknown capture "id"',)


@pytest.mark.parametrize(
    "capture",
    [
        {"id": r"#\d+"},
        {"id": r"#(\d+)(x)"},
        {"id": "#(\\d+"},
        {"Id": r"#(\d+)"},
        {"id1": r"#(\d+)"},
        {"id": 5},
        ["id"],
    ],
)
def test_load_scenario_bad_capture_names_step_and_key(tmp_path: Path, capture: object) -> None:
    """D231: a bad capture names the step and "capture"."""
    data = {"name": "n", "steps": [{"text": "a"}, {"text": "b", "capture": capture}]}
    with pytest.raises(ValueError, match='step 2: "capture"'):
        regress.load_scenario(data, tmp_path)


def test_load_scenario_capture_loads(tmp_path: Path) -> None:
    """D231: a valid capture is kept on the step."""
    data = {"name": "n", "steps": [{"text": "a", "capture": {"inv_id": r"#(\d+)"}}]}
    assert regress.load_scenario(data, tmp_path).steps[0].capture == (("inv_id", r"#(\d+)"),)


def test_format_report_lists_captured_value() -> None:
    """D231: the report shows each captured name and value under its step."""
    step = regress.Step(e2e.Action("text", "foto"), (), (), (("id", r"#(\d+)"),))
    result = regress.StepResult("A", 1, step, ("#77",), (), (("id", "77"),))
    assert "id = 77" in regress.format_report([result], None)
