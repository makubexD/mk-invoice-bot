"""R-E34, R-E13: "and" between seals and a full-width colon in a forwarder mail (edge review e3)."""

from __future__ import annotations

from decimal import Decimal

from invoicebot.modules.exports import mail_text, unit


def test_an_english_and_between_two_seals_is_not_a_third_seal() -> None:
    """R-E13: "123456 and 654321" is two seals, as with "y"."""
    assert unit.read_seals("123456 and 654321") == {"seal_customs": "123456", "seal_line": "654321"}
    assert unit.read_seals("123456 AND 654321 y 777777") == {
        "seal_customs": "123456",
        "seal_line": "654321",
        "seal_extra": "777777",
    }


def test_a_mail_line_with_a_full_width_colon_gives_its_unit_fact() -> None:
    """R-E34: the parser reads the full-width colon, so the mail filter keeps the line."""
    facts = mail_text.unit_facts("Contenedor：ABCU1234567\nTara：3800")
    assert facts["container"] == "ABCU1234567"
    assert facts["tare_kg"] == Decimal(3800)
