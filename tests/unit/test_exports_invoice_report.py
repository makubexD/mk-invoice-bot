"""R-K5: the words of the invoice check come from the catalog, so /admin can change them."""

from decimal import Decimal
from types import SimpleNamespace
from typing import Any

from invoicebot.modules.exports import invoice
from invoicebot.modules.exports.screens_invoice import Proforma, _report
from invoicebot.modules.exports.texts_es import EXPORTS


def _ctx(entries: dict[str, str]) -> Any:
    return SimpleNamespace(texts=entries)


def _proforma(lines: list[Any]) -> Proforma:
    return Proforma(1, "USD", Decimal(6), lines, "Cliente", "123", None)


def test_the_report_names_each_fact_with_catalog_words() -> None:
    """R-K5: a wrong line, an unread fact and a different count read from EM-560 to EM-566."""
    line = SimpleNamespace(quantity=Decimal(2), price=Decimal(3))
    result = invoice.Result("✓", "?", "✗", ("✗",), count=4)
    text = _report(_ctx(EXPORTS.entries), _proforma([line]), result)
    assert text.splitlines() == [
        "✓ Identificación: 123",
        "? Moneda: USD (no lo pude leer)",
        "✗ Total: USD 6.00",
        "✗ Línea 1: 2 = USD 6.00",
        "✗ Número de líneas: 1, la factura tiene 4",
    ]


def test_the_report_follows_an_edited_text() -> None:
    """R-K5: changing a catalog text changes the report; nothing is written in code."""
    entries = {**EXPORTS.entries, "EM-564": "Todas las líneas"}
    result = invoice.Result("✓", "✓", "✓", ())
    text = _report(_ctx(entries), _proforma([]), result)
    assert text.splitlines()[-1] == "✓ Todas las líneas: 0"
