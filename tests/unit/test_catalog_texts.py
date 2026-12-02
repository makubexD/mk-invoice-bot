"""Tests for the catalog module's Spanish texts."""

import re
from pathlib import Path

from invoicebot.kernel.texts import merge, spec_rows
from invoicebot.kernel.texts_es import KERNEL
from invoicebot.modules.admin.texts_es import ADMIN_CATALOG
from invoicebot.modules.catalog import texts_es
from invoicebot.modules.catalog.texts_es import CATALOG

SPEC = Path(__file__).resolve().parents[2] / "specs/erp/mvp2a/spec.md"
E3B_ID = "CA-030"
BUTTON_TITLE_LIMIT = 20


def _spec_texts() -> dict[str, str]:
    return {key: text for key, text in spec_rows(SPEC, "CA-0").items() if key != E3B_ID}


def test_every_spec_row_equals_its_catalog_entry() -> None:
    """R-K5: each CA-0xx spec row, except E3b's, is worded exactly in the catalog."""
    spec = _spec_texts()

    assert spec == {key: CATALOG.entries.get(key) for key in spec}


def test_every_catalog_id_is_a_spec_row_or_a_mock_up_id() -> None:
    """R-K5: every id is a spec row, or the plans' own copy: CA-1xx, and CA-210 to CA-259."""
    spec = _spec_texts()

    unknown = [
        key for key in CATALOG.entries if key not in spec and not re.fullmatch(r"CA-(1\d\d|2[1-5]\d)", key)
    ]

    assert unknown == []


def test_every_button_label_fits_a_channel_button() -> None:
    """R-K16: each button-label constant is at most 20 characters."""
    too_long = {
        name: value
        for name, value in vars(texts_es).items()
        if name.isupper() and isinstance(value, str) and len(value) > BUTTON_TITLE_LIMIT
    }

    assert too_long == {}


def test_catalog_merges_with_the_other_catalogs() -> None:
    """R-K5: the CA- ids collide with no other catalog."""
    merged = merge([KERNEL, ADMIN_CATALOG, CATALOG])

    assert set(CATALOG.entries) <= set(merged)


def test_the_current_value_line_is_worded_as_the_spec_says() -> None:
    """R-K5, D3: CA-242 shows what an edit holds now."""
    assert CATALOG.entries["CA-242"] == "Ahora: {value}"
