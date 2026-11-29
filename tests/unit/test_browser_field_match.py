"""Tests for matching portal form fields to invoice values (D193)."""

from __future__ import annotations

from datetime import date

import pytest

from invoicebot.fetchers.browser.field_match import date_text, doc_adq_option, tipo_option, value_name
from invoicebot.fetchers.browser.probe_protocol import FieldKind


@pytest.mark.parametrize(
    ("label", "expected"),
    [
        ("Serie", "serie"),
        ("N° Correlativo", "numero"),
        ("Tipo de Documento", "tipo"),
        ("Fecha de Emisión", "fecha"),
        ("Monto Total", "total"),
        ("RUC del Emisor", "ruc_emisor"),
    ],
)
def test_value_name_reads_a_label(label: str, expected: str) -> None:
    """D193: a label's words name the invoice value it carries."""
    assert value_name(label, "", "text") == expected


@pytest.mark.parametrize(
    ("html_name", "expected"),
    [
        ("txtSerie", "serie"),
        ("txtCorrelativo", "numero"),
        ("cboTipoDoc", "tipo"),
        ("txtFecha", "fecha"),
        ("txtMonto", "total"),
        ("cboEmisor", "ruc_emisor"),
        ("txtRUCEmisor", "ruc_emisor"),
        ("ctl00$txtSerie", "serie"),
        ("nro_correlativo", "numero"),
    ],
)
def test_value_name_reads_an_html_name(html_name: str, expected: str) -> None:
    """D193: an HTML name's CamelCase, digit and separator parts name the value."""
    assert value_name("", html_name, "text") == expected


@pytest.mark.parametrize(
    ("label", "html_name"),
    [
        ("Cliente", ""),
        ("Código Captcha", ""),
        ("Usuario", ""),
        ("Comentario", ""),
        ("Nombre del Cliente", "txtSerie"),
        ("", "txtCliente"),
        ("", ""),
    ],
)
def test_value_name_returns_none(label: str, html_name: str) -> None:
    """D193: an excluded word or an empty label and name gives no value."""
    assert value_name(label, html_name, "text") is None


@pytest.mark.parametrize(
    ("label", "html_name", "expected"),
    [
        ("Número de Serie", "", "serie"),
        ("Serie", "txtCodigo", "serie"),
        ("Comentario", "txtSerie", "serie"),
    ],
)
def test_value_name_prefers_label_then_name(label: str, html_name: str, expected: str) -> None:
    """D193: a label match wins over the name, and the name backs an unmatched label."""
    assert value_name(label, html_name, "text") == expected


@pytest.mark.parametrize(
    ("options", "tipo", "expected"),
    [
        (["Seleccione", "FACTURA ELECTRONICA", "BOLETA DE VENTA"], "01", "FACTURA ELECTRONICA"),
        (["Seleccione", "FACTURA ELECTRONICA", "BOLETA DE VENTA"], "03", "BOLETA DE VENTA"),
        (["Seleccione", "FACTURA ELECTRONICA", "BOLETA DE VENTA"], "07", None),
        (["FACTURA ELECTRONICA", "FACTURA"], "01", None),
        (["NOTA DE CREDITO"], "01", None),
        (["NOTA DE CREDITO"], "03", None),
        (["FACTURA", "FACTURA DE EXPORTACION"], "01", "FACTURA"),
        (["FACTURA/BOLETA"], "01", None),
        ([], "01", None),
        (["Boleta Electrónica"], "03", "Boleta Electrónica"),
        (["Boléta"], "03", "Boléta"),
    ],
)
def test_tipo_option_names_the_tipo_alone(options: list[str], tipo: str, expected: str | None) -> None:
    """D193: exactly one option naming the tipo, not the other, is returned as-is."""
    assert tipo_option(options, tipo) == expected


@pytest.mark.parametrize(
    ("placeholder", "expected"),
    [
        ("dd/mm/yyyy", "05/11/2026"),
        ("DD-MM-YYYY", "05-11-2026"),
        ("yyyy-mm-dd", "2026-11-05"),
        ("", "2026-11-05"),
        ("fecha", "05/11/2026"),
        ("dd/mm/aaaa", "05/11/2026"),
        ("dd-mm-aaaa", "05-11-2026"),
    ],
)
def test_date_text_follows_the_placeholder(placeholder: str, expected: str) -> None:
    """D193: the stripped placeholder's format decides the date's text."""
    assert date_text(date(2026, 11, 5), placeholder) == expected


@pytest.mark.parametrize(
    ("label", "html_name", "kind", "expected"),
    [
        ("N° documento del adquirente", "", "text", "num_doc_adq"),
        ("Tipo de documento del cliente", "", "select", "doc_adq_label"),
        ("Tipo de documento del cliente", "", "pick", "doc_adq_label"),
        ("RUC del Cliente", "", "text", "num_doc_adq"),
        ("", "txtRucCliente", "text", "num_doc_adq"),
        ("RUC emisor", "", "text", "ruc_emisor"),
        ("RUC", "", "text", "ruc_emisor"),
        ("RUC / DNI / Otros", "buscar_adquirente_tipo_id", "pick", "doc_adq_label"),
        ("RUC del emisor", "buscar_doc_ruc", "text", "ruc_emisor"),
    ],
)
def test_value_name_reads_the_buyer_document(
    label: str, html_name: str, kind: FieldKind, expected: str
) -> None:
    """D219: a buyer word with a document word is the buyer's document; the issuer's RUC stays."""
    assert value_name(label, html_name, kind) == expected


@pytest.mark.parametrize(
    ("options", "code", "expected"),
    [
        (["RUC", "DNI"], "6", "RUC"),
        (["RUC", "DNI"], "1", "DNI"),
        (["RUC", "DNI"], "4", None),
        (["RUC o DNI"], "6", None),
        (["Seleccione", "Registro Único (RUC)"], "6", "Registro Único (RUC)"),
    ],
)
def test_doc_adq_option_names_the_code_alone(options: list[str], code: str, expected: str | None) -> None:
    """D219: the option with the code's word and not the other one is chosen."""
    assert doc_adq_option(options, code) == expected
