"""Tests for the mailbox dry-run classifier and the bank statement rule (R-9.16)."""

from __future__ import annotations

import csv
import io
from datetime import date

import pytest

from invoicebot.kernel.files import FileReader, FileText, MediaFile
from invoicebot.modules.bank.api import statement_rule
from invoicebot.modules.bank.settings import BankAccount
from invoicebot.modules.expenses.mail_filing import MAX_BYTES
from invoicebot.modules.expenses.mailbox_dry_run import (
    CSV_COLUMNS,
    InventoryEntry,
    Mail,
    Row,
    StatementRule,
    classify,
    csv_bytes,
)
from invoicebot.text import escape_formula

_RUC = "20000000001"
_RECEIVED = date(2025, 12, 30)
_SENDER = '"Proveedor Uno" <facturas@proveedor.example>'
_STATEMENT_NAME = "2026-01_BANCO-A_SOL_1234.pdf"
_INVOICE_READ = FileText("", doc="F001-123", issuer=_RUC, kind="factura")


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


async def _classify(
    files: list[MediaFile],
    inventory: list[InventoryEntry] | None = None,
    sender: str = _SENDER,
    rule: StatementRule = _rule,
    reader: FileReader | None = None,
) -> list[Row]:
    return await classify(Mail("m-1", _RECEIVED, sender), files, reader or _Reader(), rule, inventory or [])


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
    """R-9.16: a PDF with no XML beside it needs a human, reason no xml."""
    rows = await _classify([_pdf()])

    assert len(rows) == 1
    assert (rows[0].status, rows[0].reason) == ("needs-human", "no xml")
    assert (rows[0].attachment_kind, rows[0].proposed_folder) == ("invoice", None)


async def test_unreadable_xml_needs_human() -> None:
    """R-9.16: an XML whose FileText has no doc needs a human, reason xml unreadable."""
    broken = MediaFile(data=b"<roto", mime="application/xml", name="roto.xml")

    rows = await _classify([_pdf(), broken], reader=_Reader({"roto.xml": FileText("")}))

    assert len(rows) == 1
    assert (rows[0].status, rows[0].reason) == ("needs-human", "xml unreadable")


async def test_credit_note_xml_needs_human() -> None:
    """R-9.16: a credit note XML is not an invoice and needs a human, reason credit note."""
    reader = _Reader({"nota.xml": FileText("", kind="nota_credito")})

    rows = await _classify([_pdf(), _xml("nota.xml")], reader=reader)

    assert len(rows) == 1
    assert (rows[0].status, rows[0].reason) == ("needs-human", "credit note")


async def test_second_xml_with_same_number_in_one_mail_is_duplicate() -> None:
    """R-9.16: the second XML with the same number in one mail is a duplicate, reason same mail."""
    rows = await _classify([_pdf(), _xml("uno.xml"), _xml("dos.xml")])

    assert len(rows) == 2
    assert (rows[0].status, rows[0].reason) == ("ok", "")
    assert (rows[1].status, rows[1].reason) == ("duplicate", "same mail")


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
    """R-9.16: a file over MAX_BYTES needs a human, reason too big."""
    big = MediaFile(data=b"%PDF-1.4" + b"x" * MAX_BYTES, mime="application/pdf", name="enorme.pdf")

    rows = await _classify([big])

    assert len(rows) == 1
    assert (rows[0].status, rows[0].reason) == ("needs-human", "too big")
    assert (rows[0].attachment_kind, rows[0].proposed_folder, rows[0].proposed_name) == (
        None,
        None,
        "enorme.pdf",
    )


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
    ]
