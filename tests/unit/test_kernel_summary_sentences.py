"""K-013: the parts of one summary area read as separate sentences."""

from __future__ import annotations

import pytest

from invoicebot.kernel.summary import _sentence


@pytest.mark.parametrize(
    ("part", "closed"),
    [
        ("Correo sin atender: 2", "Correo sin atender: 2."),
        ("1 gasto sin documento.", "1 gasto sin documento."),
        ("¿Revisas el correo?", "¿Revisas el correo?"),
        ("Hay más…", "Hay más…"),
        ("Hay 2 (pendientes)", "Hay 2 (pendientes)."),
        ("Por pagar S/ 10 ", "Por pagar S/ 10."),
    ],
)
def test_part_ends_as_a_sentence(part: str, closed: str) -> None:
    """K-013: a part without closing punctuation gets a period; a closed one is unchanged."""
    assert _sentence(part) == closed
