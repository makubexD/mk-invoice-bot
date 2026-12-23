"""The report over the exported telemetry of kept receipt cases (R-2.16)."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "learning_report.py"
RUC = "20000000001"
VALUES = {
    "ruc_emisor": RUC,
    "tipo": "01",
    "serie": "F014",
    "numero": "15828",
    "fecha_emision": "2026-11-20",
    "total": "118.00",
}


def _load_script() -> ModuleType:
    """Return the report script loaded as a module."""
    spec = importlib.util.spec_from_file_location("learning_report", SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["learning_report"] = module
    spec.loader.exec_module(module)
    return module


learning_report = _load_script()


def _pass(ms: int, **values: str) -> dict[str, Any]:
    """Return one OCR pass record that read ``values``."""
    return {"psm": 4, "size": [1, 1], "ms": ms, "fields": {n: {"value": v} for n, v in values.items()}}


def _case(**overrides: Any) -> dict[str, Any]:
    """Return a silent case's telemetry with ``overrides``."""
    case: dict[str, Any] = {
        "record": {
            "variant": "gray",
            "decoder": "zxing",
            "passes": [_pass(100, serie="F014", total="1.00"), _pass(300, serie="F014", total="118")],
        },
        "fields": {name: {"value": value, "source": "qr"} for name, value in VALUES.items()},
        "typed": [],
        "proven": list(VALUES),
        "state": "DONE",
        "flow_id": "work_microsoft",
        "answers": {},
        "questions": [],
        "fetch": [["portal", True, None]],
    }
    return {**case, **overrides}


def _write_cases(folder: Path, *cases: dict[str, Any]) -> None:
    """Write each case as ``telemetry/<n>.json`` under ``folder``."""
    (folder / "telemetry").mkdir(exist_ok=True)
    for number, case in enumerate(cases, start=1):
        (folder / "telemetry" / f"{number}.json").write_text(json.dumps(case))


def _report(folder: Path, capsys: pytest.CaptureFixture[str]) -> list[str]:
    """Run the report on ``folder`` and return its lines."""
    assert learning_report.main(["--set", str(folder)]) == 0
    return capsys.readouterr().out.splitlines()


def test_report_counts_a_silent_and_an_asked_case(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """R-2.16: cases, silent filings, questions, fetches, sources, QR, passes and what to look at."""
    asked = _case(
        fields={name: {"value": value, "source": "user"} for name, value in VALUES.items()},
        typed=["serie"],
        questions=[["BR-R03", "2026-11-20T10:00:00"]],
        fetch=[["portal", False, "timeout"], ["manual", True, None]],
        record={"variant": None, "decoder": None, "passes": [_pass(200, serie="F999")]},
    )
    _write_cases(tmp_path, _case(), asked)

    lines = _report(tmp_path, capsys)

    assert "cases: 2" in lines
    assert "filed with no question: 1" in lines
    assert "typed unknown: 0" in lines
    assert "questions: BR-R03=1" in lines
    assert "fetch: manual ok=1, portal failed=1, portal ok=1" in lines
    assert "flow: work_microsoft=2" in lines
    assert "flow chosen: by rule=2" in lines
    assert "source of serie: qr=1, user=1" in lines
    assert "qr: gray zxing=1, not decoded=1" in lines
    assert "pass 1: first=1 different=2 median ms=150 max ms=200" in lines
    assert "pass 2: first=1 different=0 median ms=300 max ms=300" in lines
    assert "look at typed: serie=1" in lines
    assert "look at question: BR-R03=1" in lines
    assert "look at passes never first: none" in lines


def test_report_names_a_pass_that_never_gave_a_field_first(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """R-2.16: a pass that only repeats an earlier one is listed."""
    passes = [_pass(100, serie="F014"), _pass(100, serie="F014")]
    _write_cases(tmp_path, _case(record={"variant": None, "decoder": None, "passes": passes}))

    assert "look at passes never first: 2" in _report(tmp_path, capsys)


def test_report_lists_a_pass_that_first_gave_only_an_optional_field(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """R-2.16: a pass that only added igv never gave a required field first."""
    fields = {name: {"value": value, "source": "qr"} for name, value in VALUES.items()}
    fields["igv"] = {"value": "18.00", "source": "qr"}
    record = {"variant": None, "decoder": None, "passes": [_pass(1, serie="F014"), _pass(1, igv="18")]}
    _write_cases(tmp_path, _case(fields=fields, proven=list(fields), record=record))

    assert "look at passes never first: 2" in _report(tmp_path, capsys)


@pytest.mark.parametrize(
    ("answers", "chosen"),
    [({"flow": "work_microsoft"}, "picked"), ({"buyer_ok": True}, "buyer confirmed"), ({}, "by rule")],
    ids=["picked", "buyer-confirmed", "rule"],
)
def test_report_says_how_the_flow_was_chosen(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], answers: dict[str, Any], chosen: str
) -> None:
    """R-2.16: the flow is picked by the sender, buyer confirmed or by rule."""
    _write_cases(tmp_path, _case(answers=answers))

    assert f"flow chosen: {chosen}=1" in _report(tmp_path, capsys)


def test_report_counts_a_missing_record_and_a_broken_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """R-2.16: a null record is counted, and a file that is not JSON is skipped as unreadable."""
    _write_cases(tmp_path, _case(record=None, typed=None))
    (tmp_path / "telemetry" / "9.json").write_text("{cut")

    lines = _report(tmp_path, capsys)

    assert "cases: 1" in lines
    assert "unreadable: 1" in lines
    assert "typed unknown: 1" in lines
    assert "filed with no question: 0" in lines
    assert "qr: no record=1" in lines


def test_report_on_an_empty_folder_prints_zero_cases(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """R-2.16: an empty set is no error."""
    assert "cases: 0" in _report(tmp_path, capsys)


def test_report_prints_no_value(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """R-2.16: only counts, field names, rule ids and times are printed."""
    _write_cases(tmp_path, _case(typed=["serie", "total"]))

    printed = "\n".join(_report(tmp_path, capsys))

    assert not any(value in printed for value in (RUC, "F014", "15828", "118.00", "2026-11-20"))


@pytest.mark.parametrize(
    ("qr", "decoder", "line"),
    [
        ("checksum_failed", None, "located, checksum failed"),
        ("checksum_failed", "zxing", "located, checksum failed"),
        ("not_found", None, "not located"),
        ("decoded", None, "decoded, no fields"),
        ("decoded", "zxing", "gray zxing"),
        (None, None, "not decoded"),
    ],
    ids=["failed", "failed-url-hit", "not-located", "no-fields", "decoded", "old-record"],
)
def test_report_counts_the_qr_outcome(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], qr: str | None, decoder: str | None, line: str
) -> None:
    """R-2.16: the QR status is looked at before the decoder."""
    record: dict[str, Any] = {"variant": "gray", "decoder": decoder, "passes": []}
    if qr is not None:
        record["qr"] = qr
    _write_cases(tmp_path, _case(record=record))

    assert f"qr: {line}=1" in _report(tmp_path, capsys)
