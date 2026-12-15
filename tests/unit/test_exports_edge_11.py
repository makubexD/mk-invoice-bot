"""R-E24, R-E25: a typed document number is normalised like a read one (edge review 11)."""

from __future__ import annotations

from decimal import Decimal

import pytest

from invoicebot.kernel.export_amounts import net_of
from invoicebot.modules.exports import checks

D = Decimal


@pytest.mark.parametrize(
    ("text", "number"),
    [
        ("f001 - 12", "F001-12"),
        ("F001 12", "F001-12"),
        ("F001-12", "F001-12"),
        ("  e001\t-  00000012 ", "E001-00000012"),
        ("F00112", "F00112"),
        ("12345678", "12345678"),
        ("INV2024001", "INV2024001"),
        ("F001\n12", "F001-12"),
        ("AB", None),
        ("", None),
    ],
)
def test_a_typed_document_number_has_one_spelling(text: str, number: str | None) -> None:
    """R-E24: a typed number is stored as SERIE-NUMBER however it was spaced."""
    assert checks.doc_number(text) == number


def test_a_typed_number_with_spaces_is_the_same_document_as_the_read_one() -> None:
    """R-E25: the invoice read as F001-00000012 and typed as ``F001 - 12`` count once."""
    typed = checks.doc_number("F001 - 12")
    assert typed is not None
    assert net_of([("invoice", "F001-00000012", D(100)), ("invoice", typed, D(100))]) == D(100)
