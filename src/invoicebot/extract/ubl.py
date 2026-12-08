"""Hardened UBL 2.1 reading of an invoice XML (R-2.7, R-2.12, R-5.6).

Only the fields the R-5.6 match needs and the amounts of R-2.7 are read (D57). Every XML,
whatever its source, goes through the same parser: no entity resolution, no DTD loading and
no network access, and a ``DOCTYPE``, a UTF-16 or UTF-32 byte-order mark (where the byte
scan for ``DOCTYPE`` would not see it), a document over 2 MB, one whose first byte after an
optional UTF-8 BOM and ASCII whitespace is not ``<``, or one holding a NUL byte is rejected
before lxml sees it.
A single-byte declared encoding such as ISO-8859-1, common in SUNAT XML, is read. Elements
are found by local name, so the namespace prefix does not matter. A namespace declaration
libxml2 rejects for a backslash URI, seen in real SUNAT XML, is dropped on a retry, but only
inside the root start tag, which is found in a bounded prefix of the document.
"""

from __future__ import annotations

import re
from decimal import Decimal
from enum import StrEnum
from typing import NamedTuple

from lxml import etree  # parser hardened in parse_invoice_xml (R-2.12)

from invoicebot.extract.fields import FULL_CONFIDENCE, Field, Reading, finite_decimal
from invoicebot.extract.qr_payload import NUM_DOC_ADQ_PATTERN, canonical_numero
from invoicebot.xml_parser import hardened_parser

MAX_XML_BYTES = 2 * 1024 * 1024
DOCTYPE_MARKER = b"<!doctype"
#: A UTF-8 BOM is allowed before the document's first element (R-2.12).
UTF8_BOM = b"\xef\xbb\xbf"
ASCII_WHITESPACE = b" \t\r\n"
#: The first amount with 11 integer digits; the typed amount columns are NUMERIC(12, 2).
AMOUNT_LIMIT = Decimal(10) ** 10

#: A longer numero is never given to ``int()``, which raises on a few thousand digits.
MAX_NUMERO_CHARS = 20
# A UTF-16 LE BOM also starts a UTF-32 LE document; UTF-32 BE needs its own entry.
REJECTED_BOMS = (b"\xff\xfe", b"\xfe\xff", b"\x00\x00\xfe\xff")
INVOICE_ROOT = "Invoice"
CREDIT_NOTE_ROOT = "CreditNote"
#: The longest document number, party id or currency taken from a credit note.
MAX_ID_CHARS = 40
#: The most lines read from an invoice, and characters of each description (R-Q68).
MAX_INVOICE_LINES = 500
MAX_DESCRIPTION_CHARS = 200
MAX_BUYER_CHARS = 40
# The repair reads only this much of a document: enough for an XML declaration and the root
# start tag, and small enough that a crafted prefix cannot stall the scan.
ROOT_TAG_SCAN_BYTES = 16 * 1024
# Bounds on the pieces of a namespace declaration, so a crafted attribute cannot make the
# pattern backtrack over a long run of backslashes.
MAX_NAMESPACE_NAME_BYTES = 256
MAX_NAMESPACE_URI_BYTES = 1024
XML_NAME_START_BYTES = frozenset(b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz_:")
# libxml2 refuses a namespace URI containing a backslash, as in the two real SUNAT XMLs
# that declare ``xmlns:schemaLocation="..\x.xsd"`` (S0.2 finding 4). Such a declaration is
# dropped only after the parser has rejected the document for that reason (R-2.12).
BACKSLASH_NAMESPACE_DECLARATION = re.compile(
    rb"""xmlns:[^\s=<>"']{0,%d}=(?:"[^"]{0,%d}\\[^"]{0,%d}"|'[^']{0,%d}\\[^']{0,%d}')"""
    % (
        MAX_NAMESPACE_NAME_BYTES,
        MAX_NAMESPACE_URI_BYTES,
        MAX_NAMESPACE_URI_BYTES,
        MAX_NAMESPACE_URI_BYTES,
        MAX_NAMESPACE_URI_BYTES,
    )
)
AMOUNT_ELEMENTS = (
    ("base", "LineExtensionAmount"),
    ("service_charge", "ChargeTotalAmount"),
    ("discounts", "AllowanceTotalAmount"),
    ("total", "PayableAmount"),
)


class XmlReason(StrEnum):
    """Why an XML was rejected; every reason maps to BR-F09 at the caller (R-2.12)."""

    TOO_LARGE = "too_large"
    DOCTYPE = "doctype"
    MALFORMED = "malformed"
    NOT_INVOICE = "not_invoice"


class XmlRejected(Exception):
    """An XML that cannot be read safely or is not an invoice (BR-F09, R-2.12)."""

    def __init__(self, reason: XmlReason) -> None:
        super().__init__(reason.value)
        self.reason = reason


def parse_invoice_xml(data: bytes) -> Reading:
    """Read the match fields and amounts from a UBL invoice XML (R-2.7, R-2.12).

    Raises:
        XmlRejected: with ``too_large``, ``doctype``, ``malformed`` or ``not_invoice``.
    """
    return Reading(fields=_read_fields(_invoice_root(data)), document_url=None)


def invoice_currency(data: bytes) -> str | None:
    """Return the invoice's ``DocumentCurrencyCode`` as written, if it has one.

    Raises:
        XmlRejected: as :func:`parse_invoice_xml` does.
    """
    return _text(_child(_invoice_root(data), "DocumentCurrencyCode"))


def invoice_buyer(data: bytes) -> str | None:
    """Return the buyer's document number as written: a foreign one has no fixed shape.

    Raises:
        XmlRejected: as :func:`parse_invoice_xml` does.
    """
    found = _text(_party_id(_child(_invoice_root(data), "AccountingCustomerParty")))
    return None if found is None else found[:MAX_BUYER_CHARS]


class XmlCreditNote(NamedTuple):
    """What a credit note states; each is None when absent or out of bounds."""

    doc: str | None
    issuer: str | None
    total: Decimal | None
    currency: str | None


def credit_note(data: bytes) -> XmlCreditNote | None:
    """Return what a UBL credit note states, or None when the XML is another document (R-Q71).

    Raises:
        XmlRejected: as :func:`parse_root` does.
    """
    root = parse_root(data)
    if root.xpath("local-name(.)") != CREDIT_NOTE_ROOT:
        return None
    fields: dict[str, Field] = {}
    _add_id(fields, _short(_child(root, "ID")))
    serie, numero = fields.get("serie"), fields.get("numero")
    return XmlCreditNote(
        doc=None if serie is None or numero is None else f"{serie.value}-{numero.value}",
        issuer=_short(_party_id(_child(root, "AccountingSupplierParty"))),
        total=_bounded(_path(root, "LegalMonetaryTotal", "PayableAmount")),
        currency=_short(_child(root, "DocumentCurrencyCode")),
    )


def _short(element: etree._Element | None) -> str | None:
    """The element's text when it is no longer than an identifier can be."""
    found = _text(element)
    return None if found is None or len(found) > MAX_ID_CHARS else found


class XmlLine(NamedTuple):
    """One invoiced line; ``amount`` includes IGV and is None when the line states no tax."""

    description: str
    quantity: Decimal
    amount: Decimal | None


def invoice_lines(data: bytes) -> tuple[XmlLine, ...]:
    """Return the invoice's lines, or none when one cannot be read or there are too many (R-Q68).

    A partial list would look like goods that were never invoiced, so it is all of them or nothing.

    Raises:
        XmlRejected: as :func:`parse_invoice_xml` does.
    """
    elements = _invoice_root(data).xpath("./*[local-name() = 'InvoiceLine']")
    if len(elements) > MAX_INVOICE_LINES:
        return ()
    lines = [line for line in map(_line, elements) if line is not None]
    return tuple(lines) if len(lines) == len(elements) else ()


def _line(element: etree._Element) -> XmlLine | None:
    description = _text(_path(element, "Item", "Description"))
    quantity = _bounded(_child(element, "InvoicedQuantity"))
    if description is None or quantity is None or quantity <= 0:
        return None
    net = _bounded(_child(element, "LineExtensionAmount"))
    tax = _bounded(_path(element, "TaxTotal", "TaxAmount"))
    amount = None if net is None or tax is None else net + tax
    return XmlLine(description[:MAX_DESCRIPTION_CHARS], quantity, amount)


def _bounded(element: etree._Element | None) -> Decimal | None:
    """The element's number when it is finite, not negative and below the amount limit."""
    value = finite_decimal(_text(element) or "")
    return value if value is not None and 0 <= value < AMOUNT_LIMIT else None


def _invoice_root(data: bytes) -> etree._Element:
    """Return the root of an invoice XML that passed every guard (R-2.12)."""
    root = parse_root(data)
    if root.xpath("local-name(.)") != INVOICE_ROOT:
        raise XmlRejected(XmlReason.NOT_INVOICE)
    return root


def parse_root(data: bytes) -> etree._Element:
    """Return the root of an XML document, parsed with every hardening of R-2.12.

    It checks the size, refuses a DOCTYPE and any non-UTF-8 byte order, and never expands an entity.
    It does not check what kind of document the root is.

    Raises:
        XmlRejected: with ``too_large``, ``doctype`` or ``malformed``.
    """
    if len(data) > MAX_XML_BYTES:
        raise XmlRejected(XmlReason.TOO_LARGE)
    if data.startswith(REJECTED_BOMS) or DOCTYPE_MARKER in data.lower():
        raise XmlRejected(XmlReason.DOCTYPE)
    leading = data.removeprefix(UTF8_BOM).lstrip(ASCII_WHITESPACE)
    # A NUL cannot occur in XML. XML requires a BOM on UTF-16 and UTF-32, so a BOM-less
    # document that reaches here with one is rejected rather than auto-detected by lxml.
    if not leading.startswith(b"<") or b"\x00" in leading:
        raise XmlRejected(XmlReason.MALFORMED)

    try:
        root = _parse_root(data)
    except etree.XMLSyntaxError as exc:
        raise XmlRejected(XmlReason.MALFORMED) from exc

    docinfo = root.getroottree().docinfo
    if docinfo.doctype or docinfo.internalDTD is not None:
        raise XmlRejected(XmlReason.DOCTYPE)
    return root


def _parse_root(data: bytes) -> etree._Element:
    """Parse ``data`` with the hardened parser, retrying without a rejected namespace (R-2.12).

    libxml2 refuses a namespace URI with a backslash, as in the ``xmlns:schemaLocation``
    of two real SUNAT XMLs. Only on that error is the declaration dropped and the document
    parsed again, so a document that already parses is never rewritten.
    """
    parser = hardened_parser()
    try:
        return etree.fromstring(data, parser)
    except etree.XMLSyntaxError:
        if not _only_invalid_namespace_uris(parser.error_log):
            raise
        return etree.fromstring(_without_backslash_namespace_declarations(data), hardened_parser())


def _without_backslash_namespace_declarations(data: bytes) -> bytes:
    """Drop backslash ``xmlns:`` declarations from the root start tag only (R-2.12).

    The start tag is located in a prefix bounded by ``ROOT_TAG_SCAN_BYTES``. When the
    prefix holds no complete start tag the document is returned unchanged, so the original
    parse error stands. Element text and the rest of the document are never rewritten.
    """
    start_tag = _root_start_tag(data)
    if start_tag is None:
        return data
    start, end = start_tag
    repaired = BACKSLASH_NAMESPACE_DECLARATION.sub(b"", data[start:end])
    return data[:start] + repaired + data[end:]


def _root_start_tag(data: bytes) -> tuple[int, int] | None:
    """Return the bounds of the root element's start tag in the bounded prefix, if complete.

    The XML declaration, comments and processing instructions before the root are skipped;
    the root start tag is the first ``<`` followed by a name character, up to the first
    ``>``. ``None`` means the prefix did not hold a complete start tag, so nothing is
    repaired.
    """
    prefix = data[:ROOT_TAG_SCAN_BYTES]
    position = 0
    while position < len(prefix):
        opening = prefix.find(b"<", position)
        if opening == -1:
            return None
        if prefix.startswith(b"<!--", opening):
            comment_end = prefix.find(b"-->", opening + 4)
            if comment_end == -1:
                return None
            position = comment_end + 3
        elif prefix.startswith(b"<?", opening):
            instruction_end = prefix.find(b"?>", opening + 2)
            if instruction_end == -1:
                return None
            position = instruction_end + 2
        elif opening + 1 < len(prefix) and prefix[opening + 1] in XML_NAME_START_BYTES:
            tag_end = prefix.find(b">", opening + 1)
            return None if tag_end == -1 else (opening, tag_end + 1)
        else:
            position = opening + 1
    return None


def _only_invalid_namespace_uris(error_log: etree._ListErrorLog) -> bool:
    """Return whether one parse failed only for a namespace URI libxml2 cannot read.

    The parser's own log is checked, not the exception's: lxml appends each parse's errors
    to a log that is not cleared between parses, so the exception would carry older entries.
    """
    return bool(error_log) and all(entry.type_name == "WAR_NS_URI" for entry in error_log)


def matches_invoice(xml: Reading, invoice: Reading) -> bool:
    """Return whether ``xml`` is the same invoice as ``invoice`` (R-5.6).

    Compares the issuer RUC, the serie, the numero as a number and the total. A reading
    missing any of those fields does not match.
    """
    xml_ruc = xml.value("ruc_emisor")
    if xml_ruc is None or xml_ruc != invoice.value("ruc_emisor"):
        return False
    xml_serie = xml.value("serie")
    if xml_serie is None or xml_serie != invoice.value("serie"):
        return False
    xml_number = integer(xml.value("numero"))
    invoice_number = integer(invoice.value("numero"))
    if xml_number is None or invoice_number is None or xml_number != invoice_number:
        return False
    xml_total = xml.amount("total")
    invoice_total = invoice.amount("total")
    return xml_total is not None and xml_total == invoice_total


def _read_fields(root: etree._Element) -> dict[str, Field]:
    """Return the fields this reader takes, all XML-sourced at full confidence (R-2.6)."""
    fields: dict[str, Field] = {}
    _add_id(fields, _text(_child(root, "ID")))
    _add(fields, "fecha_emision", _text(_child(root, "IssueDate")))
    _add(fields, "tipo", _text(_child(root, "InvoiceTypeCode")))

    supplier = _child(root, "AccountingSupplierParty")
    _add(fields, "ruc_emisor", _text(_party_id(supplier)))
    _add(fields, "razon_social", _text(_party_legal_name(supplier)))

    customer_id = _party_id(_child(root, "AccountingCustomerParty"))
    customer_id_text = _text(customer_id)
    if customer_id_text is not None and NUM_DOC_ADQ_PATTERN.fullmatch(customer_id_text):
        _add(fields, "num_doc_adq", customer_id_text)
    if customer_id is not None:
        _add(fields, "tipo_doc_adq", _attribute(customer_id, "schemeID"))

    _read_amounts(fields, _child(root, "LegalMonetaryTotal"))
    _add_amount(fields, "igv", _tax_amount(root))
    return fields


def _read_amounts(fields: dict[str, Field], monetary_total: etree._Element | None) -> None:
    """Store each amount found under ``LegalMonetaryTotal`` (R-2.7)."""
    for name, local_name in AMOUNT_ELEMENTS:
        _add_amount(fields, name, _text(_child(monetary_total, local_name)))


def _party_id(party: etree._Element | None) -> etree._Element | None:
    """Return ``Party/PartyIdentification/ID`` for a supplier or customer party."""
    return _path(party, "Party", "PartyIdentification", "ID")


def _party_legal_name(party: etree._Element | None) -> etree._Element | None:
    """Return ``Party/PartyLegalEntity/RegistrationName`` for a supplier or customer party."""
    return _path(party, "Party", "PartyLegalEntity", "RegistrationName")


def _tax_amount(root: etree._Element) -> str | None:
    """Return the document-level IGV amount (R-2.7).

    Only a ``TaxTotal`` that is a direct child of the invoice counts: an ``InvoiceLine``
    carries its own ``TaxTotal``, and a ``TaxSubtotal`` carries its own ``TaxAmount``.
    """
    for tax_total in root.xpath("./*[local-name() = 'TaxTotal']"):
        amount = _text(_child(tax_total, "TaxAmount"))
        if amount is not None:
            return amount
    return None


def _add_id(fields: dict[str, Field], value: str | None) -> None:
    """Split the document ID into ``serie`` and ``numero`` (``F014-15160``)."""
    if value is None:
        return
    serie, separator, numero = value.partition("-")
    if separator and serie and numero:
        _add(fields, "serie", serie)
        # A non-digit numero is kept as the XML wrote it, so only a plain number is canonicalized.
        plain = len(numero) <= MAX_NUMERO_CHARS and numero.isascii() and numero.isdigit()
        value = canonical_numero(numero) if plain else numero
        _add(fields, "numero", value)


def _add(fields: dict[str, Field], name: str, value: str | None) -> None:
    """Store ``value`` when it is present; a missing optional value stays absent."""
    if value is not None:
        fields[name] = Field(value=value, source="xml", confidence=FULL_CONFIDENCE)


def _add_amount(fields: dict[str, Field], name: str, value: str | None) -> None:
    """Store a finite decimal amount, or nothing when it is absent, not finite or too large.

    An amount of :data:`AMOUNT_LIMIT` or more cannot fit the typed ``NUMERIC(12, 2)`` columns,
    so it is dropped like a non-number instead of failing the save (R-2.12).
    """
    amount = finite_decimal(value) if value is not None else None
    # copy_abs, not abs: abs() applies the decimal context and raises Overflow on 1E+999999999.
    if amount is not None and amount.copy_abs() < AMOUNT_LIMIT:
        fields[name] = Field(value=str(amount), source="xml", confidence=FULL_CONFIDENCE)


def _child(element: etree._Element | None, local_name: str) -> etree._Element | None:
    """Return the direct child of ``element`` with that local name, if any."""
    if element is None:
        return None
    matches = element.xpath(f"./*[local-name() = '{local_name}']")
    return matches[0] if matches else None


def _path(element: etree._Element | None, *names: str) -> etree._Element | None:
    """Return the element reached by walking direct children with these local names."""
    current = element
    for name in names:
        current = _child(current, name)
        if current is None:
            return None
    return current


def _text(element: etree._Element | None) -> str | None:
    """Return the stripped text of ``element``, or ``None`` when it is absent or empty."""
    if element is None or element.text is None:
        return None
    return element.text.strip() or None


def _attribute(element: etree._Element, name: str) -> str | None:
    """Return the stripped attribute ``name`` of ``element``, or ``None`` when absent or empty."""
    value = element.get(name)
    if value is None:
        return None
    return value.strip() or None


def integer(value: str | None) -> int | None:
    """Return ``value`` as an integer, or ``None`` when it is absent, too long or not a number.

    Only ASCII digits count: ``int`` accepts underscores and Unicode digits, which would
    make a different numero compare equal (R-5.6).
    """
    if value is None or len(value) > MAX_NUMERO_CHARS or not (value.isascii() and value.isdigit()):
        return None
    return int(value)
