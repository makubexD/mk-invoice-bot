"""Tests for the kernel text catalogs."""

from pathlib import Path

import pytest

from invoicebot.kernel.texts import Catalog, merge, spec_rows
from invoicebot.kernel.texts_es import KERNEL
from invoicebot.modules.admin.texts_es import ADMIN_CATALOG

ROOT = Path(__file__).resolve().parents[2]


def test_catalog_text_fills_placeholder() -> None:
    """R-K5: a catalog text is formatted with its values."""
    assert KERNEL.text("K-002", area="Ventas") == "No tienes acceso a Ventas."


def test_merge_distinct_ids_keeps_every_id() -> None:
    """R-K5: catalogs with distinct ids merge into one mapping."""
    merged = merge([KERNEL, Catalog("AD-", {"AD-001": "uno"})])
    assert set(merged) == {*KERNEL.entries, "AD-001"}


def test_merge_duplicate_id_raises_naming_the_id() -> None:
    """R-K5: the same id in two catalogs is rejected."""
    with pytest.raises(ValueError, match="K-001"):
        merge([KERNEL, Catalog("K-", {"K-001": "otra"})])


def test_merge_foreign_prefix_raises() -> None:
    """R-K5: an id outside its catalog's prefix is rejected."""
    with pytest.raises(ValueError, match="AD-001"):
        merge([Catalog("K-", {"AD-001": "x"})])


def test_merge_reserved_br_prefix_raises() -> None:
    """R-K5: no catalog may use the capture prefix BR-."""
    with pytest.raises(ValueError, match="BR-"):
        merge([Catalog("BR-", {"BR-001": "x"})])


def test_spec_rows_kernel_matches_catalog() -> None:
    """R-K5: the spec's text table and the kernel catalog are the same."""
    assert spec_rows(ROOT / "specs/erp/mvp0/spec.md", "K-") == dict(KERNEL.entries)


def test_admin_catalog_matches_the_spec_table() -> None:
    """R-K5: the admin catalog holds every AD- text exactly as the spec words it."""
    assert spec_rows(ROOT / "specs/erp/mvp0/spec.md", "AD-") == dict(ADMIN_CATALOG.entries)


def test_spec_rows_reads_backslash_n_as_a_line_break(tmp_path: Path) -> None:
    """R-K5: a spec table cell writes a line break as \\n, and the catalog holds a real one."""
    spec = tmp_path / "spec.md"
    spec.write_text("| AD-1 | Uno:\\n{link} |\n", encoding="utf-8")
    assert spec_rows(spec, "AD-") == {"AD-1": "Uno:\n{link}"}
