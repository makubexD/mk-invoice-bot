"""R-Q1, spec §5: the CP texts, their samples and their label limit."""

from pathlib import Path

import pytest

from invoicebot.kernel.text_check import LABEL, check_edit, fields
from invoicebot.kernel.texts import merge, spec_rows
from invoicebot.modules.purchases import summary
from invoicebot.modules.purchases.texts_es import PURCHASES

SPEC = Path(__file__).parents[2] / "specs" / "erp" / "mvp2b" / "spec.md"


def _filled(text_id: str) -> str:
    values = {
        name: PURCHASES.samples.get(f"{text_id}.{name}", PURCHASES.samples.get(name, ("", "")))[1]
        for name in fields(PURCHASES.entries[text_id])
    }
    return PURCHASES.text(text_id, **values)


def test_the_catalog_is_the_specs_table() -> None:
    """R-Q1: the spec is the source of every id and text."""
    wanted = spec_rows(SPEC, "CP-")

    assert dict(PURCHASES.entries) == wanted
    assert merge([PURCHASES]) == wanted


@pytest.mark.parametrize("text_id", sorted(PURCHASES.entries))
def test_each_placeholder_has_a_sample(text_id: str) -> None:
    """R-Q1: "Mensajes" can show every text filled in (E-D169)."""
    for name in fields(PURCHASES.entries[text_id]):
        assert f"{text_id}.{name}" in PURCHASES.samples or name in PURCHASES.samples, name


@pytest.mark.parametrize("text_id", sorted(PURCHASES.entries))
def test_each_default_is_within_the_limits_of_its_kind(text_id: str) -> None:
    """R-Q19: a filled label fits a button (20 characters); CP-109 is a Menú description."""
    kind = PURCHASES.kinds.get(text_id)
    if kind is LABEL:
        assert len(_filled(text_id)) <= 20
    if kind is not None:
        assert check_edit(PURCHASES.entries[text_id], PURCHASES.entries[text_id], kind) is None


def test_a_cut_list_ends_with_the_effective_cp_540() -> None:
    """R-A3, spec §5: past the named entries a list ends with CP-540, as the admin may have changed it."""
    texts = {"CP-540": "y {n} otros"}
    assert summary._joined(["a", "b", "c"], texts, 1) == "a y 2 otros"
    assert summary._joined(["a"], texts, 1) == "a"
