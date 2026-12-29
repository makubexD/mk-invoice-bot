"""Tests for the kernel text catalogs."""

import logging
from datetime import UTC, datetime
from pathlib import Path

import pytest

from invoicebot.kernel.text_check import LABEL, MESSAGE
from invoicebot.kernel.text_store import StoredText
from invoicebot.kernel.texts import Catalog, LiveTexts, merge, spec_rows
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
    """R-K5, R-Q1, R-U8: the spec tables of mvp0, mvp2b and receipts and the kernel catalog are the same."""
    rows = (
        spec_rows(ROOT / "specs/erp/mvp0/spec.md", "K-")
        | spec_rows(ROOT / "specs/erp/mvp2b/spec.md", "K-")
        | spec_rows(ROOT / "specs/erp/receipts/spec.md", "K-")
    )
    assert rows == dict(KERNEL.entries)


def test_admin_catalog_matches_the_spec_tables() -> None:
    """R-K5: every AD- text has one spec row with the same words, and every A1 row is in the code."""
    rows: dict[str, str] = {}
    for path in sorted((ROOT / "specs/erp").glob("*/spec.md")):
        found = spec_rows(path, "AD-")
        assert not rows.keys() & found.keys(), path
        rows |= found
    assert dict(ADMIN_CATALOG.entries) == {text_id: rows[text_id] for text_id in ADMIN_CATALOG.entries}
    #: Rows E5a builds; every other row of these specs is in the code today.
    later: set[str] = set()
    assert rows.keys() - ADMIN_CATALOG.entries.keys() == later


def test_spec_rows_reads_backslash_n_as_a_line_break(tmp_path: Path) -> None:
    """R-K5: a spec table cell writes a line break as \\n, and the catalog holds a real one."""
    spec = tmp_path / "spec.md"
    spec.write_text("| AD-1 | Uno:\\n{link} |\n", encoding="utf-8")
    assert spec_rows(spec, "AD-") == {"AD-1": "Uno:\n{link}"}


_GREETINGS = Catalog(
    "X-",
    {"X-1": "Hola {name}", "X-2": "Volver", "X-3": "Cambiar"},
    kinds={"X-2": LABEL, "X-3": LABEL},
    samples={"name": ("a person", "Ana"), "X-1.name": ("a customer", "Luis")},
)


def _row(text_id: str, body: str) -> StoredText:
    return StoredText(text_id, body, "admin", datetime(2026, 12, 7, tzinfo=UTC))


def test_with_no_stored_rows_the_defaults_are_used() -> None:
    """R-A3: the default is the text until someone changes it."""
    texts = LiveTexts([_GREETINGS, Catalog("Y-", {"Y-1": "Adiós"})])
    assert (texts["X-1"], texts["Y-1"], len(texts)) == ("Hola {name}", "Adiós", 4)
    assert texts.changed() == []
    assert (texts.kind("X-1"), texts.kind("X-2")) == (MESSAGE, LABEL)


def test_a_valid_stored_row_is_the_effective_text() -> None:
    """R-A3: a stored text replaces its default."""
    texts = LiveTexts([_GREETINGS])
    row = _row("X-1", "Buenas {name}")
    texts.load([row])
    assert (texts["X-1"], texts.default("X-1")) == ("Buenas {name}", "Hola {name}")
    assert (texts.changed(), texts.change_of("X-1")) == (["X-1"], row)


@pytest.mark.parametrize("row", [("X-9", "Nada"), ("X-1", "Buenas"), ("X-2", "cambiar")])
def test_a_stored_row_that_no_longer_fits_is_not_used(
    row: tuple[str, str], caplog: pytest.LogCaptureFixture
) -> None:
    """R-A7: an unknown id, a lost placeholder or a label another one holds leaves the default."""
    texts = LiveTexts([_GREETINGS])
    with caplog.at_level(logging.WARNING):
        texts.load([_row(*row)])
    assert dict(texts) == _GREETINGS.entries
    assert texts.changed() == []
    assert [record.__dict__["text_ids"] for record in caplog.records] == [[row[0]]]


def test_a_default_that_comes_back_drops_the_stored_label_saying_the_same() -> None:
    """R-A6, R-A7: dropping a clashing label brings its default back, which another may now hold."""
    labels = Catalog(
        "X-", {"X-1": "Uno", "X-2": "Dos", "X-3": "Tres"}, kinds=dict.fromkeys(("X-1", "X-2", "X-3"), LABEL)
    )
    texts = LiveTexts([labels])
    texts.load([_row("X-1", "Tres"), _row("X-2", "uno")])
    assert dict(texts) == labels.entries


def test_put_then_drop_returns_to_the_default() -> None:
    """R-A4: "Original" removes the stored text."""
    texts = LiveTexts([_GREETINGS])
    texts.put(_row("X-1", "Buenas {name}"))
    texts.drop("X-1")
    texts.drop("X-1")
    assert texts["X-1"] == "Hola {name}"


def test_a_sample_of_one_text_wins_over_the_shared_one() -> None:
    """R-A14: a text that uses a name differently has its own example."""
    texts = LiveTexts([_GREETINGS, Catalog("Y-", {"Y-1": "{name}"}, samples={"name": ("n", "Sol")})])
    assert texts.sample("X-1", "name") == ("a customer", "Luis")
    assert texts.sample("Y-1", "name") == ("n", "Sol")


def test_other_labels_leave_out_the_id_itself() -> None:
    """R-A6: a label is compared with the other labels of its catalog."""
    assert LiveTexts([_GREETINGS]).other_labels("X-2") == ["Cambiar"]


def test_live_texts_reject_a_duplicate_id() -> None:
    """R-K5: ids stay unique across catalogs."""
    with pytest.raises(ValueError, match="X-1"):
        LiveTexts([_GREETINGS, Catalog("X-", {"X-1": "otra"})])


def test_question_reminder_and_close_texts_format() -> None:
    """R-K47: K-034 to K-037 exist and format with their placeholders."""
    assert "en 4 minutos" in KERNEL.text("K-034", file="la foto", wait="4 minutos")
    assert KERNEL.text("K-040", file="la foto", wait="2 minutos").startswith("⏰ Último aviso")
    assert "en 2 minutos" in KERNEL.text("K-038", place="Gastos", wait="2 minutos")
    assert KERNEL.text("K-041", place="Gastos", wait="1 minuto").startswith("⏰ Último aviso")
    assert KERNEL.text("K-035", outcome="Listo.").startswith("Cerré esta conversación por inactividad")
    assert KERNEL.text("K-036", file="la foto") == "Mandé la foto a revisión como una factura nueva."
    assert KERNEL.text("K-037", file="la foto") == "No guardé la foto."


def test_idle_phase_two_texts_format() -> None:
    """R-K47: the warnings name the place; the close, the way back; the buttons and acknowledgements exist."""
    assert "sigo en Gastos" in KERNEL.text("K-041", place="Gastos", wait="2 minutos")
    assert "Sigo en Gastos" in KERNEL.text("K-038", place="Gastos", wait="2 minutos")
    assert KERNEL.text("K-042", place="Gastos", back="escribe /gastos") == (
        "Estabas en Gastos: para seguir, escribe /gastos."
    )
    assert "2 minutos" in KERNEL.text("K-044", more="2 minutos")
    assert KERNEL.text("K-043")
    assert KERNEL.text("K-045")
    assert (KERNEL.text("K-117"), KERNEL.text("K-118")) == ("Sigo aquí", "Necesito más tiempo")
