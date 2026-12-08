"""The ``✓ ✗ ?`` comparison of a document with what was noted (R-E16, R-E17)."""

from __future__ import annotations

import pytest

from invoicebot.modules.exports import checks


def _marks(text: str, expected: dict[str, str]) -> list[tuple[str, str | None]]:
    return [(check.mark, check.found) for check in checks.compare(text, expected)]


@pytest.mark.parametrize("written", ["ABCU1234567", "abcu 123456-7", "ABCU-1234567."])
def test_spaces_hyphens_and_capitals_do_not_count(written: str) -> None:
    """R-E16: codes are compared without spaces or hyphens and in capitals."""
    assert _marks(f"Contenedor {written}", {"container": "ABCU1234567"}) == [("✓", None)]


def test_a_different_container_is_wrong_with_what_was_found() -> None:
    """R-E16: another value of the same shape is ``✗``."""
    assert _marks("Contenedor: XYZU7654321", {"container": "ABCU1234567"}) == [("✗", "XYZU7654321")]


def test_no_container_shaped_text_is_unread() -> None:
    """R-E16: neither the value nor another one is ``?``."""
    assert _marks("Guía de remisión 20000000001", {"container": "ABCU1234567"}) == [("?", None)]


def test_two_containers_with_the_expected_one_is_right() -> None:
    """R-E16: found in the text is enough."""
    assert _marks("XYZU7654321 y ABCU1234567", {"container": "ABCU1234567"}) == [("✓", None)]


def test_the_other_plate_of_the_guide_is_not_a_different_one() -> None:
    """R-E17: a trailer read in the text does not make the tractor plate wrong."""
    expected = {"plate_tractor": "AAA-111", "plate_trailer": "BBB-222"}

    assert _marks("Carreta BBB-222", expected) == [("?", None), ("✓", None)]


def test_numbers_of_a_guide_are_not_plates() -> None:
    """R-E16: its own number and the DAM have another shape."""
    text = "T001-00000012 EG07-00000012 DAM 118-2027-40-012345"

    assert _marks(text, {"plate_tractor": "AAA-111"}) == [("?", None)]


@pytest.mark.parametrize(
    ("noted", "written", "mark"),
    [("HL12345", "HL12346", "✗"), ("123456", "654321", "?"), ("L200", "L300", "?")],
)
def test_only_a_seal_with_a_shape_of_its_own_can_be_wrong(noted: str, written: str, mark: str) -> None:
    """R-E16: digits alone, or a very short seal, are never taken as another seal."""
    assert [c.mark for c in checks.compare(f"Precinto {written}", {"seal_line": noted})] == [mark]


def test_an_empty_read_is_all_unread() -> None:
    """R-E16: a photo with no text."""
    expected = {"container": "ABCU1234567", "dam": "118-2027-40-012345", "driver_licence": "Q00000001"}

    assert [c.mark for c in checks.compare("", expected)] == ["?", "?", "?"]


@pytest.mark.parametrize(
    ("text", "number"),
    [("GUÍA EG07 - 12", "EG07-00000012"), ("t001-N° 00000345", "T001-00000345"), ("RUC 20000000001", None)],
)
def test_the_guide_number_is_read(text: str, number: str | None) -> None:
    """R-E17: the guide's number is read when it is there."""
    assert checks.guide_number(text) == number
