"""R-C11: two category names that differ only by case or accents share one key; n and ñ stay apart."""

import pytest

from invoicebot.modules.catalog.parties import category_key


@pytest.mark.parametrize(
    ("first", "second"),
    [("Aceites", "Aceités"), ("Aceites", "ACEITES"), ("Panetón", "paneton"), ("Cañas", "CAÑAS")],
)
def test_names_that_differ_by_case_or_accents_share_a_key(first: str, second: str) -> None:
    """R-C11: case and accents are not told apart."""
    assert category_key(first) == category_key(second)


@pytest.mark.parametrize(("first", "second"), [("Cañas", "Canas"), ("Año", "Ano"), ("Aceites", "Aceite")])
def test_n_and_enye_stay_different_letters(first: str, second: str) -> None:
    """R-C11: the tilde of ñ is kept, and other differences count."""
    assert category_key(first) != category_key(second)


def test_an_enye_typed_as_n_and_a_loose_tilde_is_still_an_enye() -> None:
    """R-C11: ñ written as n plus a combining tilde is the same letter as the precomposed one."""
    assert category_key("Cañas") == category_key("Cañas")
