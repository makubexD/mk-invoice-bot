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
