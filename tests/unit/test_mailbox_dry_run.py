"""Tests for the mailbox dry-run classifier and the bank statement rule (R-9.16)."""

from __future__ import annotations

import csv
import io
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from invoicebot.kernel.files import FileReader, FileText, MediaFile
from invoicebot.modules.bank.api import statement_rule
from invoicebot.modules.bank.settings import BankAccount
from invoicebot.modules.expenses.mail_filing import MAX_BYTES
from invoicebot.modules.expenses.mailbox_dry_run import (
    CSV_COLUMNS,
    SEARCH_TOP,
    InventoryEntry,
    Mail,
    MailAttachment,
    MailCheck,
    Row,
    StatementRule,
    _is_capped,
    classify,
    csv_bytes,
    read_mail,
)
from invoicebot.text import escape_formula

_RUC = "20000000001"
_ISSUER = "20000000002"
_OTHER_BUYER = "20000000003"
_RECEIVED = date(2025, 12, 30)
_TODAY = date(2026, 11, 30)
_SENDER = '"Proveedor Uno" <facturas@proveedor.example>'
_STATEMENT_NAME = "2026-01_BANCO-A_SOL_1234.pdf"
_INVOICE_READ = FileText("", doc="F001-123", issuer=_RUC, kind="factura", buyer=_RUC)


class _Reader:
    """A fake FileReader: each file's FileText by name, an invoice by default."""

    def __init__(self, texts: dict[str, FileText] | None = None) -> None:
        self._texts = texts or {}

    async def read(self, file: MediaFile) -> FileText:
        return self._texts.get(file.name, _INVOICE_READ)


def _pdf(name: str = "factura.pdf", extra: int = 0) -> MediaFile:
    return MediaFile(data=b"%PDF-1.4\n" + b"x" * extra, mime="application/pdf", name=name)


def _xml(name: str = "factura.xml") -> MediaFile:
    return MediaFile(data=b"<xml/>", mime="application/xml", name=name)


def _rule(name: str) -> tuple[int, str] | None:
    return (2026, name) if name == _STATEMENT_NAME else None


def _pdf_text(
    issuer: str = _ISSUER,
    buyer: str = _RUC,
    total: str = "Importe Total: S/ 118.00",
    doc: str = "FACTURA F001-123",
) -> str:
    return f"{doc}\nRUC {issuer}\nCliente RUC {buyer}\n{total}"


def _guia_text(number: str = "EG01-0000005") -> str:
    return f"GUÍA DE REMISIÓN ELECTRÓNICA {number}\nRUC {_RUC}"


@dataclass(frozen=True)
class _Message:
    id: str
    received_at: datetime
    sender: str


@dataclass(frozen=True)
class _Attachment:
    id: str
    name: str
    size: int


class _Mailbox:
    """A DryRunMailbox over one message's attachments and their bytes."""

    def __init__(self, attachments: dict[str, tuple[str, bytes]]) -> None:
        self._attachments = attachments

    async def attachments(self, message_id: str) -> list[_Attachment]:
        return [
            _Attachment(attachment_id, name, len(data))
            for attachment_id, (name, data) in self._attachments.items()
        ]

    async def download(self, message_id: str, attachment_id: str, max_bytes: int) -> bytes:
        return self._attachments[attachment_id][1]


async def _classify(
    files: list[MediaFile],
    inventory: list[InventoryEntry] | None = None,
    sender: str = _SENDER,
    rule: StatementRule = _rule,
    reader: FileReader | None = None,
    buyer_ruc: str = _RUC,
) -> list[Row]:
    positioned = [MailAttachment(position, file) for position, file in enumerate(files)]
    return await classify(
        Mail("m-1", _RECEIVED, sender),
        positioned,
        MailCheck(reader or _Reader(), rule, inventory or [], buyer_ruc),
        _TODAY,
    )


async def test_read_mail_returns_rows_and_downloaded_files() -> None:
    """R-9.16: read_mail returns the message's rows and the downloaded attachments that went into classify."""
    pdf = _pdf()
    xml = _xml()
    mailbox = _Mailbox({"a1": ("factura.pdf", pdf.data), "a2": ("factura.xml", xml.data)})
    message = _Message("m-1", datetime(2025, 12, 30, 12, 0, tzinfo=UTC), _SENDER)

    read = await read_mail(mailbox, message, MailCheck(_Reader(), _rule, [], _RUC), _TODAY)

    assert read.files == [
        MailAttachment(0, MediaFile(pdf.data, "application/pdf", "factura.pdf")),
        MailAttachment(1, MediaFile(xml.data, "application/xml", "factura.xml")),
    ]
    assert [(row.status, row.proposed_name) for row in read.rows] == [("ok", "Factura_F001-123.pdf")]


async def test_invoice_with_xml_proposes_factura_name_in_mail_year() -> None:
    """R-9.16: a PDF with a matching XML proposes Factura_F001-123.pdf under the mail's year."""
    rows = await _classify([_pdf(), _xml()])

    assert rows == [
        Row(
            message_id="m-1",
            received=_RECEIVED,
            sender_domain="proveedor.example",
            attachment_kind="invoice",
            proposed_folder="Empresa/Facturas/2025",
            proposed_name="Factura_F001-123.pdf",
            status="ok",
            reason="",
        )
    ]


async def test_ok_invoice_row_carries_pdf_position_doc_total_currency_and_issuer() -> None:
    """R-9.16: an ok invoice row carries the paired PDF position and the XML doc, total, currency, issuer."""
    read = FileText(
        "",
        doc="F001-123",
        issuer=_RUC,
        kind="factura",
        total=Decimal("118.00"),
        currency="PEN",
        buyer=_RUC,
    )
    reader = _Reader({"factura.xml": read})

    rows = await _classify([_pdf("escaneo.pdf"), _xml()], reader=reader)

    row = rows[0]
    assert (row.status, row.file_position) == ("ok", 0)
    assert (row.doc, row.total, row.currency, row.issuer) == (
        "F001-123",
        Decimal("118.00"),
        "PEN",
        _RUC,
    )


async def test_statement_row_carries_its_pdf_position() -> None:
    """R-9.16: a statement row carries the mail position of its PDF."""
    image = MediaFile(data=b"\xff\xd8\xff\xe0foto", mime="image/jpeg", name="foto.jpg")

    rows = await _classify([image, _pdf(_STATEMENT_NAME)])

    assert len(rows) == 1
    assert rows[0].file_position == 1


async def test_needs_human_row_carries_none_of_the_filing_fields() -> None:
    """R-9.16: a needs-human row keeps the default issuer, position, doc, total and currency."""
    rows = await _classify([_pdf()])

    assert len(rows) == 1
    assert rows[0].status == "needs-human"
    assert (
        rows[0].issuer,
        rows[0].file_position,
        rows[0].doc,
        rows[0].total,
        rows[0].currency,
    ) == (None, None, None, None, None)


async def test_invoice_number_in_inventory_is_duplicate() -> None:
    """R-9.16: an invoice whose (ruc, serie_numero) is in the inventory is a duplicate."""
    inventory = [InventoryEntry(_RUC, "F001-123", "otro.pdf", 1)]

    rows = await _classify([_pdf(), _xml()], inventory)

    assert (rows[0].status, rows[0].reason) == ("duplicate", "inventory")


async def test_invoice_with_same_name_and_size_in_inventory_is_duplicate() -> None:
    """R-9.16: an invoice with no RUC match but the same name and size as an inventory file is a duplicate."""
    pdf = _pdf()
    inventory = [InventoryEntry(None, None, "Factura_F001-123.pdf", len(pdf.data))]

    rows = await _classify([pdf, _xml()], inventory)

    assert (rows[0].status, rows[0].reason) == ("duplicate", "inventory")


async def test_pdf_without_xml_needs_human() -> None:
    """R-9.16: a PDF with no XML beside it and empty text needs a human, reason pdf unreadable: text."""
    rows = await _classify([_pdf()])

    assert len(rows) == 1
    assert (rows[0].status, rows[0].reason) == ("needs-human", "pdf unreadable: text")
    assert (rows[0].attachment_kind, rows[0].proposed_folder) == ("invoice", None)
    assert rows[0].proposed_name == "att-0.pdf"


async def test_pdf_only_mail_reads_the_invoice_from_its_text() -> None:
    """R-9.16: a PDF with no XML and readable invoice text is one ok row, reason read from pdf."""
    reader = _Reader({"factura.pdf": FileText(_pdf_text())})

    rows = await _classify([_pdf()], reader=reader)

    assert len(rows) == 1
    row = rows[0]
    assert (row.status, row.reason) == ("ok", "read from pdf")
    assert (row.attachment_kind, row.proposed_folder, row.proposed_name) == (
        "invoice",
        "Empresa/Facturas/2025",
        "Factura_F001-123.pdf",
    )
    assert (row.issuer, row.file_position, row.doc, row.total, row.currency) == (
        _ISSUER,
        0,
        "F001-123",
        Decimal("118.00"),
        "PEN",
    )


async def test_pdf_with_another_buyer_is_unreadable_buyer() -> None:
    """R-9.16: a PDF whose buyer RUC is not the company RUC is needs-human, pdf unreadable: buyer."""
    reader = _Reader({"factura.pdf": FileText(_pdf_text(buyer=_OTHER_BUYER))})

    rows = await _classify([_pdf()], reader=reader)

    assert len(rows) == 1
    assert (rows[0].status, rows[0].reason) == ("needs-human", "pdf unreadable: buyer")
    assert rows[0].proposed_name == "att-0.pdf"


async def test_pdf_without_a_total_is_unreadable_total() -> None:
    """R-9.16: a PDF with no total amount is needs-human, pdf unreadable: total."""
    reader = _Reader({"factura.pdf": FileText(_pdf_text(total=""))})

    rows = await _classify([_pdf()], reader=reader)

    assert len(rows) == 1
    assert (rows[0].status, rows[0].reason) == ("needs-human", "pdf unreadable: total")
    assert rows[0].proposed_name == "att-0.pdf"


async def test_second_pdf_with_same_doc_in_one_mail_is_duplicate() -> None:
    """R-9.16: a second PDF with the same number in one mail is a duplicate, reason same mail."""
    text = FileText(_pdf_text())
    reader = _Reader({"uno.pdf": text, "dos.pdf": text})

    rows = await _classify([_pdf("uno.pdf"), _pdf("dos.pdf")], reader=reader)

    assert [(row.status, row.reason) for row in rows] == [
        ("ok", "read from pdf"),
        ("duplicate", "same mail"),
    ]


async def test_invoice_with_one_guia_gives_guia_row_in_invoice_folder() -> None:
    """R-9.16: one invoice and one guía give an ok guía row and the invoice's guia_docs."""
    reader = _Reader({"factura.pdf": FileText(_pdf_text()), "guia.pdf": FileText(_guia_text())})

    rows = await _classify([_pdf("factura.pdf"), _pdf("guia.pdf")], reader=reader)

    assert len(rows) == 2
    invoice, guia = rows
    assert (invoice.attachment_kind, invoice.status, invoice.reason) == ("invoice", "ok", "read from pdf")
    assert invoice.guia_docs == ("EG01-5",)
    assert guia == Row(
        message_id="m-1",
        received=_RECEIVED,
        sender_domain="proveedor.example",
        attachment_kind="guia",
        proposed_folder="Empresa/Facturas/2025",
        proposed_name="Guia_F001-123_EG01-5.pdf",
        status="ok",
        reason="guia of invoice",
    )
    assert (guia.file_position, guia.guia) == (1, "EG01-5")


async def test_guia_with_two_invoices_needs_human_several_invoices() -> None:
    """R-9.16: a guía in a mail with two ok invoices is needs-human, guia: several invoices."""
    reader = _Reader(
        {
            "uno.pdf": FileText(_pdf_text(doc="FACTURA F001-123")),
            "dos.pdf": FileText(_pdf_text(doc="FACTURA F001-124")),
            "guia.pdf": FileText(_guia_text()),
        }
    )

    rows = await _classify([_pdf("uno.pdf"), _pdf("dos.pdf"), _pdf("guia.pdf")], reader=reader)

    assert len(rows) == 3
    assert (rows[2].status, rows[2].reason) == ("needs-human", "guia: several invoices")
    assert (rows[0].guia_docs, rows[1].guia_docs) == ((), ())


async def test_guia_alone_needs_human_no_invoice() -> None:
    """R-9.16: a guía alone in a mail is needs-human, guia: no invoice."""
    reader = _Reader({"guia.pdf": FileText(_guia_text())})

    rows = await _classify([_pdf("guia.pdf")], reader=reader)

    assert len(rows) == 1
    assert (rows[0].status, rows[0].reason) == ("needs-human", "guia: no invoice")
    assert (rows[0].attachment_kind, rows[0].proposed_name) == ("guia", "att-0.pdf")
    assert (rows[0].file_position, rows[0].guia) == (0, "EG01-5")


async def test_second_guia_with_same_number_in_one_mail_is_duplicate() -> None:
    """R-9.16: a second guía with the same number in one mail is a duplicate, reason same mail."""
    reader = _Reader(
        {
            "factura.pdf": FileText(_pdf_text()),
            "guia.pdf": FileText(_guia_text()),
            "guia2.pdf": FileText(_guia_text()),
        }
    )

    rows = await _classify([_pdf("factura.pdf"), _pdf("guia.pdf"), _pdf("guia2.pdf")], reader=reader)

    assert [(row.status, row.reason) for row in rows[1:]] == [
        ("ok", "guia of invoice"),
        ("duplicate", "same mail"),
    ]
    assert rows[0].guia_docs == ("EG01-5",)


async def test_guia_with_two_copies_of_one_invoice_is_ok() -> None:
    """R-9.16: a second copy of one invoice is not a second invoice; guia_docs stays on the ok row."""
    text = FileText(_pdf_text())
    reader = _Reader({"uno.pdf": text, "dos.pdf": text, "guia.pdf": FileText(_guia_text())})

    rows = await _classify([_pdf("uno.pdf"), _pdf("dos.pdf"), _pdf("guia.pdf")], reader=reader)

    assert [(row.status, row.reason) for row in rows] == [
        ("ok", "read from pdf"),
        ("duplicate", "same mail"),
        ("ok", "guia of invoice"),
    ]
    assert (rows[0].guia_docs, rows[1].guia_docs) == (("EG01-5",), ())
    assert rows[2].proposed_name == "Guia_F001-123_EG01-5.pdf"


async def test_guia_with_invoice_already_filed_needs_human() -> None:
    """R-9.16: a guía whose invoice is an inventory duplicate is needs-human, guia: invoice already filed."""
    reader = _Reader({"factura.pdf": FileText(_pdf_text()), "guia.pdf": FileText(_guia_text())})
    inventory = [InventoryEntry(_ISSUER, "F001-123", "otro.pdf", 1)]

    rows = await _classify([_pdf("factura.pdf"), _pdf("guia.pdf")], inventory, reader=reader)

    assert (rows[1].status, rows[1].reason) == ("needs-human", "guia: invoice already filed")
    assert rows[0].guia_docs == ()
    assert rows[1].proposed_name == "att-1.pdf"


async def test_two_suppliers_guia_with_same_number_get_different_names() -> None:
    """R-9.16: two suppliers' guías with the same number name the invoice doc, so they do not collide."""
    first = _Reader(
        {
            "factura.pdf": FileText(_pdf_text()),
            "guia.pdf": FileText(_guia_text("EG01-0000005")),
        }
    )
    second = _Reader(
        {
            "factura.pdf": FileText(_pdf_text(issuer=_OTHER_BUYER, doc="FACTURA F001-124")),
            "guia.pdf": FileText(_guia_text("EG01-0000005")),
        }
    )

    one = await _classify([_pdf("factura.pdf"), _pdf("guia.pdf")], reader=first)
    two = await _classify([_pdf("factura.pdf"), _pdf("guia.pdf")], reader=second)

    assert one[1].proposed_name == "Guia_F001-123_EG01-5.pdf"
    assert two[1].proposed_name == "Guia_F001-124_EG01-5.pdf"


async def test_repeated_guia_after_no_invoice_keeps_its_reason() -> None:
    """R-9.16: a repeated guía number that is needs-human keeps guia: no invoice, not duplicate."""
    reader = _Reader({"guia.pdf": FileText(_guia_text()), "guia2.pdf": FileText(_guia_text())})

    rows = await _classify([_pdf("guia.pdf"), _pdf("guia2.pdf")], reader=reader)

    assert [(row.status, row.reason) for row in rows] == [
        ("needs-human", "guia: no invoice"),
        ("needs-human", "guia: no invoice"),
    ]


async def test_xml_without_pdf_needs_human_not_ok() -> None:
    """R-9.16: an invoice XML with no PDF beside it needs a human, reason no pdf, with an anonymous name."""
    rows = await _classify([_xml()])

    assert len(rows) == 1
    assert (rows[0].status, rows[0].reason) == ("needs-human", "no pdf")
    assert (rows[0].attachment_kind, rows[0].proposed_folder) == ("invoice", None)
    assert rows[0].proposed_name == "att-0.xml"


async def test_boleta_xml_proposes_boleta_name() -> None:
    """R-9.16: a boleta XML gives a Boleta_ invoice file name."""
    reader = _Reader({"boleta.xml": FileText("", doc="F001-123", issuer=_RUC, kind="boleta", buyer=_RUC)})

    rows = await _classify([_pdf(), _xml("boleta.xml")], reader=reader)

    assert rows[0].proposed_name == "Boleta_F001-123.pdf"


async def test_invoice_xml_without_kind_falls_back_to_factura_name() -> None:
    """R-9.16: an invoice XML whose FileText has no kind proposes the Factura name."""
    reader = _Reader({"factura.xml": FileText("", doc="F001-123", issuer=_RUC, kind=None, buyer=_RUC)})

    rows = await _classify([_pdf(), _xml()], reader=reader)

    assert rows[0].proposed_name == "Factura_F001-123.pdf"


async def test_unreadable_xml_needs_human() -> None:
    """R-9.16: an XML with no doc needs a human, reason xml unreadable, with an anonymous name."""
    broken = MediaFile(data=b"<roto", mime="application/xml", name="roto.xml")

    rows = await _classify([_pdf(), broken], reader=_Reader({"roto.xml": FileText("")}))

    assert len(rows) == 1
    assert (rows[0].status, rows[0].reason) == ("needs-human", "xml unreadable")
    assert rows[0].proposed_name == "att-1.xml"


@pytest.mark.parametrize(
    ("doc", "issuer"),
    [
        ("F001-123\n", _RUC),
        ("F001/123", _RUC),
        ("F001-123", "200000000012"),
        ("F001-123456789", _RUC),
    ],
    ids=["newline", "slash", "twelve-digit-issuer", "over-long-number"],
)
async def test_invalid_doc_or_issuer_needs_human_not_a_file_name(doc: str, issuer: str) -> None:
    """R-9.16: a malformed document number or issuer needs a human, reason xml unreadable, anonymous name."""
    invalid = MediaFile(data=b"<xml/>", mime="application/xml", name="factura.xml")
    reader = _Reader({"factura.xml": FileText("", doc=doc, issuer=issuer, kind="factura", buyer=_RUC)})

    rows = await _classify([_pdf(), invalid], reader=reader)

    assert len(rows) == 1
    assert (rows[0].status, rows[0].reason) == ("needs-human", "xml unreadable")
    assert rows[0].proposed_name == "att-1.xml"


async def test_credit_note_xml_needs_human() -> None:
    """R-9.16: a credit note XML needs a human, reason credit note, with an anonymous name."""
    reader = _Reader({"nota.xml": FileText("", kind="nota_credito")})

    rows = await _classify([_pdf(), _xml("nota.xml")], reader=reader)

    assert len(rows) == 1
    assert (rows[0].status, rows[0].reason) == ("needs-human", "credit note")
    assert rows[0].proposed_name == "att-1.xml"


async def test_second_xml_with_same_number_in_one_mail_is_duplicate() -> None:
    """R-9.16: the second XML with the same number in one mail is a duplicate, reason same mail."""
    rows = await _classify([_pdf(), _xml("uno.xml"), _pdf("dos.pdf"), _xml("dos.xml")])

    assert len(rows) == 2
    assert (rows[0].status, rows[0].reason) == ("ok", "")
    assert (rows[1].status, rows[1].reason) == ("duplicate", "same mail")


async def test_xml_pairs_pdf_by_stem_before_position() -> None:
    """R-9.16: an XML pairs with the PDF of the same stem, not the PDF listed first."""
    first = _pdf("otro.pdf", extra=1)
    second = _pdf("factura.pdf", extra=6)
    inventory = [InventoryEntry(None, None, "Factura_F001-123.pdf", len(second.data))]

    rows = await _classify([first, _xml("factura.xml"), second], inventory)

    assert (rows[0].status, rows[0].reason) == ("duplicate", "inventory")


async def test_xml_without_matching_stem_pairs_next_pdf_by_position() -> None:
    """R-9.16: an XML with no PDF of the same stem pairs the next unpaired PDF."""
    rows = await _classify([_pdf("escaneo.pdf"), _xml("factura.xml")])

    assert [(row.status, row.reason) for row in rows] == [("ok", "")]


async def test_statement_of_known_account_is_proposed_under_eecc() -> None:
    """R-9.16: a statement PDF of a known account is proposed under EECC with its statement name."""
    rows = await _classify([_pdf(_STATEMENT_NAME)])

    assert len(rows) == 1
    assert rows[0].attachment_kind == "statement"
    assert rows[0].proposed_folder == "Empresa/EECC/2026"
    assert rows[0].proposed_name == _STATEMENT_NAME
    assert (rows[0].status, rows[0].reason) == ("ok", "")


async def test_statement_name_of_unknown_account_needs_human() -> None:
    """R-9.16: a statement name matching no account needs a human, reason unknown account."""
    rows = await _classify([_pdf("2026-01_BANCO-Z_SOL_9999.pdf")])

    assert len(rows) == 1
    assert rows[0].attachment_kind == "statement"
    assert rows[0].proposed_folder is None
    assert rows[0].proposed_name == "att-0.pdf"
    assert (rows[0].status, rows[0].reason) == ("needs-human", "unknown account")


async def test_statement_already_in_inventory_by_name_and_size_is_duplicate() -> None:
    """R-9.16: a statement already in the inventory by name and size is a duplicate."""
    pdf = _pdf(_STATEMENT_NAME)
    inventory = [InventoryEntry(None, None, _STATEMENT_NAME, len(pdf.data))]

    rows = await _classify([pdf], inventory)

    assert (rows[0].status, rows[0].reason) == ("duplicate", "inventory")


async def test_file_of_another_type_has_no_row() -> None:
    """R-9.16: an image or a zip is not reported."""
    image = MediaFile(data=b"\xff\xd8\xff\xe0foto", mime="image/jpeg", name="foto.jpg")
    archive = MediaFile(data=b"PK\x03\x04zip", mime="application/zip", name="copia.zip")

    assert await _classify([image, archive]) == []


async def test_file_over_the_cap_needs_human() -> None:
    """R-9.16: a file over MAX_BYTES needs a human, reason too big, with an anonymous name."""
    big = MediaFile(data=b"%PDF-1.4" + b"x" * MAX_BYTES, mime="application/pdf", name="enorme.pdf")

    rows = await _classify([big])

    assert len(rows) == 1
    assert (rows[0].status, rows[0].reason) == ("needs-human", "too big")
    assert (rows[0].attachment_kind, rows[0].proposed_folder, rows[0].proposed_name) == (
        None,
        None,
        "att-0.pdf",
    )


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("enorme.PDF", "att-0.pdf"),
        ("sin_extension", "att-0"),
        ("raro.p$df", "att-0"),
        ("largo.abcdef", "att-0"),
        ("foto.JPEG", "att-0.jpeg"),
    ],
)
async def test_anonymous_name_keeps_only_a_safe_lower_case_extension(name: str, expected: str) -> None:
    """R-9.16: an anonymous name keeps only a lower-case extension of 1 to 5 alphanumerics."""
    big = MediaFile(data=b"%PDF-1.4" + b"x" * MAX_BYTES, mime="application/pdf", name=name)

    rows = await _classify([big])

    assert rows[0].proposed_name == expected


async def test_anonymous_name_uses_the_attachment_position_in_the_mail() -> None:
    """R-9.16: an anonymous name carries the 0-based attachment position in the mail."""
    files = [MailAttachment(5, _pdf("enorme.pdf"))]

    rows = await classify(
        Mail("m-1", _RECEIVED, _SENDER), files, MailCheck(_Reader(), _rule, [], _RUC), _TODAY
    )

    assert rows[0].proposed_name == "att-5.pdf"


async def test_sender_domain_is_the_domain_of_the_from_address() -> None:
    """R-9.16: sender_domain is the domain of the From address."""
    rows = await _classify([_pdf()])

    assert rows[0].sender_domain == "proveedor.example"


@pytest.mark.parametrize(
    "sender",
    [
        "",
        "Proveedor Uno",
        '"facturas@proveedor.example"',
        "facturas@pr\u043eveedor.example",
        "<a@uno.example> <b@dos.example>",
    ],
    ids=["empty", "name-only", "quoted-only", "lookalike", "two-addresses"],
)
async def test_sender_domain_is_empty_without_a_plain_address(sender: str) -> None:
    """R-9.16: a From header with no plain address gives an empty sender_domain."""
    rows = await _classify([_pdf()], sender=sender)

    assert rows[0].sender_domain == ""


def test_bank_statement_rule_returns_year_and_proposed_name_for_known_account() -> None:
    """R-9.16: the bank rule gives a known account's statement its year and proposed name, else None."""
    account = BankAccount(
        code="BANCO-A",
        name="Banco Uno",
        currency="PEN",
        last4="1234",
        bank_folder="Banco A",
        currency_folder="Soles",
        first_month="2026-01",
        sheet_code="banco a",
    )
    rule = statement_rule([account])

    assert rule("2026-01_banco-a_sol_1234.pdf") == (2026, "2026-01_BANCO-A_SOL_1234.pdf")
    assert rule("2026-01_OTRO_SOL_9999.pdf") is None


def _csv_lines(data: bytes) -> list[list[str]]:
    return list(csv.reader(io.StringIO(data.decode("utf-8-sig"))))


@pytest.mark.parametrize(
    ("count", "oldest", "expected"),
    [
        (SEARCH_TOP, date(2025, 12, 1), True),
        (SEARCH_TOP, date(2025, 12, 2), True),
        (SEARCH_TOP, date(2025, 11, 30), False),
        (SEARCH_TOP - 1, date(2025, 12, 2), False),
        (0, None, False),
        (SEARCH_TOP, None, False),
    ],
    ids=["oldest-on-since", "oldest-after-since", "oldest-before-since", "below-top", "empty", "no-date"],
)
def test_is_capped_only_when_search_top_and_oldest_is_on_or_after_since(
    count: int, oldest: date | None, expected: bool
) -> None:
    """R-9.16: capped only when SEARCH_TOP came back and the oldest is on or after since."""
    assert _is_capped(count, oldest, date(2025, 12, 1)) is expected


def test_csv_bytes_writes_the_header_row() -> None:
    """R-9.16: the dry-run CSV starts with the report columns."""
    assert _csv_lines(csv_bytes([], escape_formula)) == [list(CSV_COLUMNS)]


def test_csv_bytes_escapes_a_formula_cell() -> None:
    """R-9.16: a cell starting with "=" goes through the injected escape."""
    row = Row(
        message_id="m-1",
        received=_RECEIVED,
        sender_domain="proveedor.example",
        attachment_kind="invoice",
        proposed_folder="Empresa/Facturas/2025",
        proposed_name='=HYPERLINK("http://x")',
        status="ok",
        reason="",
    )

    lines = _csv_lines(csv_bytes([row], escape_formula))

    assert lines[1][5] == '\'=HYPERLINK("http://x")'


def test_csv_bytes_escapes_every_cell_through_the_injected_escape() -> None:
    """R-9.16: every cell of a row goes through the injected escape."""
    row = Row(
        message_id="m-1",
        received=_RECEIVED,
        sender_domain="proveedor.example",
        attachment_kind="invoice",
        proposed_folder="Empresa/Facturas/2025",
        proposed_name="Factura_F001-123.pdf",
        status="ok",
        reason="",
    )

    lines = _csv_lines(csv_bytes([row], lambda value: "x" + value))

    assert lines[1] == [
        "xm-1",
        "x2025-12-30",
        "xproveedor.example",
        "xinvoice",
        "xEmpresa/Facturas/2025",
        "xFactura_F001-123.pdf",
        "xok",
        "x",
        "x",
        "x",
        "x",
        "x",
    ]


def test_csv_header_lists_issuer_doc_total_and_currency_after_reason() -> None:
    """R-9.16: the dry-run CSV header has issuer, doc, total and currency after reason."""
    header = _csv_lines(csv_bytes([], escape_formula))[0]

    assert header[-4:] == ["issuer", "doc", "total", "currency"]


async def test_csv_ok_row_shows_issuer_doc_total_and_currency() -> None:
    """R-9.16: an ok row's CSV line shows its issuer, doc, total and currency."""
    read = FileText(
        "",
        doc="F001-123",
        issuer=_RUC,
        kind="factura",
        total=Decimal("118.00"),
        currency="PEN",
        buyer=_RUC,
    )
    rows = await _classify([_pdf(), _xml()], reader=_Reader({"factura.xml": read}))

    line = _csv_lines(csv_bytes(rows, escape_formula))[1]

    assert line[-4:] == [_RUC, "F001-123", "118.00", "PEN"]


async def test_csv_needs_human_row_has_empty_issuer_doc_total_and_currency() -> None:
    """R-9.16: a needs-human row's CSV line has issuer, doc, total and currency empty."""
    rows = await _classify([_pdf()])

    line = _csv_lines(csv_bytes(rows, escape_formula))[1]

    assert line[-4:] == ["", "", "", ""]


async def test_xml_with_another_buyer_is_buyer_mismatch_and_files_no_pdf() -> None:
    """R-9.16: an XML whose buyer is not buyer_ruc needs a human, reason buyer mismatch, no PDF filed."""
    read = FileText("", doc="F001-123", issuer=_RUC, kind="factura", buyer="20000000002")
    rows = await _classify([_pdf(), _xml()], reader=_Reader({"factura.xml": read}))

    assert len(rows) == 1
    assert (rows[0].status, rows[0].reason) == ("needs-human", "buyer mismatch")
    assert (rows[0].proposed_folder, rows[0].file_position) == (None, None)


async def test_xml_without_a_buyer_is_buyer_mismatch() -> None:
    """R-9.16: an XML with no buyer needs a human, reason buyer mismatch."""
    read = FileText("", doc="F001-123", issuer=_RUC, kind="factura")
    rows = await _classify([_pdf(), _xml()], reader=_Reader({"factura.xml": read}))

    assert (rows[0].status, rows[0].reason) == ("needs-human", "buyer mismatch")


async def test_xml_with_matching_buyer_stays_ok() -> None:
    """R-9.16: an XML whose buyer is buyer_ruc stays ok."""
    read = FileText("", doc="F001-123", issuer=_RUC, kind="factura", buyer=_RUC)
    rows = await _classify([_pdf(), _xml()], reader=_Reader({"factura.xml": read}))

    assert (rows[0].status, rows[0].reason) == ("ok", "")
