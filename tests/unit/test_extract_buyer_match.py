"""Tests for the near-RUC buyer match (D213) and the own buyer's name margin (D216)."""

from __future__ import annotations

from difflib import SequenceMatcher

import pytest

from invoicebot.extract.buyer_match import (
    MAX_BUYER_RUC_DIGIT_DIFFS,
    MIN_NAME_MARGIN,
    match_buyer,
    neighbour_rucs,
    own_match_distance,
)
from invoicebot.extract.fields import Field, Reading
from invoicebot.extract.padron import MIN_BUYER_NAME_RATIO, squash_name
from invoicebot.extract.validate import is_valid_ruc
from invoicebot.store.padron import MAX_PADRON_BATCH

RUC = "20123456789"
NAME = "RK EXPORT PERU S.A.C."
ROUTING = {RUC: NAME}
#: An owner RUC no routing RUC here equals, so the D213 cases keep the hint's source (D216).
OTHER_OWNER_RUC = "20999999990"
NO_NEIGHBOURS: dict[str, str] = {}


def _reading(read_ruc: str | None, read_name: str | None, **extra: Field) -> Reading:
    fields = dict(extra)
    if read_ruc is not None:
        fields["num_doc_adq_unchecked"] = Field(read_ruc, "ocr", 0.9)
    if read_name is not None:
        fields["nombre_adq"] = Field(read_name, "ocr", 0.8)
    return Reading(fields=fields, document_url=None)


def _off(ruc: str, digits: int) -> str:
    """Return ``ruc`` with its first ``digits`` digits changed."""
    return "".join(str((int(c) + 1) % 10) for c in ruc[:digits]) + ruc[digits:]


def test_near_ruc_and_garbled_name_match() -> None:
    """D213: a RUC 2 digits off with a garbled name matches the routing RUC."""
    result = match_buyer(
        _reading(_off(RUC, 2), "RC EXPORT PLRU-S:ADOS"), ROUTING, OTHER_OWNER_RUC, NO_NEIGHBOURS
    )
    assert result.value("num_doc_adq") == RUC
    assert result.value("tipo_doc_adq") == "6"
    assert result.fields["num_doc_adq"].flag == "inferred"
    assert result.fields["num_doc_adq"].source == "ocr"


def test_three_digits_off_matches_four_does_not() -> None:
    """D213: 3 digits off matches, 4 digits off does not."""
    assert (
        match_buyer(_reading(_off(RUC, 3), NAME), ROUTING, OTHER_OWNER_RUC, NO_NEIGHBOURS).value(
            "num_doc_adq"
        )
        == RUC
    )
    assert (
        match_buyer(_reading(_off(RUC, 4), NAME), ROUTING, OTHER_OWNER_RUC, NO_NEIGHBOURS).value(
            "num_doc_adq"
        )
        is None
    )


def test_different_name_does_not_match() -> None:
    """D213: a near RUC with an unrelated name does not match."""
    reading = _reading(_off(RUC, 1), "CORPORACION BARLOVENTO S.A.C.")
    assert match_buyer(reading, ROUTING, OTHER_OWNER_RUC, NO_NEIGHBOURS) is reading


def test_far_ruc_with_exact_name_does_not_match() -> None:
    """D213: the exact name with a RUC 5 digits off does not match."""
    reading = _reading(_off(RUC, 5), NAME)
    assert match_buyer(reading, ROUTING, OTHER_OWNER_RUC, NO_NEIGHBOURS) is reading


def test_two_matching_routing_rucs_give_no_match() -> None:
    """D213: two routing RUCs that both match leave the reading unchanged."""
    reading = _reading(_off(RUC, 1), NAME)
    routing = {RUC: NAME, _off(RUC, 2): NAME}
    assert match_buyer(reading, routing, OTHER_OWNER_RUC, NO_NEIGHBOURS) is reading


def test_existing_buyer_is_unchanged() -> None:
    """D213: a reading with num_doc_adq is returned unchanged."""
    reading = _reading(_off(RUC, 1), NAME, num_doc_adq=Field("20999999999", "ocr", 0.9))
    assert match_buyer(reading, ROUTING, OTHER_OWNER_RUC, NO_NEIGHBOURS) is reading


def test_missing_hint_is_unchanged() -> None:
    """D213: a reading missing either hint is returned unchanged."""
    no_name = _reading(_off(RUC, 1), None)
    no_ruc = _reading(None, NAME)
    assert match_buyer(no_name, ROUTING, OTHER_OWNER_RUC, NO_NEIGHBOURS) is no_name
    assert match_buyer(no_ruc, ROUTING, OTHER_OWNER_RUC, NO_NEIGHBOURS) is no_ruc


def test_inferred_buyer_takes_lower_confidence_and_drops_hints() -> None:
    """D213: the inferred buyer has the lower hint's confidence and the hints are gone."""
    result = match_buyer(_reading(_off(RUC, 1), NAME), ROUTING, OTHER_OWNER_RUC, NO_NEIGHBOURS)
    assert result.fields["num_doc_adq"].confidence == 0.8
    assert result.fields["tipo_doc_adq"].confidence == 0.8
    assert "num_doc_adq_unchecked" not in result.fields
    assert "nombre_adq" not in result.fields


def test_padron_name_without_letters_never_matches() -> None:
    """D213: a padrón name that squashes to nothing cannot vouch for a near RUC."""
    assert (
        match_buyer(_reading(_off(RUC, 1), "RK EXPORT"), {RUC: "-- ."}, OTHER_OWNER_RUC, NO_NEIGHBOURS).value(
            "num_doc_adq"
        )
        is None
    )


def test_accented_padron_name_matches_its_unaccented_read() -> None:
    """D213: accents fold before comparing, so COMPAÑÍA matches an OCR read of COMPANIA."""
    routing = {RUC: "COMPAÑÍA ÑANDÚ S.A.C."}
    assert (
        match_buyer(
            _reading(_off(RUC, 1), "COMPANIA NANDU SAC"), routing, OTHER_OWNER_RUC, NO_NEIGHBOURS
        ).value("num_doc_adq")
        == RUC
    )


def test_issuers_own_ruc_never_matches_as_the_buyer() -> None:
    """D213: a routing RUC equal to the reading's issuer is never inferred as its buyer."""
    reading = _reading(_off(RUC, 1), "RK EXPORT PERU SAC", ruc_emisor=Field(RUC, "ocr", 0.95))
    assert match_buyer(reading, ROUTING, OTHER_OWNER_RUC, NO_NEIGHBOURS).value("num_doc_adq") is None


def test_inferred_buyer_keeps_the_hints_source() -> None:
    """D213: a buyer matched from a PDF text layer's hints keeps source pdf."""
    reading = Reading(
        fields={
            "num_doc_adq_unchecked": Field(_off(RUC, 1), "pdf", 1.0),
            "nombre_adq": Field("RK EXPORT PERU SAC", "pdf", 1.0),
        },
        document_url=None,
    )
    assert match_buyer(reading, ROUTING, OTHER_OWNER_RUC, NO_NEIGHBOURS).fields["num_doc_adq"].source == "pdf"


#: The owner's padrón name and two misreads of it, all synthetic (config/example.yaml).
OWN_NAME = "PERSONA DE EJEMPLO"
READ_TWO_OFF = "PERS0NA DE EJEMPL0"
READ_ONE_OFF = "PERSONA DE EJEMPL0"
WORK_RUC = _off(RUC, 5)
ISSUER_RUC = _off(RUC, 4)


def _ratio(padron_name: str, read_name: str) -> float:
    """Return the name ratio as match_buyer compares it, to check a test's setup."""
    expected = squash_name(padron_name)
    return SequenceMatcher(None, squash_name(read_name)[: len(expected)], expected).ratio()


def _own(read_name: str, neighbour_names: dict[str, str], **extra: Field) -> Field:
    """Return the buyer matched from a near-RUC read of the owner's RUC named ``read_name``."""
    reading = _reading(_off(RUC, 1), read_name, **extra)
    return match_buyer(reading, {RUC: OWN_NAME}, RUC, neighbour_names).fields["num_doc_adq"]


def test_own_ruc_beating_its_neighbours_by_the_margin_is_padron_sourced() -> None:
    """D216: the owner's name at 0.875 against a best neighbour at 0.4 takes source padron and the ratio."""
    neighbours = {_off(RUC, 2): "PEREZ DE OLMOS SAC", _off(RUC, 3): "ASESORES DEL SUR SAC"}
    assert _ratio(OWN_NAME, READ_TWO_OFF) == pytest.approx(0.875)
    assert max(_ratio(name, READ_TWO_OFF) for name in neighbours.values()) == pytest.approx(0.4)
    field = _own(READ_TWO_OFF, neighbours)
    assert (field.value, field.source, field.flag) == (RUC, "padron", "inferred")
    assert field.confidence == pytest.approx(0.875)


def test_own_ruc_with_a_close_neighbour_keeps_the_hints_source() -> None:
    """D216: the owner's name at 0.94 against a neighbour at 0.76 (margin 0.17) stays source ocr."""
    neighbours = {_off(RUC, 2): "PERSONA EJEMPLAR SAC"}
    assert _ratio(OWN_NAME, READ_ONE_OFF) - _ratio("PERSONA EJEMPLAR SAC", READ_ONE_OFF) < MIN_NAME_MARGIN
    field = _own(READ_ONE_OFF, neighbours)
    assert (field.value, field.source, field.confidence, field.flag) == (RUC, "ocr", 0.8, "inferred")


@pytest.mark.parametrize("read_name", [READ_TWO_OFF, "PERS0NA DF EJEMPL0"])
def test_own_ruc_without_neighbours_is_padron_sourced(read_name: str) -> None:
    """D216: with no padrón neighbours, an owner's name ratio over MIN_BUYER_NAME_RATIO takes source padron.

    Under D215 both reads, under 0.9, stayed source ocr; D216 replaces that bar with the margin.
    """
    assert MIN_BUYER_NAME_RATIO <= _ratio(OWN_NAME, read_name) < 0.9
    field = _own(read_name, NO_NEIGHBOURS)
    assert (field.source, field.flag) == ("padron", "inferred")
    assert field.confidence == pytest.approx(_ratio(OWN_NAME, read_name))


def test_work_ruc_match_keeps_the_hints_source_whatever_the_margin() -> None:
    """D216: a routing RUC that is not the owner's stays source ocr, with no neighbour to beat."""
    reading = _reading(_off(WORK_RUC, 1), READ_ONE_OFF)
    field = match_buyer(reading, {WORK_RUC: OWN_NAME}, RUC, NO_NEIGHBOURS).fields["num_doc_adq"]
    assert (field.value, field.source, field.flag) == (WORK_RUC, "ocr", "inferred")


def test_neighbour_rucs_at_one_digit_are_valid_and_exclude_the_read() -> None:
    """D216: the 1-digit neighbours of a RUC all pass the check digit, exclude it and are at most 99."""
    read = _off(RUC, 1)
    found = neighbour_rucs(read, 1)
    assert found
    assert all(is_valid_ruc(ruc) for ruc in found)
    assert read not in found
    assert len(found) <= 99
    assert all(sum(a != b for a, b in zip(ruc, read, strict=True)) == 1 for ruc in found)
    assert found == sorted(found)


def test_neighbour_rucs_at_the_widest_distance_fit_one_padron_batch() -> None:
    """D216: the 3-digit neighbour set fits one padrón lookup, so the pipeline needs one query."""
    assert len(neighbour_rucs(RUC, MAX_BUYER_RUC_DIGIT_DIFFS)) <= MAX_PADRON_BATCH


def test_neighbour_rucs_beyond_the_match_distance_are_refused() -> None:
    """D216: a neighbour distance over MAX_BUYER_RUC_DIGIT_DIFFS raises ValueError."""
    with pytest.raises(ValueError, match="max_diffs must be 0 to 3"):
        neighbour_rucs(RUC, MAX_BUYER_RUC_DIGIT_DIFFS + 1)


@pytest.mark.parametrize("ignored", [ISSUER_RUC, RUC])
def test_issuer_and_owner_among_the_neighbours_are_ignored(ignored: str) -> None:
    """D216: the issuer's or the owner's own RUC in the neighbour set never counts as a rival name."""
    neighbours = {ignored: READ_TWO_OFF}
    field = _own(READ_TWO_OFF, neighbours, ruc_emisor=Field(ISSUER_RUC, "ocr", 0.95))
    assert (field.value, field.source) == (RUC, "padron")


def test_margin_exactly_at_the_bar_counts() -> None:
    """D216: an owner's ratio 0.7 against a neighbour at 0.4 is a margin of exactly 0.3, which counts."""
    own_name, neighbour, read = "ABCDEFGHIJKLMNOPQRST", "ABCDEFGH012345670123", "ABCDEFGHIJKLMNXXXXXX"
    assert (_ratio(own_name, read), _ratio(neighbour, read)) == (0.7, 0.4)
    assert _ratio(own_name, read) - _ratio(neighbour, read) < MIN_NAME_MARGIN, "float rounding undershoots"
    reading = _reading(_off(RUC, 1), read)
    field = match_buyer(reading, {RUC: own_name}, RUC, {_off(RUC, 2): neighbour}).fields["num_doc_adq"]
    assert field.source == "padron"


@pytest.mark.parametrize(
    ("reading", "expected"),
    [
        (_reading(_off(RUC, 2), OWN_NAME), 2),
        (_reading(_off(RUC, 4), OWN_NAME), None),
        (_reading(None, OWN_NAME), None),
        (_reading(_off(RUC, 1), OWN_NAME, num_doc_adq=Field(RUC, "ocr", 0.9)), None),
    ],
)
def test_own_match_distance_counts_the_digits_to_the_owner(reading: Reading, expected: int | None) -> None:
    """D216: the hint's distance to the owner's RUC is given only within MAX_BUYER_RUC_DIGIT_DIFFS."""
    assert own_match_distance(reading, RUC) == expected
