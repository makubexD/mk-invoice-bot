"""R-Q58, input audit: a quotation reference is stored as the supplier wrote it and shown with no link."""

from __future__ import annotations

import pytest

from invoicebot.modules.purchases import records
from invoicebot.modules.purchases.screens_prices import _reference_of


@pytest.mark.parametrize(
    ("name", "stored"),
    [
        ("COT_2024-001.pdf", "COT_2024-001"),
        ("Cotizacion.PDF", "Cotizacion"),
        ("Cotizacion N. 12,5 ACME S.A.C.pdf", "Cotizacion N. 12,5 ACME S.A.C"),
        ("a\tb\nc.pdf", "a b c"),
        (".pdf", ".pdf"),
    ],
)
def test_the_stored_reference_keeps_the_suppliers_text(name: str, stored: str) -> None:
    """R-Q58: only the suffix and odd spaces go; the mail and the Drive name get what the supplier sent."""
    assert _reference_of(name) == stored


def test_a_shown_reference_has_no_clickable_domain() -> None:
    """Input audit: the chat shows a domain in a reference with look-alike dots; the stored text is whole."""
    version = records.Version(1, 1, "pague-en-bcp-pagos.com", None, None, None, None, "open")

    assert "bcp-pagos.com" not in version.shown_reference("sin referencia")
    assert version.reference == "pague-en-bcp-pagos.com"
    assert records.Version(1, 1, None, None, None, None, None, "open").shown_reference("sin") == "sin"
