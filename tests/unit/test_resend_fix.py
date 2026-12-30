"""Unit tests for what a resent document may correct in a filed receipt (D264, BR-E04)."""

from __future__ import annotations

from decimal import Decimal

import pytest

from invoicebot.extract.fields import Field, Reading
from invoicebot.pipeline.resend_fix import Correction, correction

THRESHOLD = 0.8
RATES = (Decimal("0.18"),)


def _fix(stored: Reading, new: Reading) -> Correction | None:
    return correction(stored, new, THRESHOLD, RATES)


def _reading(source: str = "pdf", **values: str) -> Reading:
    """Build a reading of one receipt; ``values`` add or replace fields."""
    base = {
        "ruc_emisor": "20000000001",
        "tipo": "01",
        "serie": "E001",
        "numero": "138",
        "total": "198.00",
    }
    fields = {
        name: Field(value=value, source="pdf", confidence=1.0) for name, value in {**base, **values}.items()
    }
    if source != "pdf":
        fields = {name: Field(value=f.value, source=source, confidence=1.0) for name, f in fields.items()}  # type: ignore[arg-type]
    return Reading(fields=fields, document_url=None)


def test_an_amount_the_stored_reading_lacks_is_filled_in() -> None:
    """D264: the new read gives a base the stored one has none of."""
    fix = _fix(_reading(igv="30.20"), _reading(base="167.80", igv="30.20"))

    assert fix is not None
    assert fix.changed == ("base",)
    assert fix.reading.value("base") == "167.80"


def test_an_amount_held_differently_is_changed() -> None:
    """D264: icbper 1.00 stored, 0.00 read: the new value replaces it."""
    fix = _fix(_reading(base="179.19", igv="18.81", icbper="1.00"), _reading(icbper="0.00"))

    assert fix is not None
    assert fix.changed == ("icbper",)
    assert fix.reading.value("icbper") == "0.00"


def test_nothing_differs_is_no_correction() -> None:
    """D264: the same amounts leave BR-E04 as it is."""
    assert _fix(_reading(base="179.19"), _reading(base="179.19")) is None


def test_a_different_total_is_no_correction() -> None:
    """D264: another total is another document or a bad read; nothing is overwritten."""
    assert _fix(_reading(base="1.00"), _reading(base="179.19", total="199.00")) is None


def test_a_different_key_field_is_no_correction() -> None:
    """D264: a key field that differs is another document."""
    assert _fix(_reading(), _reading(base="179.19", numero="139")) is None


def test_an_amount_the_new_read_lacks_keeps_its_stored_value() -> None:
    """D264: a missing new amount never blanks a stored one."""
    assert _fix(_reading(base="179.19"), _reading()) is None


def test_an_amount_a_person_or_the_xml_gave_is_never_replaced() -> None:
    """D264: confirmed sources stay."""
    stored = _reading(base="179.19")
    fields = dict(stored.fields)
    fields["base"] = Field(value="179.19", source="xml", confidence=1.0)
    stored = Reading(fields=fields, document_url=None)

    assert _fix(stored, _reading(base="100.00")) is None


def test_an_amount_read_with_doubt_is_not_taken() -> None:
    """D264: a low-confidence or flagged amount never overwrites what was filed."""
    new = _reading(base="179.19")
    fields = dict(new.fields)
    fields["base"] = Field(value="179.19", source="pdf", confidence=0.4)

    assert _fix(_reading(), Reading(fields=fields, document_url=None)) is None


def test_a_zero_against_a_missing_amount_is_no_difference() -> None:
    """D264: an icbper printed 0.00 against none stored does not count."""
    assert _fix(_reading(), _reading(icbper="0.00")) is None


def test_an_amount_that_breaks_the_totals_is_not_taken() -> None:
    """D264, R-2.4: a base that leaves base + IGV off the total is a misread."""
    assert _fix(_reading(igv="18.81"), _reading(base="50.00", igv="18.81")) is None


def test_a_qr_amount_is_never_replaced() -> None:
    """D264: the issuer's QR is a confirmed source."""
    stored = _reading(igv="18.81")
    fields = dict(stored.fields)
    fields["igv"] = Field(value="18.81", source="qr", confidence=1.0)
    stored = Reading(fields=fields, document_url=None)

    assert _fix(stored, _reading(igv="18.00")) is None


def _with_source(reading: Reading, source: str) -> Reading:
    """Return ``reading`` with every field carried from ``source``."""
    fields = {n: Field(value=f.value, source=source, confidence=1.0) for n, f in reading.fields.items()}  # type: ignore[arg-type]
    return Reading(fields=fields, document_url=None)


def test_a_photo_or_model_read_never_replaces_an_amount_from_the_pdf() -> None:
    """D264: a stored PDF amount is replaced only by an equal or stronger source, never by ocr or llm."""
    stored = _reading(base="167.80", igv="30.20")
    for weak in ("ocr", "llm"):
        assert _fix(stored, _with_source(_reading(base="167.79", igv="30.21"), weak)) is None
    assert _fix(stored, _reading(base="167.79", igv="30.21")) is not None


def test_an_amount_from_a_weaker_source_is_replaced_by_the_pdf() -> None:
    """D264: the reverse holds: a stored ocr amount is replaced by the PDF's own read."""
    stored = _with_source(_reading(base="150.00", igv="48.00"), "ocr")
    fix = _fix(stored, _reading(base="167.80", igv="30.20"))
    assert fix is not None
    assert fix.changed == ("base", "igv")


def test_an_equal_source_resend_with_the_same_amounts_is_no_change() -> None:
    """D264: the same amounts from the same source leave the receipt and its row alone."""
    assert _fix(_reading(base="179.19", igv="18.81"), _reading(base="179.19", igv="18.81")) is None


@pytest.mark.parametrize("name", ["icbper", "service_charge", "discounts", "-0.00"])
def test_a_negative_amount_is_refused(name: str) -> None:
    """D264: a negative charge or discount (even minus zero) is never taken; the sums below would pass."""
    stored = _reading(base="167.80", igv="30.20")
    if name == "-0.00":
        assert (
            _fix(
                _reading(base="167.80", igv="30.20", icbper="1.00"),
                _reading(base="167.80", igv="30.20", icbper="-0.00"),
            )
            is None
        )
    elif name == "discounts":
        assert _fix(stored, _reading(base="167.80", igv="30.20", discounts="-5.00", icbper="-5.00")) is None
    else:
        other = "icbper" if name == "service_charge" else "service_charge"
        assert _fix(stored, _reading(base="167.80", igv="30.20", **{name: "-5.00", other: "5.00"})) is None


def test_a_correction_that_breaks_the_igv_rate_is_refused() -> None:
    """D264, R-2.4: base and a charge change so IGV is no longer 18% of base: the old amounts stay."""
    stored = _reading(base="167.80", igv="30.20")
    assert _fix(stored, _reading(base="84.00", igv="30.20", service_charge="83.80")) is None


def test_an_amount_above_the_total_is_refused() -> None:
    """D264: charges and discounts that cancel out each other do not re-split the total."""
    stored = _reading(base="167.80", igv="30.20")
    assert _fix(stored, _reading(base="167.80", igv="30.20", icbper="10000.00", discounts="10000.00")) is None


def test_a_correction_without_base_or_igv_is_refused() -> None:
    """D264, R-2.4: with base or IGV missing the totals check bounds nothing, so the old amounts stay."""
    assert _fix(_reading(), _reading(icbper="1.00")) is None
    assert _fix(_reading(base="179.19"), _reading(base="179.19", icbper="1.00")) is None
