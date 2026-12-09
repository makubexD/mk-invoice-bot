"""R-Q1, spec §5: the VE texts, their samples and their label limit."""

from pathlib import Path

import pytest

from invoicebot.kernel.text_check import LABEL, check_edit, fields
from invoicebot.kernel.texts import merge, spec_rows
from invoicebot.modules.sales import summary
from invoicebot.modules.sales.texts_es import SALES

SPEC = Path(__file__).parents[2] / "specs" / "erp" / "mvp2b" / "spec.md"


def _filled(text_id: str) -> str:
    values = {
        name: SALES.samples.get(f"{text_id}.{name}", SALES.samples.get(name, ("", "")))[1]
        for name in fields(SALES.entries[text_id])
    }
    return SALES.text(text_id, **values)


def test_the_catalog_is_the_specs_table() -> None:
    """R-Q1: the spec is the source of every id and text."""
    wanted = spec_rows(SPEC, "VE-")

    assert dict(SALES.entries) == wanted
    assert merge([SALES]) == wanted


@pytest.mark.parametrize("text_id", sorted(SALES.entries))
def test_each_placeholder_has_a_sample(text_id: str) -> None:
    """R-Q1: "Mensajes" can show every text filled in (E-D169)."""
    for name in fields(SALES.entries[text_id]):
        assert f"{text_id}.{name}" in SALES.samples or name in SALES.samples, name


@pytest.mark.parametrize("text_id", sorted(SALES.entries))
def test_each_default_is_within_the_limits_of_its_kind(text_id: str) -> None:
    """R-Q19: a filled label fits a button (20 characters); VE-109 is a Menú description."""
    kind = SALES.kinds.get(text_id)
    if kind is LABEL:
        assert len(_filled(text_id)) <= 20
    if kind is not None:
        assert check_edit(SALES.entries[text_id], SALES.entries[text_id], kind) is None


def test_a_cut_list_ends_with_the_effective_ve_537() -> None:
    """R-A3, spec §5: past nine entries a list ends with VE-537, as the admin may have changed it."""
    texts = {"VE-537": "y {n} otras"}
    assert summary._joined([str(n) for n in range(9)], texts, 12) == "0, 1, 2, 3, 4, 5, 6, 7, 8 y 3 otras"
    assert summary._joined(["a", "b"], texts) == "a, b"
