"""R-9.16: the pending mark and tail of a book concept."""

from __future__ import annotations

import pytest

from invoicebot.modules.expenses.names import PENDING_MARK, PENDING_TAIL, concept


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
