"""Tests for confirming OCR fields the ticket itself backs (D216)."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest

from invoicebot.extract.corroborate import DERIVED_CONFIDENCE, corroborate
from invoicebot.extract.fields import CARD_TOTAL, FULL_CONFIDENCE, SUB_TOTAL, Field, Flag, Reading, Source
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
    """D216, D223: without igv no amount is confirmed; the igv derived from the other two stays doubtful."""
    reading = _amounts(igv=None)

    result = corroborate(reading, RATES)

    assert result.fields["total"].confidence == OCR_CONFIDENCE
    assert result.fields["base"].confidence == OCR_CONFIDENCE
    assert result.fields["igv"] == Field("17.20", "ocr", DERIVED_CONFIDENCE, "inferred")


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


def test_untrusted_qr_total_still_confirms_the_ocr_amounts() -> None:
    """D216, D224: an inferred QR total at 0.9 that agrees confirms the OCR base and igv; it stays as read."""
    qr_total = Field(value="112.80", source="qr", confidence=0.9, flag="inferred")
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
    """D223: a sub total of 90.00 does not fit total 100.00 and igv 15.25: the base is derived, not taken."""
    reading = _reading(total=_ocr("100.00"), igv=_ocr("15.25"), **{SUB_TOTAL: _ocr("90.00")})

    result = corroborate(reading, RATES)

    assert result.fields["base"] == Field("84.75", "ocr", DERIVED_CONFIDENCE, "inferred")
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
    """D223: with no sub total hint, nothing to confirm and nothing to derive, the same reading returns."""
    reading = _reading(total=_ocr("100.00"), igv=_ocr("30.00"))

    assert corroborate(reading, RATES) is reading


DERIVE_RATES = (Decimal("0.18"), Decimal("0.10"))


def _field(value: str, source: Source = "qr", confidence: float = 1.0) -> Field:
    """Return a field with the given source and confidence."""
    return Field(value=value, source=source, confidence=confidence)


def test_missing_base_is_derived_from_total_and_igv() -> None:
    """D223, D224: total 100.00 minus igv 15.25 fills base 84.75, inferred, doubtful, qr."""
    reading = _reading(total=_field("100.00"), igv=_field("15.25"))

    result = corroborate(reading, DERIVE_RATES)

    assert result.fields["base"] == Field(
        value="84.75", source="qr", confidence=DERIVED_CONFIDENCE, flag="inferred"
    )


def test_missing_igv_takes_the_weaker_inputs_source() -> None:
    """D223, D224: total 110.00 (qr) minus base 100.00 (ocr, 0.7) fills igv 10.00, doubtful, ocr."""
    reading = _reading(total=_field("110.00"), base=_field("100.00", "ocr", 0.7))

    result = corroborate(reading, DERIVE_RATES)

    assert result.fields["igv"] == Field(
        value="10.00", source="ocr", confidence=DERIVED_CONFIDENCE, flag="inferred"
    )


def test_derived_pair_off_every_rate_fills_nothing() -> None:
    """D223: igv 30.00 on total 100.00 leaves base 70.00, a 42.9% rate, so nothing is filled."""
    reading = _reading(total=_field("100.00"), igv=_field("30.00"))

    assert corroborate(reading, DERIVE_RATES) is reading


def test_charge_that_breaks_the_rate_fills_nothing() -> None:
    """D223, D224: service_charge 5.00 makes the derived base 79.75, off the rate, so nothing is filled."""
    reading = _reading(total=_field("100.00"), igv=_field("15.25"), service_charge=_field("5.00"))

    assert corroborate(reading, DERIVE_RATES) is reading


def test_zero_discounts_do_not_block_the_derivation() -> None:
    """D223: a discounts line of 0.00 is no discount, so base is still filled."""
    reading = _reading(total=_field("100.00"), igv=_field("15.25"), discounts=_field("0.00"))

    assert corroborate(reading, DERIVE_RATES).fields["base"].value == "84.75"


def test_base_and_igv_both_missing_fill_nothing() -> None:
    """D223: with only the total read there is nothing to subtract from it."""
    reading = _reading(total=_field("100.00"))

    assert corroborate(reading, DERIVE_RATES) is reading


def test_all_three_read_are_not_touched_by_the_derivation() -> None:
    """D223: a complete trio that does not add up stays as read and the same reading comes back."""
    reading = _reading(total=_field("100.00"), base=_field("80.00"), igv=_field("15.25"))

    assert corroborate(reading, DERIVE_RATES) is reading


@pytest.mark.parametrize(
    ("total", "igv"),
    [("110.50", "10.00"), ("118.50", "18.00")],
    ids=["unread-icbper-at-10", "unread-icbper-at-18"],
)
def test_derived_base_off_the_rate_by_more_than_a_cent_fills_nothing(total: str, igv: str) -> None:
    """D223: an unread S/0.50 ICBPER puts total minus igv 0.05 or more off the rate: no base is filled."""
    reading = _reading(total=_field(total), igv=_field(igv))

    assert corroborate(reading, DERIVE_RATES) is reading


@pytest.mark.parametrize(
    ("total", "igv"),
    [("15.25", "15.25"), ("10.00", "15.25"), ("0.00", "0.00")],
    ids=["zero-base", "negative-base", "zero-total"],
)
def test_derived_base_not_positive_fills_nothing(total: str, igv: str) -> None:
    """D223: a zero or negative base, or a total of 0.00, fills nothing."""
    reading = _reading(total=_field(total), igv=_field(igv))

    assert corroborate(reading, DERIVE_RATES) is reading


@pytest.mark.parametrize(
    ("fields", "name", "value", "source"),
    [
        (
            {
                "total": _field("30.90"),
                "igv": _field("4.56"),
                "service_charge": _field("1.01", "ocr", 0.7),
            },
            "base",
            "25.33",
            "ocr",
        ),
        (
            {
                "total": _field("35.90", "ocr", 0.9),
                "base": _field("28.05", "ocr", 0.8),
                "service_charge": _field("2.80", "ocr", 0.6),
            },
            "igv",
            "5.05",
            "ocr",
        ),
        (
            {"total": _field("95.00"), "igv": _field("15.25"), "discounts": _field("5.00")},
            "base",
            "84.75",
            "qr",
        ),
        (
            {"total": _field("118.50"), "igv": _field("18.00"), "icbper": _field("0.50", "ocr", 0.85)},
            "base",
            "100.00",
            "ocr",
        ),
        (
            {"total": _field("118.00"), "igv": _field("18.00"), "discounts": _field("0.00", "ocr", 0.3)},
            "base",
            "100.00",
            "qr",
        ),
    ],
    ids=[
        "base-after-charge",
        "igv-after-charge",
        "base-after-discount",
        "base-after-icbper",
        "zero-discount-ignored",
    ],
)
def test_derivation_counts_charges_and_discounts(
    fields: dict[str, Field], name: str, value: str, source: Source
) -> None:
    """D224: the missing member is total minus the other and charges, plus discounts; doubtful."""
    derived = corroborate(_reading(**fields), DERIVE_RATES).fields[name]

    assert (derived.value, derived.flag, derived.source, derived.confidence) == (
        value,
        "inferred",
        source,
        DERIVED_CONFIDENCE,
    )


def test_discount_that_breaks_the_rate_fills_nothing() -> None:
    """D224: discounts 10.00 give base 94.75, off every rate (17.06 at 18%), so nothing is filled."""
    reading = _reading(total=_field("100.00"), igv=_field("15.25"), discounts=_field("10.00"))

    assert corroborate(reading, DERIVE_RATES) is reading


@pytest.mark.parametrize("name", ["service_charge", "icbper", "discounts"])
def test_unparseable_charge_or_discount_fills_nothing(name: str) -> None:
    """D224: a charge or discount read with no parseable amount blocks the derivation; never zero."""
    reading = _reading(total=_field("118.00"), igv=_field("18.00"), **{name: _field("2.8O", "ocr", 0.9)})

    assert "base" not in corroborate(reading, DERIVE_RATES).fields


@pytest.mark.parametrize("total", ["112.81", "112.85"])
def test_amounts_off_by_cents_confirm_nothing(total: str) -> None:
    """R-2.4: corroboration needs the sum to the cent."""
    reading = _amounts(total=total)

    assert corroborate(reading, RATES) is reading


def test_card_line_keeps_the_total_confirmed_when_the_sum_is_a_cent_off() -> None:
    """R-2.4: the card line confirms the total on its own; base and igv stay as read."""
    reading = _amounts(total="112.81")
    reading = _reading(**reading.fields, **{CARD_TOTAL: _ocr("112.81")})

    result = corroborate(reading, RATES)

    assert result.fields["total"].confidence == FULL_CONFIDENCE
    assert result.fields["base"].confidence == OCR_CONFIDENCE
