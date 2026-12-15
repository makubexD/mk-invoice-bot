"""R-Q67, R-C11: a document number of zero is no number; category names fold width and spacing."""

from __future__ import annotations

import pytest

from invoicebot.modules.catalog.parties import category_key
from invoicebot.modules.purchases.screens_invoice import doc_number


@pytest.mark.parametrize("text", ["F001-0", "F001-000", "F001-00000000", "f001 - 0"])
def test_a_document_number_of_zero_is_not_read(text: str) -> None:
    """R-Q67: it is asked again, never stored or looked up as number 0."""
    assert doc_number(text) is None


def test_a_document_number_keeps_its_value() -> None:
    """R-Q67: leading zeros go, other numbers stay."""
    assert doc_number("F001-0010") == ("F001", 10)
    assert doc_number("F001-1") == ("F001", 1)


@pytest.mark.parametrize(
    ("one", "other"),
    [
        ("Aceites  vegetales", "Aceites vegetales"),
        ("Aceites\nvegetales", "aceites vegetales"),
        ("Ｑueso", "Queso"),
    ],
)
def test_category_names_differing_by_spacing_or_width_share_a_key(one: str, other: str) -> None:
    """R-C11: the twin check sees them as one name."""
    assert category_key(one) == category_key(other)


def test_category_names_still_tell_n_from_enie() -> None:
    """R-C11: the tilde of "ñ" stays after the fold."""
    assert category_key("Año") != category_key("Ano")
