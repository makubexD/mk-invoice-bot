"""Unit tests for the key text parser (R-S8, R-S9, spec section 4)."""

from __future__ import annotations

import pytest

from invoicebot.sunat.key_text import BadRuc, KeyText, parse_key_text

RUC = "20000000001"
FIRST = KeyText(ruc=RUC, tipo="01", serie="E001", numero="40")


@pytest.mark.parametrize(
    "text",
    [
        f"{RUC} E001-40",
        f"{RUC}-01-E001-00000040",
        f"{RUC} e001 40",
        f"  {RUC} E001-40\n",
    ],
)
def test_parse_key_text_spec_rows_give_the_same_key(text: str) -> None:
    """R-S8, spec section 4: the spellings of one key give the same KeyText."""
    assert parse_key_text(text) == FIRST


@pytest.mark.parametrize(
    ("text", "tipo"),
    [
        (f"{RUC} B001-7", "03"),
        (f"{RUC} E001-12 NC", "07"),
        (f"{RUC} E001-12 nd", "08"),
        (f"{RUC} 07 F001-3", "07"),
        (f"{RUC} 07 F001-3 ND", "07"),
    ],
)
def test_parse_key_text_tipo(text: str, tipo: str) -> None:
    """R-S9: an explicit tipo wins, then an NC/ND suffix, then a B series, else a factura."""
    result = parse_key_text(text)

    assert isinstance(result, KeyText)
    assert result.tipo == tipo


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("2000000002 E001-40", BadRuc(10, check_digit=False)),
        ("20000000002 E001-40", BadRuc(11, check_digit=True)),
    ],
)
def test_parse_key_text_bad_ruc(text: str, expected: BadRuc) -> None:
    """BR-K02: a RUC of the wrong length or with a wrong check digit is a BadRuc."""
    assert parse_key_text(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        "E001-40",
        f"{RUC} E001-40 gracias",
        f"{RUC} E001-0",
        f"{RUC} 1001-4",
        f"{RUC} E001-123456789",
        "hola",
        "",
    ],
)
def test_parse_key_text_other_text_is_not_a_key(text: str) -> None:
    """E-D019: a text that is not wholly a key gives None."""
    assert parse_key_text(text) is None


def test_doc_key_numero_is_an_int_without_leading_zeros() -> None:
    """R-S8: the first case's DocKey has numero 40 and the received mode."""
    key = FIRST.doc_key()

    assert (key.ruc_emisor, key.tipo, key.serie, key.numero, key.modo) == (RUC, "01", "E001", 40, "recibido")
