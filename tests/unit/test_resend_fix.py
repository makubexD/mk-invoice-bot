"""Unit tests for what a resent document may correct in a filed receipt (D264, BR-E04)."""

from __future__ import annotations

from invoicebot.extract.fields import Field, Reading
from invoicebot.pipeline.resend_fix import correction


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
    fix = correction(_reading(icbper="1.00"), _reading(base="179.19", icbper="1.00"))

    assert fix is not None
    assert fix.changed == ("base",)
    assert fix.reading.value("base") == "179.19"
    assert fix.reading.value("icbper") == "1.00"


def test_an_amount_held_differently_is_changed() -> None:
    """D264: icbper 1.00 stored, 0.00 read: the new value replaces it."""
    fix = correction(_reading(icbper="1.00"), _reading(icbper="0.00"))

    assert fix is not None
    assert fix.changed == ("icbper",)
    assert fix.reading.value("icbper") == "0.00"


def test_nothing_differs_is_no_correction() -> None:
    """D264: the same amounts leave BR-E04 as it is."""
    assert correction(_reading(base="179.19"), _reading(base="179.19")) is None


def test_a_different_total_is_no_correction() -> None:
    """D264: another total is another document or a bad read; nothing is overwritten."""
    assert correction(_reading(base="1.00"), _reading(base="179.19", total="199.00")) is None


def test_a_different_key_field_is_no_correction() -> None:
    """D264: a key field that differs is another document."""
    assert correction(_reading(), _reading(base="179.19", numero="139")) is None


def test_an_amount_the_new_read_lacks_keeps_its_stored_value() -> None:
    """D264: a missing new amount never blanks a stored one."""
    assert correction(_reading(base="179.19"), _reading()) is None


def test_an_amount_a_person_or_the_xml_gave_is_never_replaced() -> None:
    """D264: confirmed sources stay."""
    stored = _reading(base="179.19")
    fields = dict(stored.fields)
    fields["base"] = Field(value="179.19", source="xml", confidence=1.0)
    stored = Reading(fields=fields, document_url=None)

    assert correction(stored, _reading(base="100.00")) is None
