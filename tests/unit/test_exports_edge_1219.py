"""Edge input to exports: full stops, words around a number, "Inspección: NO"."""

from __future__ import annotations

import pytest

from invoicebot.modules.exports import checks, mail_text, unit


@pytest.mark.parametrize("typed", ["123456.", "123456 ."])
def test_a_full_stop_after_a_seal_is_not_part_of_it(typed: str) -> None:
    """R-E22: the seal compares equal to the one a document prints."""
    assert unit._seal(typed) == "123456"


@pytest.mark.parametrize("typed", ["Factura F001-12", "es la F001 12", "no tengo 1"])
def test_words_around_a_document_number_are_refused(typed: str) -> None:
    """R-E24: one document has one spelling."""
    assert checks.doc_number(typed) is None


@pytest.mark.parametrize("line", ["Inspección: NO", "Canal verde. Inspección: no aplica"])
def test_an_inspection_answered_no_is_not_announced(line: str) -> None:
    """R-E32: the forwarder says there is none."""
    assert not mail_text.inspection(line)


@pytest.mark.parametrize(
    "line",
    [
        "Canal rojo: no hay forma de evitarlo",
        "Aforo físico: no se pudo reprogramar",
        "Inspección: no antes del lunes",
        "Inspección: no olvidar llevar los originales",
        "Inspección: NO. Canal rojo: SI",
        "Inspección: SI",
        "Inspección: no, recién el lunes",
        "Inspección: no, la hacen el lunes 9am",
        "Inspección: NO. Será el lunes",
        "Canal rojo: SI. Inspección: no",
    ],
)
def test_an_inspection_is_announced_beside_a_no_that_is_not_an_answer(line: str) -> None:
    """R-E32: an inspection is still announced when "no" belongs to the words around it."""
    assert mail_text.inspection(line)


@pytest.mark.parametrize(
    "line",
    [
        "Inspección física: NO",
        "Inspección aduanera: NO",
        "Inspección - NO",
        "Inspección: ninguna",
        "Inspección: NO, Canal rojo: NO",
        "Inspección: NO. Canal rojo: NO",
        "Inspección: NO; Aforo físico: NO",
        "Canal rojo: NO, Inspección: NO",
        "Inspección: N/A",
        "¿Inspección? No",
    ],
)
def test_an_inspection_answered_no_in_another_word_is_not_announced(line: str) -> None:
    """R-E32: the forwarder says there is none."""
    assert not mail_text.inspection(line)


@pytest.mark.parametrize("typed", ["Guia 345", "fact 12", "dame 5"])
def test_a_word_before_a_number_is_not_a_document_number(typed: str) -> None:
    """R-E24: one document has one spelling."""
    assert checks.doc_number(typed) is None


@pytest.mark.parametrize(
    ("typed", "expected"),
    [("F001-12.", "F001-12"), ("eg07 - 5", "EG07-5"), ("0001-345", "0001-345")],
)
def test_a_document_number_is_written_one_way(typed: str, expected: str) -> None:
    """R-E24: one document has one spelling."""
    assert checks.doc_number(typed) == expected


def test_a_seal_with_words_or_no_digit_is_refused() -> None:
    """R-E22: the seal compares equal to the one a document prints."""
    assert unit._seal("123456!") == "123456"
    assert unit._seal("123456 y .") is None
    assert unit._seal("123456 y.") is None
    assert unit._seal("123456 y") is None
    assert unit._seal("123456Y") == "123456Y"
