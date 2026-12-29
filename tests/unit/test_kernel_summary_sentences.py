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
    ],
)
def test_part_ends_as_a_sentence(part: str, closed: str) -> None:
    """K-013: a part without closing punctuation gets a period; a closed one is unchanged."""
    assert _sentence(part) == closed


def test_two_parts_do_not_run_together() -> None:
    """K-013: the live 2026-12-29 Admin line reads as two sentences."""
    said = " ".join(
        _sentence(p) for p in ("Correo sin atender: 2", "Impuestos de octubre: por pagar S/ 1,723.00")
    )
    assert said == "Correo sin atender: 2. Impuestos de octubre: por pagar S/ 1,723.00."
