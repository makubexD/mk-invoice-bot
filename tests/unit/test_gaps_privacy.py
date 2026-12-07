"""What hides a natural person's RUC from anything sent to GitHub (R-11.12, D235, D236)."""

from __future__ import annotations

import pytest

from invoicebot.gaps.privacy import has_person_ruc, hide_person_rucs


@pytest.mark.parametrize(
    ("text", "shown"),
    [
        ("ruc/10000000006/pdf", "ruc/persona/pdf"),
        ("10000000001", "persona"),  # plain: hidden whatever its check digit
        ("10-00000000-6", "persona"),
        ("10 00000000 6", "persona"),
        ("10.00000000.6", "persona"),
        ("10_00000000_6", "persona"),
        ("1000000000-6", "persona"),
        ("10-000000006", "persona"),
        ("doc-10-00000000-6.pdf", "doc-persona.pdf"),
        ("20261210000000006", "202612persona"),
        ("a%2010000000006", "a%20persona"),
    ],
)
def test_a_person_ruc_is_hidden(text: str, shown: str) -> None:
    """R-11.12, D236: also when split around its DNI or ending a longer run of digits."""
    assert hide_person_rucs(text) == shown
    assert has_person_ruc(text)


@pytest.mark.parametrize(
    "text",
    [
        "20123456786",
        "20-12345678-6",
        "10-00000000-5",  # split, wrong check digit
        "99910000000005",  # preceded, wrong check digit
        "9910000000006123",  # inside a longer run: digits before and after
        "/10/00000000/6",
        "F001-00001234",
        "+51 900000000",
        "2026-12-10",
        "S/ 10.000.000,60",
    ],
)
def test_an_ordinary_number_is_left_alone(text: str) -> None:
    """D236: only a right check digit hides a split or preceded run."""
    assert hide_person_rucs(text) == text
    assert not has_person_ruc(text)
