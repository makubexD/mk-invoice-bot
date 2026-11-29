"""Tests for confirming OCR fields the ticket itself backs (D216)."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest

from invoicebot.extract.corroborate import corroborate
from invoicebot.extract.fields import CARD_TOTAL, FULL_CONFIDENCE, SUB_TOTAL, Field, Flag, Reading
from invoicebot.extract.parsing_rules import load_rules

OCR_CONFIDENCE = 0.6
RULES = Path(__file__).resolve().parents[2] / "config" / "parsing_rules.yaml"
RATES = (Decimal("0.18"),)


def _ocr(value: str, flag: Flag | None = None) -> Field:
    """Return an OCR field below full confidence."""
    return Field(value=value, source="ocr", confidence=OCR_CONFIDENCE, flag=flag)


def _reading(**fields: Field) -> Reading:
    """Return a reading holding ``fields``."""
    return Reading(fields=fields, document_url=None)


def _amounts(total: str = "112.80", base: str = "95.60", igv: str | None = "17.20") -> Reading:
    """Return a reading with OCR total, base and (when given) igv."""
    fields = {"total": _ocr(total), "base": _ocr(base)}
    if igv is not None:
        fields["igv"] = _ocr(igv)
    return Reading(fields=fields, document_url=None)


def test_amounts_that_add_up_at_the_rate_are_confirmed() -> None:
    """D216: 95.60 + 17.20 = 112.80 at 18% confirms total, base and igv at full confidence."""
    result = corroborate(_amounts(), RATES)

    for name in ("total", "base", "igv"):
        assert result.fields[name] == Field(
            value=_amounts().fields[name].value, source="ocr", confidence=FULL_CONFIDENCE
        )


def test_amounts_off_by_one_confirm_nothing() -> None:
    """D216: a sum off by 1.00 leaves every confidence as read and returns the same reading."""
    reading = _amounts(total="113.80")

    assert corroborate(reading, RATES) is reading


def test_missing_igv_confirms_nothing() -> None:
    """D216: without igv there is nothing to compare, so no amount is confirmed."""
    reading = _amounts(igv=None)

    assert corroborate(reading, RATES) is reading


def test_all_zero_amounts_confirm_nothing() -> None:
    """D216: a total of 0.00 with base and IGV at 0.00 adds up at any rate, so nothing is confirmed."""
    reading = _amounts(total="0.00", base="0.00", igv="0.00")

    assert corroborate(reading, RATES) is reading


def test_confirmed_conflict_field_keeps_its_conflict_flag() -> None:
    """D216: a field the passes disagree on stays flagged ``conflict`` when its amounts confirm it."""
    reading = _reading(total=_ocr("112.80", flag="conflict"), base=_ocr("95.60"), igv=_ocr("17.20"))

    total = corroborate(reading, RATES).fields["total"]

    assert (total.confidence, total.flag) == (FULL_CONFIDENCE, "conflict")


def test_qr_total_keeps_its_source_and_confidence() -> None:
    """D216: a QR total stays `qr` at its own confidence while the OCR base and igv are confirmed."""
    qr_total = Field(value="112.80", source="qr", confidence=0.95)
    reading = _reading(total=qr_total, base=_ocr("95.60"), igv=_ocr("17.20"))

    result = corroborate(reading, RATES)

    assert result.fields["total"] == qr_total
    assert result.fields["base"].confidence == FULL_CONFIDENCE
    assert result.fields["igv"].confidence == FULL_CONFIDENCE


def test_tipo_read_from_header_matching_serie_is_confirmed() -> None:
    """D216: header `01` with serie F001 confirms tipo at full confidence."""
    result = corroborate(_reading(tipo=_ocr("01"), serie=_ocr("F001")), RATES)

    assert result.fields["tipo"] == Field(value="01", source="ocr", confidence=FULL_CONFIDENCE)


@pytest.mark.parametrize(
    ("tipo", "flag"),
    [("01", "inferred"), ("03", None)],
    ids=["inferred-from-serie", "header-disagrees-with-serie"],
)
def test_tipo_not_backed_by_the_serie_is_not_confirmed(tipo: str, flag: Flag | None) -> None:
    """D216: an inferred tipo, or header `03` with serie F001, keeps its confidence."""
    reading = _reading(tipo=_ocr(tipo, flag), serie=_ocr("F001"))

    assert corroborate(reading, RATES) is reading


def test_card_line_equal_to_total_confirms_it_and_is_dropped() -> None:
    """D216: `VISA 112.80` against a total of 112.80 read at 0.5 confirms total, and card_total is dropped."""
    total = Field(value="112.80", source="ocr", confidence=0.5)
    reading = _reading(total=total, card_total=_ocr("112.80"))

    result = corroborate(reading, RATES)

    assert result.fields == {"total": Field(value="112.80", source="ocr", confidence=FULL_CONFIDENCE)}


def test_card_line_unequal_to_total_confirms_nothing_but_is_dropped() -> None:
    """D216: `TARJETA 100.00` against a total of 112.80 leaves the total's confidence as read."""
    total = Field(value="112.80", source="ocr", confidence=0.5)
    reading = _reading(total=total, card_total=_ocr("100.00"))

    result = corroborate(reading, RATES)

    assert result.fields == {"total": total}


def test_no_card_line_leaves_the_reading_unchanged() -> None:
    """D216: without a card line the same reading comes back."""
    reading = _reading(total=_ocr("112.80"))

    assert corroborate(reading, RATES) is reading


def test_parsing_rules_file_names_the_card_total_keywords() -> None:
    """D216: the shipped rules file loads and matches the card lines."""
    patterns = load_rules(RULES).amount_patterns[CARD_TOTAL]

    for line in ("VISA 112.80", "TARJETA 100.00", "MASTER CARD 5.00"):
        assert any(pattern.search(line) for pattern in patterns)


def test_sub_total_becomes_the_missing_base_when_the_amounts_add_up() -> None:
    """D223: total 100.00, igv 15.25 and sub total 84.75 give base 84.75, all three at full confidence."""
    reading = _reading(total=_ocr("100.00"), igv=_ocr("15.25"), **{SUB_TOTAL: _ocr("84.75")})

    result = corroborate(reading, RATES)

    assert SUB_TOTAL not in result.fields
    for name, value in (("total", "100.00"), ("base", "84.75"), ("igv", "15.25")):
        assert result.fields[name] == Field(value=value, source="ocr", confidence=FULL_CONFIDENCE)


def test_sub_total_that_does_not_add_up_is_dropped() -> None:
    """D223: a sub total of 90.00 does not fit total 100.00 and igv 15.25, so no base appears."""
    reading = _reading(total=_ocr("100.00"), igv=_ocr("15.25"), **{SUB_TOTAL: _ocr("90.00")})

    result = corroborate(reading, RATES)

    assert "base" not in result.fields
    assert SUB_TOTAL not in result.fields
    assert result.fields["total"].confidence == OCR_CONFIDENCE
    assert result.fields["igv"].confidence == OCR_CONFIDENCE


def test_sub_total_never_replaces_a_read_base() -> None:
    """D223: a base that was read stays as read and the sub total hint is dropped."""
    reading = _reading(
        total=_ocr("100.00"), base=_ocr("84.75"), igv=_ocr("15.25"), **{SUB_TOTAL: _ocr("90.00")}
    )

    result = corroborate(reading, RATES)

    assert result.fields["base"].value == "84.75"
    assert SUB_TOTAL not in result.fields


def test_no_sub_total_and_nothing_confirmed_returns_the_same_reading() -> None:
    """D223: without a sub total hint and with nothing to confirm, the very same reading comes back."""
    reading = _reading(total=_ocr("100.00"), igv=_ocr("15.25"))

    assert corroborate(reading, RATES) is reading
