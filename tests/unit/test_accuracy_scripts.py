"""Tests for the accuracy report and the expected-from-XML helper (R-2.9, R-9.16, D127)."""

from __future__ import annotations

import importlib.util
import json
import sys
from dataclasses import replace
from datetime import date
from pathlib import Path
from types import ModuleType

import pytest

# The hardened UBL fixture; its RUCs are the synthetic ones in tests/synthetic_rucs.txt.
from test_extract_ubl import FULL_FIELDS, _invoice_xml

from invoicebot.config.loader import load_config
from invoicebot.config.models import Config
from invoicebot.extract.accuracy import EXPECTED_FIELDS, Expected, Summary, load_expected
from invoicebot.extract.buyer_match import neighbour_rucs
from invoicebot.extract.fields import FULL_CONFIDENCE, Field, Reading

ROOT = Path(__file__).resolve().parents[2]
REPORT_SCRIPT = ROOT / "scripts" / "accuracy_report.py"
EXPECTED_SCRIPT = ROOT / "scripts" / "expected_from_xml.py"
GOLDEN = ROOT / "tests" / "golden"


def _load_script(name: str, path: Path) -> ModuleType:
    """Return the module at ``path`` loaded as ``name``."""
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


accuracy_report = _load_script("accuracy_report", REPORT_SCRIPT)
expected_from_xml = _load_script("expected_from_xml", EXPECTED_SCRIPT)


def _set_rucs(set_dir: Path) -> set[str]:
    """Return every issuer and buyer RUC the set's expected files hold."""
    rucs: set[str] = set()
    for expected_path in set_dir.glob("*.json"):
        fields = load_expected(expected_path).fields
        rucs.update(fields[name] for name in ("ruc_emisor", "num_doc_adq") if name in fields)
    return rucs


def _set_file_names(set_dir: Path) -> set[str]:
    """Return every document and expected file name in the set."""
    return {
        path.name for path in set_dir.iterdir() if path.suffix.lower() in {".jpg", ".png", ".pdf", ".json"}
    }


# OCR over the whole golden set: CPU-bound, slower when xdist workers share the runner.
@pytest.mark.timeout(180)
def test_report_on_golden_prints_rates_and_passes(capsys: pytest.CaptureFixture[str]) -> None:
    """R-2.9: the report over the committed set prints both rates, per-field rates and passes."""
    exit_code = accuracy_report.main(["--set", str(GOLDEN)])
    output = capsys.readouterr().out

    assert exit_code == 0
    assert "qr rate:" in output
    assert "ocr-only required-field rate:" in output
    assert "ruc_emisor:" in output
    assert "pass: yes" in output


# OCR over the whole golden set: CPU-bound, slower when xdist workers share the runner.
@pytest.mark.timeout(180)
def test_report_hides_rucs_and_file_names(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    """R-9.16: the report and the markdown it writes name no RUC from the set and no file."""
    report_path = tmp_path / "accuracy.md"

    exit_code = accuracy_report.main(["--set", str(GOLDEN), "--write", str(report_path)])

    output = capsys.readouterr().out
    markdown = report_path.read_text(encoding="utf-8")
    assert exit_code == 0
    for text in (output, markdown):
        assert not any(ruc in text for ruc in _set_rucs(GOLDEN))
        assert not any(name in text for name in _set_file_names(GOLDEN))


def test_expected_from_xml_writes_the_d127_expected_json(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    """R-2.9: a UBL invoice becomes the expected JSON, D127 fields only and has_qr true."""
    xml_path = tmp_path / "invoice.xml"
    xml_path.write_text(_invoice_xml(), encoding="utf-8")

    assert expected_from_xml.main([str(xml_path)]) == 0

    expected_path = tmp_path / "expected.json"
    expected_path.write_text(capsys.readouterr().out, encoding="utf-8")
    expected = load_expected(expected_path)
    d127_fields = {name: value for name, value in FULL_FIELDS.items() if name in EXPECTED_FIELDS}
    assert expected.has_qr is True
    assert expected.fields == d127_fields
    assert "tipo_doc_adq" not in expected.fields


def test_expected_from_xml_no_qr_sets_has_qr_false(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    """R-2.9: --no-qr records a receipt whose photo carries no SUNAT QR."""
    xml_path = tmp_path / "invoice.xml"
    xml_path.write_text(_invoice_xml(), encoding="utf-8")

    assert expected_from_xml.main([str(xml_path), "--no-qr"]) == 0

    assert json.loads(capsys.readouterr().out)["has_qr"] is False


# Synthetic values only (config/example.yaml).
RUC = "20123456789"
PADRON_NAME = "RESTAURANT EL CANGREJO DORADO S.A.C."
HINT = "RESTAURANT EL CANGREJO DORADO SAC"
TODAY = date(2026, 11, 28)
LOW = 0.6
SURE = 0.95


def _cfg() -> Config:
    return load_config(ROOT / "config" / "example.yaml")


def _reading(**fields: tuple[str, float]) -> Reading:
    return Reading(
        fields={name: Field(value, "ocr", confidence) for name, (value, confidence) in fields.items()},
        document_url=None,
    )


def test_right_field_under_the_threshold_is_right_but_doubtful() -> None:
    """D216: a right field below the review threshold counts as right-but-doubtful."""
    reading = _reading(ruc_emisor=(RUC, LOW))
    expected = Expected(has_qr=False, fields={"ruc_emisor": RUC})

    revisa = accuracy_report.revisa_counts(reading, expected, _cfg(), TODAY)

    assert (revisa.right_but_doubtful, revisa.wrong_but_sure) == (1, 0)
    assert revisa.largest >= 1


def test_wrong_field_above_the_threshold_is_wrong_but_sure() -> None:
    """D216: a wrong field above the review threshold counts as wrong-but-sure."""
    reading = _reading(ruc_emisor=("20999999999", SURE))
    expected = Expected(has_qr=False, fields={"ruc_emisor": RUC, "serie": "F001"})

    revisa = accuracy_report.revisa_counts(reading, expected, _cfg(), TODAY)

    assert (revisa.right_but_doubtful, revisa.wrong_but_sure) == (0, 1)


def test_padron_confirms_an_ocr_issuer_whose_hint_matches() -> None:
    """D216: --padron confirms an OCR issuer whose name hint matches the padrón name."""
    reading = _reading(ruc_emisor=(RUC, LOW), nombre_emisor=(HINT, 0.8))

    confirmed = accuracy_report.apply_padron(reading, {RUC: PADRON_NAME})

    assert confirmed is not None
    assert confirmed.fields["ruc_emisor"].confidence == FULL_CONFIDENCE
    assert confirmed.value("razon_social") == PADRON_NAME


def test_as_stored_drops_the_ocr_hints_after_the_padron_lookup() -> None:
    """D216: the report scores a reading without the OCR hints, as the pipeline stores it."""
    reading = _reading(ruc_emisor=(RUC, LOW), nombre_emisor=(HINT, 0.4), nombre_adq=("COMPRADOR SAC", 0.2))

    stored = accuracy_report.as_stored(reading, {RUC: PADRON_NAME})

    assert stored is not None
    assert stored.fields["ruc_emisor"].confidence == FULL_CONFIDENCE
    assert set(stored.fields) == {"ruc_emisor", "razon_social"}


def test_as_stored_without_padron_still_drops_the_hints() -> None:
    """D216: with no --padron the hints are dropped all the same."""
    stored = accuracy_report.as_stored(_reading(serie=("F001", SURE), nombre_emisor=(HINT, 0.4)), None)

    assert stored is not None
    assert set(stored.fields) == {"serie"}


def test_report_lines_keep_the_earlier_lines_above_the_revisa_line() -> None:
    """D216: without --padron the earlier lines are unchanged and revisa follows the per-field rates."""
    summary = Summary(qr_rate=1.0, required_rate=1.0)
    report = accuracy_report.Report(
        pairs=2,
        summary=summary,
        fields=(accuracy_report.FieldRate(name="serie", right=1, total=2),),
        revisa=accuracy_report.Revisa(1, 2, 3),
    )

    lines = accuracy_report.report_lines(report, TODAY)

    assert lines[:5] == [
        "accuracy report: 2 pair(s), 2026-11-28",
        "qr rate: 100.0%",
        "ocr-only required-field rate: 100.0%",
        "per-field rates:",
        "  serie: 50.0% (1/2)",
    ]
    assert lines[5] == "revisa: right-but-doubtful 1, wrong-but-sure 2, largest 3"
    assert lines[6].startswith("pass: ")


def test_load_padron_coerces_int_keys_and_rejects_bad_files(tmp_path: Path) -> None:
    """D216: an unquoted RUC key loads as text; a bad key or value is refused with no echo."""
    good = tmp_path / "good.yaml"
    good.write_text(f"{RUC}: {PADRON_NAME}\n", encoding="utf-8")
    assert accuracy_report.load_padron(good) == {RUC: PADRON_NAME}

    for text in ("'123': X\n", f"'{RUC}': ''\n", "- a\n"):
        bad = tmp_path / "bad.yaml"
        bad.write_text(text, encoding="utf-8")
        with pytest.raises(ValueError, match="padron") as excinfo:
            accuracy_report.load_padron(bad)
        assert "123" not in str(excinfo.value)


OLD_DATE = "2020-01-15"


def test_an_old_golden_date_is_not_doubtful_against_its_expected_date() -> None:
    """D217: a pair's date age is judged against its expected date, so an old ticket is not noise."""
    reading = _reading(fecha_emision=(OLD_DATE, 1.0))
    expected = Expected(has_qr=False, fields={"fecha_emision": OLD_DATE})

    revisa = accuracy_report.revisa_counts(reading, expected, _cfg(), TODAY)

    assert revisa.right_but_doubtful == 0


def test_an_old_golden_date_read_at_low_confidence_is_still_doubtful() -> None:
    """D217: judging against the expected date keeps the confidence check: 0.5 is right-but-doubtful."""
    reading = _reading(fecha_emision=(OLD_DATE, 0.5))
    expected = Expected(has_qr=False, fields={"fecha_emision": OLD_DATE})

    revisa = accuracy_report.revisa_counts(reading, expected, _cfg(), TODAY)

    assert revisa.right_but_doubtful == 1


def test_a_non_iso_expected_date_is_a_named_error_that_echoes_nothing() -> None:
    """D217: an expected fecha_emision that is not an ISO date raises a fixed ValueError, not date's own."""
    reading = _reading(fecha_emision=(OLD_DATE, 1.0))
    expected = Expected(has_qr=False, fields={"fecha_emision": "15/01/2020"})

    with pytest.raises(ValueError, match="expected fecha_emision is not an ISO date") as excinfo:
        accuracy_report.revisa_counts(reading, expected, _cfg(), TODAY)

    assert "15/01/2020" not in str(excinfo.value)
    assert excinfo.value.__cause__ is None


OWN_RUC = "20999999999"


def test_as_stored_moves_an_own_issuer_ruc_to_the_buyer() -> None:
    """D222: an own RUC read as the issuer with no buyer leaves the issuer absent and sets the buyer."""
    reading = _reading(ruc_emisor=(OWN_RUC, SURE), serie=("F001", SURE))

    stored = accuracy_report.as_stored(reading, None, frozenset({OWN_RUC}))

    assert stored is not None
    assert stored.value("ruc_emisor") is None
    assert stored.value("num_doc_adq") == OWN_RUC


def test_as_stored_without_own_rucs_keeps_the_issuer() -> None:
    """D222: with no --own-ruc (an empty set) the reading is stored as before."""
    reading = _reading(ruc_emisor=(OWN_RUC, SURE), serie=("F001", SURE))

    stored = accuracy_report.as_stored(reading, None, frozenset())

    assert stored is not None
    assert stored.value("ruc_emisor") == OWN_RUC
    assert stored.value("num_doc_adq") is None


def test_a_wrong_but_sure_field_prints_pass_no() -> None:
    """D222: one wrong-but-sure field fails the report even when the R-2.9 rates pass."""
    report = accuracy_report.Report(
        pairs=1,
        summary=Summary(qr_rate=1.0, required_rate=1.0),
        fields=(),
        revisa=accuracy_report.Revisa(0, 1, 0),
    )

    assert "pass: no" in accuracy_report.report_lines(report, TODAY)


def test_a_bad_own_ruc_is_an_argparse_error(tmp_path: Path) -> None:
    """D222: an --own-ruc that is not 11 digits exits with an argparse error."""
    with pytest.raises(SystemExit):
        accuracy_report.main(["--set", str(tmp_path), "--own-ruc", "123"])


BUYER_RUC = "20123456789"
BUYER_NAME = "PERSONA DE EJEMPLO"
READ_BUYER_RUC = "".join(str((int(c) + 1) % 10) for c in BUYER_RUC[:1]) + BUYER_RUC[1:]


def _buyer_hint_reading() -> Reading:
    """Return a reading with the unchecked buyer RUC one digit off and the buyer name hint."""
    return _reading(
        serie=("F001", SURE),
        num_doc_adq_unchecked=(READ_BUYER_RUC, 0.9),
        nombre_adq=(BUYER_NAME, 0.8),
    )


def test_as_stored_infers_the_owner_as_the_buyer_from_the_hints() -> None:
    """D223: a buyer RUC one digit off the owner's, named as in the padrón, becomes the owner's RUC."""
    stored = accuracy_report.as_stored(
        _buyer_hint_reading(), {BUYER_RUC: BUYER_NAME}, frozenset({BUYER_RUC}), BUYER_RUC
    )

    assert stored is not None
    assert stored.value("num_doc_adq") == BUYER_RUC
    assert stored.fields["num_doc_adq"].flag == "inferred"
    assert set(stored.fields) == {"serie", "num_doc_adq", "tipo_doc_adq"}


def test_as_stored_without_an_owner_ruc_infers_no_buyer() -> None:
    """D223: with no owner RUC given the buyer is not matched and the hints are dropped."""
    stored = accuracy_report.as_stored(
        _buyer_hint_reading(), {BUYER_RUC: BUYER_NAME}, frozenset({BUYER_RUC}), None
    )

    assert stored is not None
    assert stored.value("num_doc_adq") is None
    assert set(stored.fields) == {"serie"}


def test_as_stored_a_neighbour_named_as_well_as_the_owner_is_not_padron_sourced() -> None:
    """D223: a valid RUC one digit off the read value, named like the owner, takes the margin away."""
    neighbour = next(ruc for ruc in neighbour_rucs(READ_BUYER_RUC, 1) if ruc != BUYER_RUC)
    padron = {BUYER_RUC: BUYER_NAME, neighbour: BUYER_NAME}

    stored = accuracy_report.as_stored(_buyer_hint_reading(), padron, frozenset({BUYER_RUC}), BUYER_RUC)

    assert stored is not None
    assert stored.fields["num_doc_adq"].source == "ocr"


def test_as_stored_confirms_an_own_qr_buyer() -> None:
    """R-2.9, D248: the report stores an own buyer read from a QR without its flag."""
    reading = _reading(ruc_emisor=(RUC, SURE))
    buyer = Field(value=OWN_RUC, source="qr", confidence=LOW, flag="inferred")
    reading = replace(reading, fields={**reading.fields, "num_doc_adq": buyer})

    stored = accuracy_report.as_stored(reading, None, frozenset({OWN_RUC}))

    assert stored is not None
    assert stored.fields["num_doc_adq"].flag is None
    assert stored.fields["num_doc_adq"].confidence == FULL_CONFIDENCE


def test_as_stored_confirms_the_owners_anchored_dni_on_a_boleta() -> None:
    """R-2.9, D248: the report stores the owner's anchored DNI without its flag."""
    reading = _reading(ruc_emisor=(RUC, SURE), tipo=("03", SURE), num_doc_adq_anchored=("00000001", LOW))
    buyer = Field(value="00000001", source="ocr", confidence=LOW, flag="inferred")
    reading = replace(reading, fields={**reading.fields, "num_doc_adq": buyer})

    stored = accuracy_report.as_stored(reading, None, owner_dni="00000001")
    unconfigured = accuracy_report.as_stored(reading, None)

    assert stored is not None
    assert stored.fields["num_doc_adq"].flag is None
    assert unconfigured is not None
    assert unconfigured.fields["num_doc_adq"] == buyer
