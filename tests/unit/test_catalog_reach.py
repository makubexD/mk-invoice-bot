"""The reply that carries a contact's email and phone (R-C9)."""

from __future__ import annotations

import pytest

from invoicebot.modules.catalog import api  # noqa: F401  imports the screens in their order
from invoicebot.modules.catalog.screens_contacts import parse_reach


@pytest.mark.parametrize(
    ("text", "reach"),
    [
        ("eva@ejemplo.example +51 999-000-001", ("eva@ejemplo.example", "51999000001")),
        ("999 000 001 eva@ejemplo.example", ("eva@ejemplo.example", "999000001")),
        ("eva@ejemplo.example", ("eva@ejemplo.example", None)),
        ("999000", (None, "999000")),
        ("No", (None, None)),
        ("eva@ejemplo.example no", ("eva@ejemplo.example", None)),
        ("", None),
        ("hola", None),
        ("12345", None),
        ("1234567890123456", None),
        ("eva@ejemplo", None),
        ("eva@ejemplo.example ana@ejemplo.example", None),
        ("eva@ejemplo.example hola", None),
    ],
)
def test_parse_reach(text: str, reach: tuple[str | None, str | None] | None) -> None:
    """R-C9: the email is the word with "@", the rest is one phone, and anything else is refused."""
    assert parse_reach(text) == reach
