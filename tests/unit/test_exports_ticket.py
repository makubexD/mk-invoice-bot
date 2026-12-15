"""R-E21: what is read from a weighbridge ticket, and what a person may type."""

from decimal import Decimal

import pytest

from invoicebot.modules.exports import ticket, unit


@pytest.mark.parametrize(
    ("text", "kg"),
    [
        ("Peso Neto: 22,100 kg", "22100"),
        ("PESO NETO 22100", "22100"),
        ("peso neto (kg) : 22.100 KG", "22100"),
        ("Peso Neto 22 100.50 Kg", "22100.50"),
        ("Peso Bruto 41,000 kg\nPeso Tara 18,900 kg\nPeso Neto 22,100 kg", "22100"),
        ("Peso Neto 22100\nPESO NETO: 22,100 kg", "22100"),
    ],
)
def test_the_net_weight_is_read(text: str, kg: str) -> None:
    """R-E21: with or without separators, kg."""
    assert ticket.net_weight(text) == Decimal(kg)


@pytest.mark.parametrize(
    "text",
    [
        "",
        "Peso Bruto 41,000 kg",
        "Peso Neto 3,900 kg",
        "Peso Neto 22.1 TN",
        "Peso Neto 48,700 lb",
        "Peso Neto 222100",
        "Peso Neto 22,100\nPeso Neto 21,900",
        "Peso Neto:\n22100",
    ],
)
def test_a_doubtful_weight_is_asked(text: str) -> None:
    """R-E21: absent, tare-sized, another unit or two that disagree."""
    assert ticket.net_weight(text) is None


@pytest.mark.parametrize(("text", "kg"), [("22100", "22100"), ("22,100.5 kg", "22100.5"), (" 5000 ", "5000")])
def test_a_typed_weight_is_taken(text: str, kg: str) -> None:
    """R-E21: the person's own number, from the read floor up."""
    assert ticket.typed_weight(text) == Decimal(kg)


@pytest.mark.parametrize(
    "text", ["", "0", "-5", "18.5", "18,5", "4999", "900", "40001", "22,10", "veinte", "22100 lb"]
)
def test_a_typed_non_weight_is_refused(text: str) -> None:
    """R-E21: from the read floor to what a container carries; tonnes typed as kilos are asked again."""
    assert ticket.typed_weight(text) is None


def test_a_third_seal_is_read_as_the_extra_one() -> None:
    """R-E21: a third seal is stored."""
    assert unit.read_seals("A12345 / HL12345 y Z99999") == {
        "seal_customs": "A12345",
        "seal_line": "HL12345",
        "seal_extra": "Z99999",
    }
    assert unit.read_seals("A12345") == {}
    assert unit.read_seals("A1 B2 C3 D4") == {}
