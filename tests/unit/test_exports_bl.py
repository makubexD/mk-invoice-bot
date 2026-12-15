"""The bill of lading draft against the operation (R-E27). Synthetic data only."""

from __future__ import annotations

import time
from dataclasses import replace
from decimal import Decimal

import pytest

from invoicebot.modules.exports import bl

_WANTED = bl.Wanted(
    consignee="Empresa Ejemplo S.A.C.",
    loading_port="CALLAO",
    destination_port="Port Everglades",
    codes={"container": "MSKU1234565", "seal_customs": "AB12345", "seal_line": "ML-778899"},
    lines=(bl.Line("Agua 625ml", Decimal(400)), bl.Line("Gaseosa cola", Decimal(800))),
    pallets=20,
    weight_kg=Decimal(24500),
    tare_kg=Decimal(3900),
)
_DRAFT = """BILL OF LADING - DRAFT
CONSIGNEE: EMPRESA EJEMPLO SAC
PORT OF LOADING: CALLAO    PORT OF DISCHARGE: PORT EVERGLADES
CONTAINER MSKU 123456-5  SEALS AB12345 / ML778899
20 PALLETS   TOTAL 1,200 CASES
400 CASES AGUA 625ML
800 CASES GASEOSA COLA
GROSS WEIGHT: 24,500.000 KGS
TARE: 3,900 KGS
"""


def _marks(text: str, wanted: bl.Wanted = _WANTED) -> dict[str, str]:
    return {check.field: check.mark for check in bl.compare(text, wanted)}


def test_compare_draft_like_the_operation_marks_everything_right() -> None:
    """R-E27: every value that was noted is found."""
    marks = _marks(_DRAFT)

    assert set(marks.values()) == {"✓"}
    assert set(marks) == {
        "consignee",
        "loading_port",
        "destination_port",
        "container",
        "seal_customs",
        "seal_line",
        "pallets",
        "cases",
        "line_1",
        "line_2",
        "weight",
        "tare",
    }


@pytest.mark.parametrize(
    ("old", "new", "field", "found"),
    [
        ("24,500.000", "24,590.000", "weight", "24,590"),
        ("TARE: 3,900", "TARE: 3,700", "tare", "3,700"),
        ("800 CASES GASEOSA", "700 CASES GASEOSA", "line_2", "700"),
        ("TOTAL 1,200", "TOTAL 1,100", "cases", "1,100"),
        ("20 PALLETS", "19 PALLETS", "pallets", "19"),
        ("AB12345", "AB12346", "seal_customs", "AB12346"),
    ],
)
def test_compare_one_other_value_marks_only_that_fact(old: str, new: str, field: str, found: str) -> None:
    """R-E27: the other value is shown, a weight off by 90 kg included."""
    checked = {check.field: check for check in bl.compare(_DRAFT.replace(old, new), _WANTED)}

    assert (checked[field].mark, checked[field].found) == ("✗", found)
    assert [name for name, check in checked.items() if check.mark != "✓"] == [field]


def test_compare_swapped_line_counts_marks_both_lines_wrong() -> None:
    """R-E27: a line's cases are the ones next to its description."""
    swapped = _DRAFT.replace("400 CASES AGUA", "800 CASES AGUA").replace("800 CASES GAS", "400 CASES GAS")

    marks = _marks(swapped)

    assert (marks["line_1"], marks["line_2"]) == ("✗", "✗")


def test_compare_cases_on_the_row_below_its_description_are_found() -> None:
    """R-E27: a table may write the count under the description."""
    below = _DRAFT.replace("400 CASES AGUA 625ML", "AGUA 625ML\n400 CASES")

    assert _marks(below)["line_1"] == "✓"


def test_compare_longer_description_does_not_answer_for_the_shorter() -> None:
    """R-E27: "Agua 625ml con gas" is not "Agua 625ml"."""
    wanted = replace(
        _WANTED,
        lines=(bl.Line("Agua 625ml", Decimal(400)), bl.Line("Agua 625ml con gas", Decimal(800))),
    )
    draft = _DRAFT.replace("800 CASES GASEOSA COLA", "800 CASES AGUA 625ML CON GAS")
    draft = draft.replace("400 CASES", "300 CASES")

    marks = _marks(draft, wanted)

    assert (marks["line_1"], marks["line_2"]) == ("✗", "✓")


@pytest.mark.parametrize(
    ("old", "field"),
    [
        ("GASEOSA COLA", "line_2"),
        ("EMPRESA EJEMPLO SAC", "consignee"),
        ("PORT EVERGLADES", "destination_port"),
    ],
)
def test_compare_text_that_is_not_found_is_unread_not_wrong(old: str, field: str) -> None:
    """R-E27: a description or a name written otherwise is ``?``, never ``✗``."""
    assert _marks(_DRAFT.replace(old, "SOMETHING ELSE"))[field] == "?"


def test_compare_empty_draft_marks_everything_unread() -> None:
    """R-E27: a photo that gave nothing says nothing is wrong or right."""
    assert set(_marks("").values()) == {"?"}


def test_compare_fact_never_noted_is_not_checked() -> None:
    """R-E27: with no pallets, weight or tare noted there is nothing to compare."""
    wanted = replace(_WANTED, destination_port=None, pallets=None, weight_kg=None, tare_kg=None)

    assert not {"destination_port", "pallets", "weight", "tare"} & set(_marks(_DRAFT, wanted))


def test_compare_weight_label_is_read_from_the_digit_before_each_weight() -> None:
    """A TARE label ends at the digit before the next number: the cargo weight after it still counts."""
    text = "TARE 3,900 KGS GROSS 24,500 KGS"
    assert _marks(text, replace(_WANTED, tare_kg=None))["weight"] == "✓"
    assert _marks("TARE 24,500 KGS", replace(_WANTED, tare_kg=None))["weight"] == "?"


def test_compare_one_very_long_row_of_weights_is_read_at_once() -> None:
    """A PDF text with no line breaks must not make each weight rescan the whole row."""
    started = time.monotonic()
    marks = _marks("1 KGS " * 20000 + "GROSS WEIGHT 24,500 KGS")
    assert marks["weight"] == "✓"
    assert time.monotonic() - started < 15


@pytest.mark.parametrize(
    ("printed", "value"),
    [
        ("1.500", "1500"),
        ("1,500", "1500"),
        ("1.500,25", "1500.25"),
        ("1,500.25", "1500.25"),
        ("1.500.000", "1500000"),
        ("12.5", "12.5"),
        ("1.5", "1.5"),
        ("0.500", "0.500"),
        ("2.500", "2500"),
    ],
)
def test_number_reads_spanish_and_english_thousands(printed: str, value: str) -> None:
    """R-E27: a dot and exactly three digits is thousands; the case count is the whole printed number."""
    assert bl._counts(bl._CASES, f"{printed} CAJAS") == [Decimal(value)]


def test_compare_spanish_dot_thousands_in_the_totals_match() -> None:
    """R-E27: "1.200 CAJAS" is 1200, not 1.2, so the total is not marked wrong."""
    draft = _DRAFT.replace("1,200", "1.200").replace("24,500.000", "24.500,000")
    checked = {check.field: check for check in bl.compare(draft, _WANTED)}

    assert (checked["cases"].mark, checked["weight"].mark) == ("✓", "✓")


def test_compare_full_width_digits_read_like_ascii_ones() -> None:
    """R-E27: a draft typed with full-width digits is read, not left unread."""
    draft = _DRAFT.replace("20 PALLETS", "２０ PALLETS")

    assert {check.field: check for check in bl.compare(draft, _WANTED)}["pallets"].mark == "✓"
