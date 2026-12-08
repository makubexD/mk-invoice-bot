"""Tests for the hardened UBL reading and the invoice match (R-2.7, R-2.12, R-5.6)."""

from __future__ import annotations

import time
from decimal import Decimal

import pytest

from invoicebot.extract.fields import Field, Reading
from invoicebot.extract.ubl import (
    MAX_DESCRIPTION_CHARS,
    MAX_ID_CHARS,
    MAX_INVOICE_LINES,
    MAX_XML_BYTES,
    XmlCreditNote,
    XmlLine,
    XmlReason,
    XmlRejected,
    credit_note,
    invoice_lines,
    matches_invoice,
    parse_invoice_xml,
    parse_root,
)

# Both values come from tests/synthetic_rucs.txt.
SYNTHETIC_RUC = "20000000001"
SYNTHETIC_RUC_OTHER = "51900000000"
FULL_CONFIDENCE = 1.0

INVOICE_TEMPLATE = """<?xml version="1.0" encoding="UTF-8"?>
<Invoice xmlns="urn:oasis:names:specification:ubl:schema:xsd:Invoice-2"
         xmlns:cac="urn:oasis:names:specification:ubl:schema:xsd:CommonAggregateComponents-2"
         xmlns:cbc="urn:oasis:names:specification:ubl:schema:xsd:CommonBasicComponents-2">
  <cbc:ID>{serie}-{numero}</cbc:ID>
  <cbc:IssueDate>{fecha}</cbc:IssueDate>
  <cbc:InvoiceTypeCode>{tipo}</cbc:InvoiceTypeCode>
  <cac:AccountingSupplierParty>
    <cac:Party>
      <cac:PartyIdentification>
        <cbc:ID schemeID="6">{ruc_emisor}</cbc:ID>
      </cac:PartyIdentification>
      <cac:PartyLegalEntity>
        <cbc:RegistrationName>{razon_social}</cbc:RegistrationName>
      </cac:PartyLegalEntity>
    </cac:Party>
  </cac:AccountingSupplierParty>
  <cac:AccountingCustomerParty>
    <cac:Party>
      <cac:PartyIdentification>
        <cbc:ID schemeID="{tipo_doc_adq}">{num_doc_adq}</cbc:ID>
      </cac:PartyIdentification>
    </cac:Party>
  </cac:AccountingCustomerParty>
  <cac:TaxTotal>
    <cbc:TaxAmount currencyID="PEN">{igv}</cbc:TaxAmount>
    <cac:TaxSubtotal>
      <cbc:TaxAmount currencyID="PEN">{subtotal_igv}</cbc:TaxAmount>
    </cac:TaxSubtotal>
  </cac:TaxTotal>
  <cac:LegalMonetaryTotal>
    <cbc:LineExtensionAmount currencyID="PEN">{base}</cbc:LineExtensionAmount>
    {allowance_element}
    {charge_element}
    <cbc:PayableAmount currencyID="PEN">{total}</cbc:PayableAmount>
  </cac:LegalMonetaryTotal>
  <cac:InvoiceLine>
    <cbc:LineExtensionAmount currencyID="PEN">{base}</cbc:LineExtensionAmount>
    <cac:TaxTotal>
      <cbc:TaxAmount currencyID="PEN">{line_igv}</cbc:TaxAmount>
    </cac:TaxTotal>
  </cac:InvoiceLine>
</Invoice>
"""

DEFAULT_VALUES: dict[str, str | None] = {
    "serie": "F014",
    "numero": "15160",
    "fecha": "2026-11-13",
    "tipo": "01",
    "ruc_emisor": SYNTHETIC_RUC,
    "razon_social": "RESTAURANTE EJEMPLO S.A.C.",
    "tipo_doc_adq": "6",
    "num_doc_adq": SYNTHETIC_RUC_OTHER,
    "base": "40.90",
    "igv": "7.36",
    "subtotal_igv": "9.99",
    "line_igv": "6.09",
    "total": "49.90",
    "service_charge": "1.64",
    "discounts": "0.00",
}

FULL_FIELDS = {
    "ruc_emisor": SYNTHETIC_RUC,
    "tipo": "01",
    "serie": "F014",
    "numero": "15160",
    "fecha_emision": "2026-11-13",
    "razon_social": "RESTAURANTE EJEMPLO S.A.C.",
    "tipo_doc_adq": "6",
    "num_doc_adq": SYNTHETIC_RUC_OTHER,
    "base": "40.90",
    "igv": "7.36",
    "service_charge": "1.64",
    "discounts": "0.00",
    "total": "49.90",
}


def _optional_element(tag: str, amount: str | None) -> str:
    """Return a currency amount element, or nothing when the amount is ``None``."""
    if amount is None:
        return ""
    return f'<cbc:{tag} currencyID="PEN">{amount}</cbc:{tag}>'


def _invoice_xml(**overrides: str | None) -> str:
    """Return the inline invoice XML, applying ``overrides`` to the default values."""
    values = {**DEFAULT_VALUES, **overrides}
    values["charge_element"] = _optional_element("ChargeTotalAmount", values.pop("service_charge"))
    values["allowance_element"] = _optional_element("AllowanceTotalAmount", values.pop("discounts"))
    return INVOICE_TEMPLATE.format_map(values)


def _reading(**overrides: str | None) -> Reading:
    """Return a QR reading with the default match fields, applying ``overrides``."""
    values = {
        "ruc_emisor": SYNTHETIC_RUC,
        "serie": "F014",
        "numero": "15160",
        "total": "49.90",
    }
    values.update(overrides)
    fields = {
        name: Field(value=value, source="qr", confidence=FULL_CONFIDENCE)
        for name, value in values.items()
        if value is not None
    }
    return Reading(fields=fields, document_url=None)


def test_parse_full_invoice_with_service_charge() -> None:
    """R-2.7, R-2.12: a UBL invoice yields the match fields and the document amounts."""
    reading = parse_invoice_xml(_invoice_xml().encode())

    assert reading.document_url is None
    assert {name: field.value for name, field in reading.fields.items()} == FULL_FIELDS
    assert all(field.source == "xml" for field in reading.fields.values())
    assert all(field.confidence == FULL_CONFIDENCE for field in reading.fields.values())


def test_parse_reduced_rate_invoice_without_charges() -> None:
    """R-2.7: a reduced-rate invoice reads its amounts, and absent optional amounts stay absent."""
    reading = parse_invoice_xml(
        _invoice_xml(
            base="45.16",
            igv="4.74",
            total="49.90",
            service_charge=None,
            discounts=None,
        ).encode()
    )

    assert reading.fields["base"].value == "45.16"
    assert reading.fields["igv"].value == "4.74"
    assert reading.fields["total"].value == "49.90"
    assert "service_charge" not in reading.fields
    assert "discounts" not in reading.fields


@pytest.mark.parametrize("amount", ["10000000000", "1E+15", "-10000000000", "1E+999999999", "-1E+999999999"])
def test_parse_invoice_xml_drops_an_amount_too_large_to_store(amount: str) -> None:
    """R-2.12: an amount with more than 10 integer digits is dropped, not stored."""
    reading = parse_invoice_xml(_invoice_xml(base=amount).encode())

    assert "base" not in reading.fields
    assert reading.fields["total"].value == "49.90"


def test_parse_invoice_xml_keeps_the_largest_storable_amount() -> None:
    """R-2.12: an amount with 10 integer digits still fits and is kept."""
    reading = parse_invoice_xml(_invoice_xml(base="9999999999.99").encode())

    assert reading.fields["base"].value == "9999999999.99"


def test_parse_invoice_xml_reads_a_valid_customer_id() -> None:
    """R-2.7: a customer id of the payload shape is stored as num_doc_adq."""
    reading = parse_invoice_xml(_invoice_xml(num_doc_adq=SYNTHETIC_RUC_OTHER).encode())

    assert reading.value("num_doc_adq") == SYNTHETIC_RUC_OTHER


@pytest.mark.parametrize(
    "customer_id",
    [
        pytest.param("201234\n56789", id="embedded-newline"),
        pytest.param("https://x.example", id="url"),
        pytest.param("ABCDEFGHIJKLMNOP", id="sixteen-characters"),
    ],
)
def test_parse_invoice_xml_drops_a_customer_id_of_the_wrong_shape(customer_id: str) -> None:
    """R-2.7: a customer id outside the payload shape leaves num_doc_adq out."""
    reading = parse_invoice_xml(_invoice_xml(num_doc_adq=customer_id).encode())

    assert "num_doc_adq" not in reading.fields


XXE_XML = b"""<?xml version="1.0"?>
<!DOCTYPE Invoice [
  <!ENTITY xxe SYSTEM "file:///etc/passwd">
]>
<Invoice xmlns="urn:oasis:names:specification:ubl:schema:xsd:Invoice-2">
  <cbc:ID xmlns:cbc="urn:oasis:names:specification:ubl:schema:xsd:CommonBasicComponents-2"
          >&xxe;</cbc:ID>
</Invoice>
"""

BILLION_LAUGHS_XML = b"""<?xml version="1.0"?>
<!DOCTYPE lolz [
  <!ENTITY lol "lol">
  <!ENTITY lol1 "&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;">
  <!ENTITY lol2 "&lol1;&lol1;&lol1;&lol1;&lol1;&lol1;&lol1;&lol1;&lol1;&lol1;">
  <!ENTITY lol3 "&lol2;&lol2;&lol2;&lol2;&lol2;&lol2;&lol2;&lol2;&lol2;&lol2;">
  <!ENTITY lol4 "&lol3;&lol3;&lol3;&lol3;&lol3;&lol3;&lol3;&lol3;&lol3;&lol3;">
  <!ENTITY lol5 "&lol4;&lol4;&lol4;&lol4;&lol4;&lol4;&lol4;&lol4;&lol4;&lol4;">
  <!ENTITY lol6 "&lol5;&lol5;&lol5;&lol5;&lol5;&lol5;&lol5;&lol5;&lol5;&lol5;">
  <!ENTITY lol7 "&lol6;&lol6;&lol6;&lol6;&lol6;&lol6;&lol6;&lol6;&lol6;&lol6;">
  <!ENTITY lol8 "&lol7;&lol7;&lol7;&lol7;&lol7;&lol7;&lol7;&lol7;&lol7;&lol7;">
  <!ENTITY lol9 "&lol8;&lol8;&lol8;&lol8;&lol8;&lol8;&lol8;&lol8;&lol8;&lol8;">
]>
<lolz>&lol9;</lolz>
"""

CREDIT_NOTE_XML = b"""<?xml version="1.0"?>
<CreditNote xmlns="urn:oasis:names:specification:ubl:schema:xsd:CreditNote-2">
  <cbc:ID xmlns:cbc="urn:oasis:names:specification:ubl:schema:xsd:CommonBasicComponents-2"
          >F123-1</cbc:ID>
</CreditNote>
"""

UTF16_INVOICE_XML = _invoice_xml().encode("utf-16")
ISO_8859_1_INVOICE_XML = (
    _invoice_xml().replace('encoding="UTF-8"', 'encoding="ISO-8859-1"').encode("iso-8859-1")
)

REJECTED_DOCUMENTS = [
    pytest.param(XXE_XML, XmlReason.DOCTYPE, id="doctype-external-entity"),
    pytest.param(BILLION_LAUGHS_XML, XmlReason.DOCTYPE, id="billion-laughs"),
    pytest.param(b"<!doctype Invoice><Invoice/>", XmlReason.DOCTYPE, id="lowercase-doctype"),
    pytest.param(UTF16_INVOICE_XML, XmlReason.DOCTYPE, id="utf-16-bom"),
    pytest.param(b"x" * (MAX_XML_BYTES + 1), XmlReason.TOO_LARGE, id="one-byte-over-two-megabytes"),
    pytest.param(
        b'<?xml version="1.0"?><Invoice><cbc:ID>F014-15160</cbc:ID>',
        XmlReason.MALFORMED,
        id="truncated",
    ),
    pytest.param(CREDIT_NOTE_XML, XmlReason.NOT_INVOICE, id="credit-note-root"),
]


@pytest.mark.parametrize(("data", "reason"), REJECTED_DOCUMENTS)
def test_parse_invoice_xml_rejects_unsafe_or_wrong_documents(data: bytes, reason: XmlReason) -> None:
    """R-2.12, BR-F09: unsafe, oversized, malformed and non-invoice XML names its reason."""
    with pytest.raises(XmlRejected) as excinfo:
        parse_invoice_xml(data)

    assert excinfo.value.reason is reason


def test_parse_invoice_xml_accepts_a_utf8_invoice() -> None:
    """R-2.12: an invoice declared and encoded as UTF-8 still parses."""
    reading = parse_invoice_xml(_invoice_xml().encode("utf-8"))

    assert reading.value("numero") == "15160"


def test_parse_invoice_xml_rejects_utf16_without_a_bom() -> None:
    """R-2.12: UTF-16 without a BOM does not start a document and is rejected as malformed."""
    data = '<?xml version="1.0"?><Invoice/>'.encode("utf-16-le")

    with pytest.raises(XmlRejected) as excinfo:
        parse_invoice_xml(data)

    assert excinfo.value.reason is XmlReason.MALFORMED


def test_parse_invoice_xml_rejects_text_before_the_root() -> None:
    """R-2.12: plain text before any element is rejected as malformed before lxml sees it."""
    with pytest.raises(XmlRejected) as excinfo:
        parse_invoice_xml(b"hello<Invoice/>")

    assert excinfo.value.reason is XmlReason.MALFORMED


def test_parse_invoice_xml_accepts_a_utf8_bom_and_leading_newline() -> None:
    """R-2.12: a UTF-8 BOM and whitespace before a valid invoice still parse."""
    invoice = _invoice_xml().split("\n", 1)[1].encode()

    reading = parse_invoice_xml(b"\xef\xbb\xbf\n" + invoice)

    assert reading.value("numero") == "15160"


def test_parse_invoice_xml_keeps_a_huge_numero_as_written() -> None:
    """R-S5: a numero of thousands of digits does not raise, so a paid XML is never retried."""
    numero = "1" * 5000

    reading = parse_invoice_xml(_invoice_xml(numero=numero).encode())

    assert reading.fields["numero"].value == numero


def test_parse_invoice_xml_strips_leading_zeros_from_numero() -> None:
    """R-2.7: an ID F001-00000123 yields numero 123, the same value the other readers store."""
    reading = parse_invoice_xml(_invoice_xml(serie="F001", numero="00000123").encode())

    assert reading.value("numero") == "123"


def test_matches_invoice_ignores_zero_padding() -> None:
    """R-5.6: F014-15160 and F014-00015160 are the same invoice."""
    xml = parse_invoice_xml(_invoice_xml(numero="00015160").encode())

    assert matches_invoice(xml, _reading()) is True


def test_matches_invoice_rejects_an_underscore_in_the_number() -> None:
    """R-5.6: a numero with an underscore is not the same number as 15160."""
    xml = parse_invoice_xml(_invoice_xml(numero="1_5160").encode())

    assert matches_invoice(xml, _reading()) is False


@pytest.mark.parametrize(
    "invoice",
    [
        pytest.param(_reading(total="49.91"), id="other-total"),
        pytest.param(_reading(serie="F015"), id="other-serie"),
        pytest.param(_reading(ruc_emisor=SYNTHETIC_RUC_OTHER), id="other-issuer"),
        pytest.param(_reading(numero="15161"), id="other-numero"),
        pytest.param(_reading(total=None), id="missing-total"),
    ],
)
def test_matches_invoice_rejects_a_different_invoice(invoice: Reading) -> None:
    """R-5.6: another total, serie, issuer, numero or a missing field does not match."""
    xml = parse_invoice_xml(_invoice_xml().encode())

    assert matches_invoice(xml, invoice) is False


def test_matches_invoice_rejects_a_field_missing_from_both_readings() -> None:
    """R-5.6: an issuer absent on both sides is not a match."""
    xml = parse_invoice_xml(_invoice_xml(ruc_emisor="").encode())
    invoice = _reading(ruc_emisor=None)

    assert matches_invoice(xml, invoice) is False


def test_parse_invoice_xml_iso_8859_1_declaration_reads_like_utf8() -> None:
    """R-5.6: an ISO-8859-1 invoice, common in SUNAT XML, reads the same as its UTF-8 form."""
    assert parse_invoice_xml(ISO_8859_1_INVOICE_XML) == parse_invoice_xml(_invoice_xml().encode("utf-8"))


@pytest.mark.parametrize(
    "declaration", ['xmlns:schemaLocation="..\\x.xsd"', "xmlns:schemaLocation='..\\x.xsd'"]
)
def test_parse_invoice_xml_ignores_a_backslash_schema_location_namespace(declaration: str) -> None:
    """R-2.12: a root namespace whose value is a relative Windows path is ignored, in either quote style."""
    without = _invoice_xml()
    with_schema_location = without.replace(
        '<Invoice xmlns="urn:oasis:names:specification:ubl:schema:xsd:Invoice-2"',
        f'<Invoice xmlns="urn:oasis:names:specification:ubl:schema:xsd:Invoice-2"\n         {declaration}',
    )
    assert with_schema_location != without

    reading = parse_invoice_xml(with_schema_location.encode())

    assert reading == parse_invoice_xml(without.encode())


def test_parse_invoice_xml_leaves_backslash_namespace_text_untouched() -> None:
    """R-2.12: a backslash xmlns declaration in element text survives the root repair verbatim."""
    note_text = 'xmlns:x="a\\b"'
    invoice = _invoice_xml(razon_social=note_text).replace(
        '<Invoice xmlns="urn:oasis:names:specification:ubl:schema:xsd:Invoice-2"',
        '<Invoice xmlns="urn:oasis:names:specification:ubl:schema:xsd:Invoice-2"\n'
        '         xmlns:extra="a\\b"',
        1,
    )

    reading = parse_invoice_xml(invoice.encode())

    assert reading.value("razon_social") == note_text


def test_parse_invoice_xml_rejects_a_huge_backslash_run_quickly() -> None:
    """R-2.12: a namespace run just under 2 MB is rejected as malformed without stalling.

    The prefixed root keeps the document invalid after the declaration is dropped, so the
    malformed outcome is observable while the repair itself is what must stay bounded.
    """
    root = b'<?xml version="1.0"?><a:Invoice xmlns:a="urn:a\\b">'
    closing = b"</a:Invoice>"
    declaration_prefix = b'xmlns:a="'
    backslashes = MAX_XML_BYTES - len(root) - len(closing) - len(declaration_prefix) - 1
    data = root + declaration_prefix + b"\\" * backslashes + closing
    assert len(data) < MAX_XML_BYTES

    started = time.perf_counter()
    with pytest.raises(XmlRejected) as excinfo:
        parse_invoice_xml(data)
    elapsed = time.perf_counter() - started

    assert excinfo.value.reason is XmlReason.MALFORMED
    assert elapsed < 1.0


@pytest.mark.parametrize(
    ("data", "reason"),
    [
        pytest.param(XXE_XML, XmlReason.DOCTYPE, id="doctype-external-entity"),
        pytest.param(BILLION_LAUGHS_XML, XmlReason.DOCTYPE, id="billion-laughs"),
        pytest.param(b"x" * (MAX_XML_BYTES + 1), XmlReason.TOO_LARGE, id="over-two-megabytes"),
    ],
)
def test_parse_root_applies_the_same_hardening(data: bytes, reason: XmlReason) -> None:
    """R-2.12: the public root parser rejects what parse_invoice_xml rejects, before any entity expands."""
    with pytest.raises(XmlRejected) as excinfo:
        parse_root(data)

    assert excinfo.value.reason is reason


def test_parse_root_returns_any_safe_root_without_judging_it() -> None:
    """R-2.12: a credit note is a safe document; telling it from an invoice is the caller's job."""
    assert parse_root(CREDIT_NOTE_XML).xpath("local-name(.)") == "CreditNote"


def _line_xml(description: str = "Gaseosa A", quantity: str = "10", tax: str | None = "3.60") -> str:
    stated = "" if tax is None else f"<TaxTotal><TaxAmount>{tax}</TaxAmount></TaxTotal>"
    return (
        f"<InvoiceLine><InvoicedQuantity>{quantity}</InvoicedQuantity>"
        f"<LineExtensionAmount>20.00</LineExtensionAmount>{stated}"
        f"<Item><Description>{description}</Description></Item></InvoiceLine>"
    )


def _with_lines(*lines: str) -> bytes:
    namespace = "urn:oasis:names:specification:ubl:schema:xsd:Invoice-2"
    return f'<Invoice xmlns="{namespace}">{"".join(lines)}</Invoice>'.encode()


def test_invoice_lines_reads_each_line_with_its_amount_with_igv() -> None:
    """R-Q68: description, quantity and amount with IGV; no stated tax means no amount."""
    lines = invoice_lines(_with_lines(_line_xml(), _line_xml("Agua", "2", tax=None)))

    assert lines == (
        XmlLine("Gaseosa A", Decimal(10), Decimal("23.60")),
        XmlLine("Agua", Decimal(2), None),
    )


@pytest.mark.parametrize(
    "xml",
    [
        _with_lines(_line_xml(), _line_xml(quantity="NaN")),
        _with_lines(_line_xml(), _line_xml(quantity="0")),
        _with_lines(*[_line_xml()] * (MAX_INVOICE_LINES + 1)),
    ],
    ids=["a quantity that is no number", "a zero quantity", "too many lines"],
)
def test_invoice_lines_with_an_unreadable_line_or_too_many_gives_none(xml: bytes) -> None:
    """R-Q68: a partial list is never returned."""
    assert invoice_lines(xml) == ()


def test_invoice_lines_cuts_a_long_description() -> None:
    """R-Q68: untrusted text is capped."""
    (line,) = invoice_lines(_with_lines(_line_xml("x" * 500)))

    assert len(line.description) == MAX_DESCRIPTION_CHARS


def test_invoice_lines_refuses_a_doctype() -> None:
    """R-2.12: the lines go through the same hardened parser."""
    with pytest.raises(XmlRejected):
        invoice_lines(b'<!DOCTYPE x [<!ENTITY a "b">]>' + _with_lines(_line_xml()))


def _note_xml(doc: str = "FC01-7", total: str = "23.60", ruc: str = SYNTHETIC_RUC) -> bytes:
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<CreditNote xmlns="urn:oasis:names:specification:ubl:schema:xsd:CreditNote-2"
    xmlns:cac="urn:cac" xmlns:cbc="urn:cbc">
  <cbc:ID>{doc}</cbc:ID>
  <cbc:DocumentCurrencyCode>PEN</cbc:DocumentCurrencyCode>
  <cac:AccountingSupplierParty><cac:Party><cac:PartyIdentification>
    <cbc:ID schemeID="6">{ruc}</cbc:ID>
  </cac:PartyIdentification></cac:Party></cac:AccountingSupplierParty>
  <cac:LegalMonetaryTotal><cbc:PayableAmount>{total}</cbc:PayableAmount></cac:LegalMonetaryTotal>
</CreditNote>""".encode()


def test_credit_note_reads_number_issuer_total_and_currency() -> None:
    """R-Q71: what a credit note states."""
    expected = XmlCreditNote("FC01-7", SYNTHETIC_RUC, Decimal("23.60"), "PEN")

    assert credit_note(_note_xml(doc="FC01-00000007")) == expected


def test_credit_note_is_none_for_another_root() -> None:
    """R-Q71: an invoice is no credit note."""
    assert credit_note(_with_lines(_line_xml())) is None


def test_credit_note_refuses_a_doctype() -> None:
    """R-2.12: a credit note goes through the same hardened parser."""
    with pytest.raises(XmlRejected):
        credit_note(b'<!DOCTYPE x [<!ENTITY a "b">]>' + _note_xml())


@pytest.mark.parametrize(
    ("note", "field"),
    [
        (_note_xml(doc="F" * MAX_ID_CHARS + "-1"), "doc"),
        (_note_xml(ruc="2" * (MAX_ID_CHARS + 1)), "issuer"),
        (_note_xml(total="10000000000"), "total"),
        (_note_xml(total="-1"), "total"),
        (_note_xml(total="NaN"), "total"),
    ],
    ids=["long-number", "long-issuer", "huge-total", "negative-total", "not-a-number"],
)
def test_credit_note_drops_a_value_out_of_bounds(note: bytes, field: str) -> None:
    """R-2.12: a value no record could hold is not read."""
    read = credit_note(note)

    assert read is not None
    assert getattr(read, field) is None


def test_credit_note_over_the_size_cap_is_refused() -> None:
    """R-2.12: the size is checked before parsing."""
    with pytest.raises(XmlRejected):
        credit_note(_note_xml() + b" " * MAX_XML_BYTES)


def test_parse_invoice_xml_still_refuses_a_credit_note() -> None:
    """R-2.12: what capture reads does not change."""
    with pytest.raises(XmlRejected) as caught:
        parse_invoice_xml(_note_xml())

    assert caught.value.reason is XmlReason.NOT_INVOICE
