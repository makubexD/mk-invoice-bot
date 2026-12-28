"""R-G74, R-G75: the texts of joining two expenses and of the question at "Nuevo gasto"."""

from pathlib import Path
from string import Formatter

import pytest

from invoicebot.kernel.texts import spec_rows
from invoicebot.modules.expenses.changes import JOIN_REASONS
from invoicebot.modules.expenses.texts_es import EXPENSES, JOIN_REFUSALS, PIECES

SPEC = Path(__file__).parents[2] / "specs" / "erp" / "mvp4a" / "spec.md"
JOIN_IDS = [f"GA-{n}" for n in range(689, 706)]
JOIN_PLACEHOLDERS = {
    "GA-690": {"vendor", "number"},
    "GA-692": {"kept", "closed", "note"},
    "GA-693": {"kept"},
    "GA-694": {"kept"},
    "GA-696": {"closed", "kept"},
    "GA-704": {"kept"},
}
JOIN_TITLES = ["join", "join_ok", "own_no"]


@pytest.mark.parametrize("text_id", JOIN_IDS)
def test_each_join_text_equals_its_spec_row(text_id: str) -> None:
    """R-G74, R-K5: the spec is the source of the text."""
    assert EXPENSES.entries[text_id] == spec_rows(SPEC, "GA-")[text_id]


@pytest.mark.parametrize("text_id", JOIN_IDS)
def test_each_join_text_names_exactly_the_parts_its_screen_fills(text_id: str) -> None:
    """R-G74: a text without an entry here has no placeholder."""
    fields = {name for _, name, _, _ in Formatter().parse(EXPENSES.entries[text_id]) if name}
    assert fields == JOIN_PLACEHOLDERS.get(text_id, set())


@pytest.mark.parametrize("key", JOIN_TITLES)
def test_each_join_title_fits_a_button(key: str) -> None:
    """R-G74, R-G75, R-K16: a button title is at most 20 characters."""
    assert len(EXPENSES.entries[PIECES[key]]) <= 20


def test_every_refusal_reason_has_its_text() -> None:
    """R-G74: each reason says why in words."""
    assert set(JOIN_REFUSALS) == set(JOIN_REASONS)
    assert all(
        EXPENSES.entries[text_id].startswith("No los puedo unir") for text_id in JOIN_REFUSALS.values()
    )
