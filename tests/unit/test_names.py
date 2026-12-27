"""R-9.16: the pending mark and tail of a book concept."""

from __future__ import annotations

import pytest

from invoicebot.modules.expenses.names import HAND_PENDING_MARK, PENDING_MARK, PENDING_TAIL, concept


@pytest.mark.parametrize(
    "concept_text",
    ["(02_Nestle -- FACTURA PENDIENTE)", "(02_Nestle -- pendiente)", "(02_Nestle) -- FACTURA PENDIENTE"],
)
def test_pending_mark_matches_a_pending_concept(concept_text: str) -> None:
    """R-9.16: the pending mark matches FACTURA PENDIENTE or PENDIENTE in any case."""
    assert PENDING_MARK.search(concept_text) is not None


def test_pending_mark_does_not_match_a_linked_concept() -> None:
    """R-9.16: a concept naming a document carries no pending mark."""
    assert PENDING_MARK.search("(02_Nestle -- FE07-35196)") is None


def test_concept_missing_invoice_ends_with_pending_tail() -> None:
    """R-9.16: a missing invoice's concept still ends with FACTURA PENDIENTE."""
    assert concept("02_Nestle", "missing", None) == f"(02_Nestle) -- {PENDING_TAIL}"
    assert concept("02_Nestle", "missing", None).endswith("FACTURA PENDIENTE")


@pytest.mark.parametrize(
    ("folder", "key"),
    [
        ("06_Purpose-Words -- PENDIENTE COMPROBANTE", (6, "purpose-words")),
        ("05_Vendor Name - GOODS -- FACTURA PENDIENTE", (5, "vendor name - goods")),
        ("06_Purpose-Words -- PENDIENTE", (6, "purpose-words")),
    ],
)
def test_pending_comprobante_leaves_nothing_in_the_folder_key(folder: str, key: tuple[int, str]) -> None:
    """R-G71, E-D869: `PENDIENTE COMPROBANTE` is one pending mark, so the key has no word of it."""
    from invoicebot.modules.expenses.names import folder_key  # noqa: PLC0415  # one test needs it

    assert folder_key(folder) == key
    assert HAND_PENDING_MARK.sub("", folder) == folder.split(" --")[0]


def test_the_link_mark_keeps_to_pendiente() -> None:
    """R-9.16, E-D869: flow B's link mark does not take PENDIENTE COMPROBANTE; only a hand row does."""
    found = PENDING_MARK.search("(06_Purpose-Words -- PENDIENTE COMPROBANTE)")
    assert found is not None
    assert found.end() < len("(06_Purpose-Words -- PENDIENTE COMPROBANTE)".rstrip())
