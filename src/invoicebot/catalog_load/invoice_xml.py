"""The described lines of a UBL invoice XML, as rows for the catalog's first load (R-C23).

The XML is parsed with the extractor's hardened parser (R-2.12); this module only walks the tree it
returns. Only an ``Invoice`` is read: credit and debit notes, CDRs and any other XML are not invoices
and are told apart from a file that could not be read (E-D073).
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Final

from lxml import etree  # the tree comes from the hardened parser in extract.ubl

from invoicebot.extract.fields import finite_decimal
from invoicebot.extract.ubl import INVOICE_ROOT, parse_root
from invoicebot.modules.catalog.api import LoadRow

#: The ``schemeID`` of a RUC in a UBL party identification (catalog SUNAT 06).
RUC_SCHEME: Final = "6"


class NotAnInvoice(Exception):
    """The XML is safe but its root is not an ``Invoice``: a note, a CDR or something else."""


def invoice_rows(
    data: bytes, *, source: str, file_ref: str, file_name: str, name_is_claimed: bool = False
) -> tuple[LoadRow, ...]:
    """Return one row per ``InvoiceLine`` of the invoice, in document order.

    Raises:
        XmlRejected: the XML is too large, has a DOCTYPE or is malformed (``extract.ubl``).
        NotAnInvoice: the root is not an ``Invoice``.
    """
    root = parse_root(data)
    if root.xpath("local-name(.)") != INVOICE_ROOT:
        raise NotAnInvoice
    supplier = _first(root, "AccountingSupplierParty")
    ruc = _supplier_ruc(supplier)
    name = _text(_first(_path(supplier, "Party", "PartyLegalEntity"), "RegistrationName"))
    priced_on = _date(_text(_first(root, "IssueDate")))
    currency = _text(_first(root, "DocumentCurrencyCode"))
    return tuple(
        LoadRow(
            source=source,
            file_ref=file_ref,
            file_name=file_name,
            line=position,
            supplier_ruc=ruc,
            supplier_name=name,
            description=" ".join(_texts(_path(line, "Item"), "Description")),
            unit_code=_attribute(_first(line, "InvoicedQuantity"), "unitCode"),
            amount=_amount(_text(_first(_first(line, "Price"), "PriceAmount"))),
            currency=currency,
            priced_on=priced_on,
            includes_igv=False,
            name_is_claimed=name_is_claimed,
        )
        for position, line in enumerate(_children(root, "InvoiceLine"), start=1)
    )


def _supplier_ruc(supplier: etree._Element | None) -> str | None:
    ident = _first(_path(supplier, "Party", "PartyIdentification"), "ID")
    return _text(ident) if _attribute(ident, "schemeID") == RUC_SCHEME else None


def _children(element: etree._Element | None, local_name: str) -> list[etree._Element]:
    """Return the direct children with that local name, whatever their namespace."""
    if element is None:
        return []
    found: list[etree._Element] = element.xpath(f"./*[local-name() = '{local_name}']")
    return found


def _first(element: etree._Element | None, local_name: str) -> etree._Element | None:
    found = _children(element, local_name)
    return found[0] if found else None


def _path(element: etree._Element | None, *names: str) -> etree._Element | None:
    for name in names:
        element = _first(element, name)
    return element


def _text(element: etree._Element | None) -> str | None:
    if element is None or element.text is None:
        return None
    return element.text.strip() or None


def _texts(element: etree._Element | None, local_name: str) -> list[str]:
    return [text for child in _children(element, local_name) if (text := _text(child)) is not None]


def _attribute(element: etree._Element | None, name: str) -> str | None:
    value = None if element is None else element.get(name)
    return None if value is None else value.strip() or None


def _amount(text: str | None) -> Decimal | None:
    return None if text is None else finite_decimal(text)


def _date(text: str | None) -> date | None:
    try:
        return None if text is None else date.fromisoformat(text)
    except ValueError:
        return None
