"""The ``✓ ✗ ?`` comparison of a document with what was noted (R-E16, R-E17)."""

from __future__ import annotations

import time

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
    ("noted", "written", "found"),
    [
        ("HL12345", "HL12346", "HL12346"),
        ("123456", "Precinto 654321", "654321"),
        ("123456", "PRECINTO DE LÍNEA N° 654321.", "654321"),
        ("123456", "Precinto 1: 654321", "654321"),
        ("123456", "Precintos:\n654321", "654321"),
        ("123456", "Seal No. 654321", "654321"),
        ("L200", "Precinto aduana: L300", "L300"),
        ("123456", "Precinto aduanero: 654321", "654321"),
        ("123456", "PRECINTO SUNAT 654321", "654321"),
        ("123456", "Precinto de seguridad:\r\n\r\n654321", "654321"),
        ("123456", "Precinto línea naviera: 654321", "654321"),
        ("123456", "Precintos aduana y línea: 654321", "654321"),
        ("123456", "SEAL NO 654321", "654321"),
        ("123456", "Seal Number: 654321", "654321"),
        ("123456", "Seal(s): 654321", "654321"),
        ("123456", "Precinto N.º\xa0654321", "654321"),
        ("123456", "Precinto N° 1: 654321", "654321"),
    ],
)
def test_another_seal_is_wrong(noted: str, written: str, found: str) -> None:
    """R-E16: a mixed seal anywhere; digits or a short one after a seal label."""
    assert _marks(written, {"seal_line": noted}) == [("✗", found)]


@pytest.mark.parametrize(
    "text",
    ["654321", "Teléfono 654321", "Precinto del contenedor. RUC 654321", "Precinto: 12/12/2026"],
)
def test_digits_without_a_seal_label_are_not_another_seal(text: str) -> None:
    """R-E16: a date or a phone number is never taken as a seal."""
    assert _marks(text, {"seal_line": "123456"}) == [("?", None)]


def test_the_second_seal_after_one_label_is_checked() -> None:
    """R-E16: "Precintos: a / b" reads both."""
    expected = {"seal_customs": "111111", "seal_line": "222222"}

    assert _marks("Precintos: 111111 / 999999", expected) == [("✓", None), ("✗", "999999")]


def test_the_seals_after_a_dash_are_read() -> None:
    """R-E16: "Precintos: a - b" reads both."""
    expected = {"seal_customs": "111111", "seal_line": "222222"}

    assert _marks("Precintos: 111111 - 999999", expected) == [("✓", None), ("✗", "999999")]


@pytest.mark.parametrize("text", ["PRECINTO" + " \t" * 20_000 + "!", "SEAL" + " " * 40_000 + "Y !"])
def test_a_padded_label_is_read_at_once(text: str) -> None:
    """R-E16: file text is untrusted, so the label pattern must not backtrack on blanks."""
    started = time.monotonic()

    assert _marks(text, {"seal_line": "123456"}) == [("?", None)]
    assert time.monotonic() - started < 1


def test_another_tax_id_is_still_told_apart() -> None:
    """R-E24: a tax id of letters and digits needs no label."""
    assert _marks("DE123456780", {"tax_id": "DE123456789"}) == [("✗", "DE123456780")]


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


@pytest.mark.parametrize("word", ["no se", "luego", "not yet", "pending", "ya te paso"])
def test_a_document_number_needs_a_digit(word: str) -> None:
    """R-E24: words typed where a number is asked are no number."""
    assert checks.doc_number(word) is None
