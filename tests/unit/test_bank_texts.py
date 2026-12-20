"""R-K5, R-K16: the bank module's texts equal spec §4, fit their buttons and merge with the other catalogs."""

from __future__ import annotations

import re
import string
from pathlib import Path

import pytest

from invoicebot.kernel.text_check import LABEL
from invoicebot.kernel.texts import merge, spec_rows
from invoicebot.kernel.texts_es import KERNEL
from invoicebot.modules.admin.texts_es import ADMIN_CATALOG
from invoicebot.modules.bank import texts_es
from invoicebot.modules.bank.texts_es import BANK
from invoicebot.modules.catalog.texts_es import CATALOG

SPEC = Path(__file__).resolve().parents[2] / "specs/erp/mvp4a/spec.md"
BUTTON_TITLE_LIMIT = 20


def _placeholders(text: str) -> set[str]:
    return {name for _, name, _, _ in string.Formatter().parse(text) if name}


def test_every_spec_row_equals_its_catalog_entry() -> None:
    """R-K5, R-K46: every BA id of spec §4 is worded as there, plus BA-107, and the catalog has no other."""
    spec = spec_rows(SPEC, "BA-")

    assert set(spec) == {
        f"BA-{n:03d}"
        for n in (*range(1, 45), *range(50, 57), *range(60, 63), *range(101, 107), *range(501, 520))
    }
    assert dict(BANK.entries) == {**spec, texts_es.EXIT: "Salir"}


@pytest.mark.parametrize("text_id", sorted(BANK.entries))
def test_every_text_formats_with_its_placeholders(text_id: str) -> None:
    """R-K5: each BA text formats with the placeholders it names; doubled braces stay literal."""
    entry = BANK.entries[text_id]
    values = {name: f"<{name}>" for name in _placeholders(entry)}
    rendered = BANK.text(text_id, **values)
    for literal in re.findall(r"\{\{([^{}]*)\}\}", entry):
        rendered = rendered.replace(f"{{{literal}}}", "")

    assert "{" not in rendered
    assert "}" not in rendered


def test_every_title_fits_a_channel_button() -> None:
    """R-K16: each title is at most 20 characters."""
    titles = (
        texts_es.STATEMENTS,
        *(BANK.entries[text_id] for text_id, kind in BANK.kinds.items() if kind == LABEL),
    )

    assert [title for title in titles if len(title) > BUTTON_TITLE_LIMIT] == []


def test_actions_are_the_two_spec_values() -> None:
    """R-K5: the ``{action}`` values are the spec's."""
    assert BANK.entries[texts_es.ACTION_UNLOCKED] == "Quité la clave y lo guardé como"
    assert BANK.entries[texts_es.ACTION_PLAIN] == "Lo guardé como"


def test_merge_with_the_other_catalogs_raises_nothing() -> None:
    """R-K5: the kernel, admin, catalog and bank catalogs share no id."""
    merged = merge([KERNEL, ADMIN_CATALOG, CATALOG, BANK])

    assert "BA-011" in merged
