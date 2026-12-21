"""Unit tests for the reconcile inventory name parser (R-9.16)."""

import pytest

from invoicebot.ops.reconcile_names import ParsedName, parse_name


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("Factura_F005-3500.pdf", ParsedName(ruc=None, serie_numero="F005-3500")),
        (
            "20000000001_01_F001-00000001.PDF",
            ParsedName(ruc="20000000001", serie_numero="F001-00000001"),
        ),
        ("FACTURA_E001-828.pdf", ParsedName(ruc=None, serie_numero="E001-828")),
        ("10000000006-31-EG01-001.pdf", ParsedName(ruc="10000000006", serie_numero="EG01-001")),
        ("factura_f005-3500.pdf", ParsedName(ruc=None, serie_numero="F005-3500")),
        ("scan 001.pdf", ParsedName(ruc=None, serie_numero=None)),
        ("FacturaF001-123.pdf", ParsedName(ruc=None, serie_numero=None)),
        ("v2-3.pdf", ParsedName(ruc=None, serie_numero=None)),
        ("RUC20000000001F001-5.pdf", ParsedName(ruc="20000000001", serie_numero=None)),
    ],
)
def test_parse_name_reads_ruc_and_serie_numero(name: str, expected: ParsedName) -> None:
    """R-9.16: the file name yields its RUC and serie-numero, each None when absent."""
    assert parse_name(name) == expected


def test_parse_name_ignores_eleven_digits_with_an_unknown_prefix() -> None:
    """R-9.16: an 11-digit number not starting with 10, 15, 17 or 20 is not a RUC."""
    assert parse_name("99000000000_F001-1.pdf").ruc is None
