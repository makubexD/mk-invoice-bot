"""R-K5, R-K16: the bank module's texts equal spec §4, fit their buttons and merge with the other catalogs."""

from __future__ import annotations

import string
from pathlib import Path

import pytest

from invoicebot.kernel.texts import merge, spec_rows
from invoicebot.kernel.texts_es import KERNEL
from invoicebot.modules.admin.texts_es import ADMIN_CATALOG
from invoicebot.modules.bank import texts_es
from invoicebot.modules.bank.texts_es import BANK
from invoicebot.modules.catalog.texts_es import CATALOG

SPEC = Path(__file__).resolve().parents[2] / "specs/erp/mvp4a/spec.md"
BUTTON_TITLE_LIMIT = 20
BANK_LINES = (
    texts_es.BANK_LINE_SAME,
    texts_es.BANK_LINE_DIFFERS,
    texts_es.BANK_LINE_MISSING,
    texts_es.BANK_LINE_UNREADABLE,
)


def _placeholders(text: str) -> set[str]:
    return {name for _, name, _, _ in string.Formatter().parse(text) if name}


def test_every_spec_row_equals_its_catalog_entry() -> None:
    """R-K5: BA-001 to BA-012 are worded exactly as in spec §4, and the catalog has no other id."""
    spec = spec_rows(SPEC, "BA-")

    assert set(spec) == {f"BA-{n:03d}" for n in range(1, 13)}
    assert dict(BANK.entries) == spec


@pytest.mark.parametrize("text_id", sorted(BANK.entries))
def test_every_text_formats_with_its_placeholders(text_id: str) -> None:
    """R-K5: each BA text formats with exactly the placeholders it names, and leaves none unfilled."""
    values = {name: f"<{name}>" for name in _placeholders(BANK.entries[text_id])}

    assert "{" not in BANK.text(text_id, **values)


def test_every_title_fits_a_channel_button() -> None:
    """R-K16: each title is at most 20 characters."""
    titles = (texts_es.STATEMENTS, texts_es.SEND, texts_es.LATER, texts_es.FOLDER)

    assert [title for title in titles if len(title) > BUTTON_TITLE_LIMIT] == []


def test_bank_lines_format_over_their_pieces() -> None:
    """R-G34, D12: the bank lines fill from title, amounts and diffs; both diffs join with ``y``."""
    both = texts_es.DIFF_JOINER.join(
        (texts_es.DIFF_IN.format(amount="S/ 10.00"), texts_es.DIFF_OUT.format(amount="S/ 12.50"))
    )

    assert both == "entradas S/ 10.00 y salidas S/ 12.50"
    assert texts_es.BANK_LINE_SAME.format(
        title="Banco A · PEN", amount_in="S/ 1,200.00", amount_out="S/ 800.00"
    ) == ("\nBanco A · PEN: entradas S/ 1,200.00 y salidas S/ 800.00, igual que el estado de cuenta.")
    assert texts_es.BANK_LINE_DIFFERS.format(title="Banco A · PEN", diffs="salidas S/ 12.50") == (
        "\n✗ Banco A · PEN: el libro difiere del estado de cuenta en salidas S/ 12.50."
    )
    assert texts_es.BANK_LINE_MISSING.format(title="Banco A · PEN") == (
        "\n✗ Banco A · PEN: falta el estado de cuenta."
    )
    assert texts_es.BANK_LINE_UNREADABLE.format(title="Banco A · PEN") == (
        "\n✗ Banco A · PEN: no pude leer los totales."
    )
    assert all(line.startswith("\n") for line in BANK_LINES)


def test_actions_are_the_two_spec_values() -> None:
    """R-K5: the ``{action}`` values are the spec's."""
    assert texts_es.ACTION_UNLOCKED == "Quité la clave y lo guardé como"
    assert texts_es.ACTION_PLAIN == "Lo guardé como"


def test_merge_with_the_other_catalogs_raises_nothing() -> None:
    """R-K5: the kernel, admin, catalog and bank catalogs share no id."""
    merged = merge([KERNEL, ADMIN_CATALOG, CATALOG, BANK])

    assert "BA-011" in merged
