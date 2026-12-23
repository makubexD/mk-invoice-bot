"""Tests for confirming a photo reading with a matching invoice XML (R-5.6, D202)."""

from __future__ import annotations

from decimal import Decimal

import pytest

from invoicebot.extract.confirm import (
    confirmed_by_sunat,
    confirmed_by_xml,
    confirmed_names,
    without_sunat,
)
from invoicebot.extract.fields import FULL_CONFIDENCE, REQUIRED, Field, Flag, Reading
from invoicebot.extract.validate import doubtful_fields

#: From tests/synthetic_rucs.txt; no real RUC may appear here.
RUC = "20000000003"


def _ocr(value: str, flag: Flag | None = None) -> Field:
    """Return a photo field with low confidence."""
    return Field(value=value, source="ocr", confidence=0.43, flag=flag)


def _xml(value: str) -> Field:
    """Return an XML field."""
    return Field(value=value, source="xml", confidence=FULL_CONFIDENCE)


def _reading(fields: dict[str, Field], url: str | None = None) -> Reading:
    """Return a reading over ``fields``."""
    return Reading(fields=fields, document_url=url)


def test_agreeing_serie_becomes_the_xml_field() -> None:
    """D202: a serie the XML agrees with is the XML's field, full confidence, no flag."""
    result = confirmed_by_xml(_reading({"serie": _ocr("F001")}), _reading({"serie": _xml("F001")}))

    assert result.fields["serie"] == Field(value="F001", source="xml", confidence=FULL_CONFIDENCE)


def test_numero_agrees_as_an_integer() -> None:
    """D202: numero 00123 and 123 agree; the result carries the XML's field."""
    result = confirmed_by_xml(_reading({"numero": _ocr("00123")}), _reading({"numero": _xml("123")}))

    assert result.fields["numero"] == _xml("123")


def test_amount_agrees_by_value() -> None:
    """D202: total 49.9 and 49.90 agree as amounts."""
    result = confirmed_by_xml(_reading({"total": _ocr("49.9")}), _reading({"total": _xml("49.90")}))

    assert result.fields["total"] == _xml("49.90")


def test_disagreeing_field_keeps_the_reading() -> None:
    """D202: a fecha_emision that differs keeps the photo's value, flagged conflict."""
    result = confirmed_by_xml(
        _reading({"fecha_emision": _ocr("2026-10-27")}), _reading({"fecha_emision": _xml("2026-10-28")})
    )

    assert result.fields["fecha_emision"] == _ocr("2026-10-27", flag="conflict")


def test_missing_field_is_added_from_the_xml() -> None:
    """D202: an igv the photo lacks is added from the XML."""
    result = confirmed_by_xml(_reading({"serie": _ocr("F001")}), _reading({"igv": _xml("7.61")}))

    assert result.fields["igv"] == _xml("7.61")


def test_reading_only_field_and_url_stay() -> None:
    """D202: a field the XML lacks keeps its value, and document_url is the reading's."""
    reading = _reading({"num_doc_adq": _ocr(RUC), "serie": _ocr("F001")}, url="https://example.test/invoice")
    result = confirmed_by_xml(reading, _reading({"serie": _xml("F001")}, url="https://example.test/xml"))

    assert result.fields["num_doc_adq"] == _ocr(RUC)
    assert list(result.fields) == ["num_doc_adq", "serie"]
    assert result.document_url == "https://example.test/invoice"


def test_agreeing_conflict_flag_is_cleared() -> None:
    """D202: a conflict-flagged field that the XML agrees with is replaced, flag None."""
    result = confirmed_by_xml(
        _reading({"serie": _ocr("F001", flag="conflict")}), _reading({"serie": _xml("F001")})
    )

    assert result.fields["serie"].flag is None
    assert result.fields["serie"].source == "xml"


def test_confirmed_names_lists_only_fields_that_changed_to_xml() -> None:
    """D202: serie changed to xml; ruc_emisor was already xml, so only serie is listed."""
    before = _reading({"ruc_emisor": _xml(RUC), "serie": _ocr("F001")})
    xml = _reading({"ruc_emisor": _xml(RUC), "serie": _xml("F001")})

    assert confirmed_names(before, confirmed_by_xml(before, xml)) == ("serie",)


def test_empty_field_is_filled_from_the_xml() -> None:
    """D202: a field the photo left empty counts as missing, so the XML fills it."""
    result = confirmed_by_xml(
        _reading({"fecha_emision": _ocr("")}), _reading({"fecha_emision": _xml("2026-10-27")})
    )

    assert result.fields["fecha_emision"] == _xml("2026-10-27")


def test_confirmed_names_include_a_field_the_xml_filled() -> None:
    """D202, BR-F16: a field absent from the photo and filled by the XML is named."""
    before = _reading({"serie": _ocr("F001")})
    after = confirmed_by_xml(before, _reading({"serie": _xml("F001"), "fecha_emision": _xml("2026-10-27")}))

    assert confirmed_names(before, after) == ("serie", "fecha_emision")


def test_sunat_confirms_the_six_sent_fields_and_no_other() -> None:
    """R-4.4, D244: the required fields become SUNAT's; a doubtful igv stays as read."""
    sent = {name: _ocr(f"{name}-value", flag="conflict") for name in REQUIRED}
    reading = _reading({**sent, "igv": _ocr("7.61")}, url="https://example.invalid/x")

    result = confirmed_by_sunat(reading)

    assert result.fields == {
        **{name: Field(f"{name}-value", "sunat", FULL_CONFIDENCE) for name in REQUIRED},
        "serie": Field("serie-value", "sunat", FULL_CONFIDENCE, "conflict"),
        "numero": Field("numero-value", "sunat", FULL_CONFIDENCE, "conflict"),
        "igv": _ocr("7.61"),
    }
    assert result.document_url == reading.document_url


def test_sum_that_does_not_add_up_still_names_the_confirmed_total() -> None:
    """D244, R-2.4: SUNAT confirming the total does not hide a failed base plus IGV sum."""
    reading = confirmed_by_sunat(_reading({"total": _ocr("118.00"), "base": _ocr("90"), "igv": _ocr("18")}))

    assert "total" in doubtful_fields(reading, 0.5, [Decimal("0.18")])


def _user(value: str) -> Field:
    return Field(value, "user", FULL_CONFIDENCE)


def _found() -> Reading:
    """Return a reading SUNAT found, with a number conflict left on it."""
    sent = {name: _ocr(f"{name}-value") for name in REQUIRED}
    return confirmed_by_sunat(_reading({**sent, "numero": _ocr("numero-value", flag="conflict")}))


@pytest.mark.parametrize("name", ["serie", "numero"])
def test_sunat_keeps_a_conflict_on_the_number(name: str) -> None:
    """R-4.4, D246: code 1 does not settle a number the readers disagreed on."""
    result = confirmed_by_sunat(_reading({name: _ocr("1", flag="conflict")}))

    assert result.fields[name] == Field("1", "sunat", FULL_CONFIDENCE, "conflict")


def test_without_sunat_drops_the_proof_to_no_confidence_and_keeps_a_conflict() -> None:
    """R-4.4, D246: a lost proof is low confidence, not a new conflict."""
    edited = _reading({**_found().fields, "total": _user("1.00")})

    result = without_sunat(edited, {"total"})

    assert result.fields["serie"] == Field("serie-value", "ocr", 0.0)
    assert result.fields["numero"] == Field("numero-value", "ocr", 0.0, "conflict")
    assert result.fields["total"] == _user("1.00")


def test_without_sunat_then_code_1_adds_no_conflict_to_the_pair() -> None:
    """R-4.4, D246: after an edit of the total, the pair carries only what it had."""
    clean = confirmed_by_sunat(_reading({name: _ocr(f"{name}-value") for name in REQUIRED}))
    edited = _reading({**clean.fields, "total": _user("1.00")})

    result = confirmed_by_sunat(without_sunat(edited, {"total"}))

    assert (result.fields["serie"].flag, result.fields["numero"].flag) == (None, None)


def test_without_sunat_after_a_numero_edit_clears_the_pair() -> None:
    """R-4.4, D246: a new number drops the pair's conflict, so SUNAT can clear it."""
    found = _found()
    edited = _reading({**found.fields, "serie": _ocr("F001", flag="conflict"), "numero": _user("124")})

    result = confirmed_by_sunat(without_sunat(edited, {"numero"}))

    assert (result.fields["serie"].flag, result.fields["numero"].flag) == (None, None)
