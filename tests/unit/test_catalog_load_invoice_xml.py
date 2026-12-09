"""The rows of a UBL invoice XML for the catalog's first load (R-C23, E-D073)."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from invoicebot.catalog_load.invoice_xml import NotAnInvoice, invoice_rows
from invoicebot.extract.ubl import XmlReason, XmlRejected
from invoicebot.modules.catalog.load import LoadRow

NAMESPACES = (
    'xmlns="urn:oasis:names:specification:ubl:schema:xsd:Invoice-2" '
    'xmlns:cac="urn:oasis:names:specification:ubl:schema:xsd:CommonAggregateComponents-2" '
    'xmlns:cbc="urn:oasis:names:specification:ubl:schema:xsd:CommonBasicComponents-2"'
)
SUPPLIER = """
  <cac:AccountingSupplierParty><cac:Party>
    <cac:PartyIdentification><cbc:ID schemeID="{scheme}">20000000001</cbc:ID></cac:PartyIdentification>
    <cac:PartyLegalEntity>
      <cbc:RegistrationName>Proveedor Demo SAC</cbc:RegistrationName>
    </cac:PartyLegalEntity>
  </cac:Party></cac:AccountingSupplierParty>"""
LINE = """
  <cac:InvoiceLine>
    <cbc:InvoicedQuantity unitCode="{unit}">3</cbc:InvoicedQuantity>
    <cac:Item>{descriptions}</cac:Item>{price}
  </cac:InvoiceLine>"""
PRICE = '<cac:Price><cbc:PriceAmount currencyID="PEN">{amount}</cbc:PriceAmount></cac:Price>'


def _description(text: str) -> str:
    return f"<cbc:Description>{text}</cbc:Description>"


def _line(descriptions: str, unit: str = "NIU", amount: str | None = "10.50") -> str:
    price = "" if amount is None else PRICE.format(amount=amount)
    return LINE.format(unit=unit, descriptions=descriptions, price=price)


def _invoice(*lines: str, scheme: str = "6", root: str = "Invoice", declarations: str = NAMESPACES) -> bytes:
    body = SUPPLIER.format(scheme=scheme) + "".join(lines)
    return (
        f'<?xml version="1.0" encoding="UTF-8"?>\n<{root} {declarations}>\n'
        f"  <cbc:ID>F001-1</cbc:ID><cbc:IssueDate>2026-01-05</cbc:IssueDate>"
        f"<cbc:DocumentCurrencyCode>PEN</cbc:DocumentCurrencyCode>{body}\n</{root}>"
    ).encode()


def _rows(data: bytes) -> tuple[LoadRow, ...]:
    return invoice_rows(data, source="facturas", file_ref="ref-1", file_name="f.xml")


def test_two_lines_are_two_rows_with_every_field() -> None:
    """R-C23: supplier, date, currency, unit, price and position come from the invoice."""
    data = _invoice(
        _line(_description("Aceite Demo 1 L")),
        _line(_description("Arroz Demo 5 kg"), unit="KGM", amount="22.9"),
    )

    first, second = invoice_rows(data, source="facturas", file_ref="ref-1", file_name="f.xml")

    assert (first.source, first.file_ref, first.file_name, first.line) == ("facturas", "ref-1", "f.xml", 1)
    assert (first.supplier_ruc, first.supplier_name) == ("20000000001", "Proveedor Demo SAC")
    assert (first.description, first.unit_code, first.amount) == ("Aceite Demo 1 L", "NIU", Decimal("10.50"))
    assert (first.currency, first.priced_on, first.includes_igv) == ("PEN", date(2026, 1, 5), False)
    assert (second.line, second.unit_code, second.amount) == (2, "KGM", Decimal("22.9"))
    assert not first.name_is_claimed


def test_a_line_without_a_price_has_no_amount() -> None:
    """R-C23: a missing PriceAmount is None, the row still stands."""
    [row] = invoice_rows(
        _invoice(_line(_description("Aceite Demo"), amount=None)),
        source="facturas",
        file_ref="r",
        file_name="f.xml",
    )

    assert row.amount is None


def test_a_two_part_description_is_joined_with_a_space() -> None:
    """R-C23: every Item/Description text, joined."""
    [row] = invoice_rows(
        _invoice(_line(_description("Aceite Demo") + _description("1 L"))),
        source="facturas",
        file_ref="r",
        file_name="f.xml",
    )

    assert row.description == "Aceite Demo 1 L"


def test_a_supplier_id_that_is_not_a_ruc_is_none() -> None:
    """R-C23: only schemeID 6 is a RUC."""
    [row] = invoice_rows(
        _invoice(_line(_description("Aceite Demo")), scheme="1"),
        source="facturas",
        file_ref="r",
        file_name="f.xml",
    )

    assert row.supplier_ruc is None


@pytest.mark.parametrize("root", ["CreditNote", "DebitNote", "ApplicationResponse"])
def test_a_note_or_a_cdr_is_not_an_invoice(root: str) -> None:
    """E-D073: these roots are told apart from an unreadable file."""
    with pytest.raises(NotAnInvoice):
        _rows(_invoice(_line(_description("Aceite Demo")), root=root))


def test_an_entity_expansion_document_is_rejected_and_nothing_expands() -> None:
    """R-2.12: a DOCTYPE with an entity is refused before it is parsed."""
    data = (
        b'<?xml version="1.0"?><!DOCTYPE Invoice [<!ENTITY boom "BOOM">]>'
        b"<Invoice><Item>&boom;</Item></Invoice>"
    )

    with pytest.raises(XmlRejected) as caught:
        _rows(data)

    assert caught.value.reason is XmlReason.DOCTYPE


def test_a_backslash_namespace_declaration_still_parses() -> None:
    """R-2.12: the hardened parser's workaround for real SUNAT XML holds here too."""
    declarations = NAMESPACES + ' xmlns:schemaLocation="urn:demo\\bad"'

    [row] = invoice_rows(
        _invoice(_line(_description("Aceite Demo")), declarations=declarations),
        source="facturas",
        file_ref="r",
        file_name="f.xml",
    )

    assert row.description == "Aceite Demo"
