"""Specs/erp/results section 3: the RS texts and their samples."""

from pathlib import Path

import pytest

from invoicebot.kernel.text_check import check_edit, fields
from invoicebot.kernel.texts import merge, spec_rows
from invoicebot.modules.results.texts_es import RESULTS

SPEC = Path(__file__).parents[2] / "specs" / "erp" / "results" / "spec.md"


def test_the_catalog_is_the_specs_table() -> None:
    """Spec section 3: the spec is the source of every RS id and text."""
    wanted = spec_rows(SPEC, "RS-")

    assert dict(RESULTS.entries) == wanted
    assert merge([RESULTS]) == wanted


@pytest.mark.parametrize("text_id", sorted(RESULTS.entries))
def test_each_placeholder_has_a_sample(text_id: str) -> None:
    """Spec section 3: "Mensajes" can show every text filled in."""
    for name in fields(RESULTS.entries[text_id]):
        assert f"{text_id}.{name}" in RESULTS.samples or name in RESULTS.samples, name


@pytest.mark.parametrize("text_id", sorted(RESULTS.kinds))
def test_each_default_is_within_the_limits_of_its_kind(text_id: str) -> None:
    """Spec section 3: a piece or a Menú description fits its place."""
    text = RESULTS.entries[text_id]

    assert check_edit(text, text, RESULTS.kinds[text_id]) is None


def test_the_rate_question_says_the_decimal_is_a_point() -> None:
    """A rate typed "3,75" is refused: the reprompt names the point."""
    assert "punto decimal" in RESULTS.entries["RS-012"]
    assert "hasta 4 decimales, por ejemplo 3.75" in RESULTS.entries["RS-012"]
