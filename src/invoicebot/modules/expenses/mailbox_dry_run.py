"""What filing would do with one mail's files, without filing anything (R-9.16)."""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Literal

from invoicebot.kernel.files import FileReader, MediaFile
from invoicebot.modules.expenses import drive, mail_filing, names

type Status = Literal["ok", "duplicate", "needs-human"]
type StatementRule = Callable[[str], tuple[int, str] | None]

_COMPANY = "Empresa"
_FACTURAS = "Facturas"
_EECC = "EECC"
_INVOICE = "invoice"
_STATEMENT = "statement"
_CREDIT_NOTE = "nota_credito"
_OK: Status = "ok"
_DUPLICATE: Status = "duplicate"
_NEEDS_HUMAN: Status = "needs-human"
_PDF_MIME = drive.EXTENSIONS["pdf"]
_XML_MIME = drive.EXTENSIONS["xml"]
#: The default and standard bank statement names start with ``YYYY-MM_``.
_STATEMENT_NAME = re.compile(r"[0-9]{4}-[0-9]{2}_.*\.pdf", re.IGNORECASE)
#: A longer From header is not read.
_HEADER_MAX = 512
_PLAIN_ADDRESS = re.compile(r"[A-Za-z0-9._%+=-]+@([A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+)")
_QUOTED = re.compile(r'"(?:\\.|[^"\\])*"')
_ANGLE = re.compile(r"<([^<>]*)>\s*$")


@dataclass(frozen=True)
class Row:
    """One line of the dry-run report: what would happen to one attachment."""

    message_id: str
    received: date | None
    sender_domain: str
    attachment_kind: str | None
    proposed_folder: str | None
    proposed_name: str
    status: Status
    reason: str


@dataclass(frozen=True)
class InventoryEntry:
    """One file of the old Drive tree, as ``reconcile_inventory`` stores it."""

    supplier_ruc: str | None
    serie_numero: str | None
    name: str
    size_bytes: int | None


@dataclass(frozen=True)
class Mail:
    """A mail's identity and raw From header."""

    message_id: str
    received: date | None
    sender: str


@dataclass(frozen=True)
class _Mail:
    """The fields every row of one mail shares."""

    message_id: str
    received: date | None
    sender_domain: str


def _sender_domain(header: str) -> str:
    """Return the domain of the one plain From address, or nothing."""
    unquoted = _QUOTED.sub("", header[:_HEADER_MAX])
    angle = _ANGLE.search(unquoted)
    address = (angle[1] if angle else header).strip()
    found = _PLAIN_ADDRESS.fullmatch(address)
    if len(header) > _HEADER_MAX or unquoted.count("<") > 1 or found is None:
        return ""
    return found[1].lower()


def _row(
    mail: _Mail,
    attachment_kind: str | None,
    proposed_folder: str | None,
    proposed_name: str,
    status: Status,
    reason: str,
) -> Row:
    return Row(
        message_id=mail.message_id,
        received=mail.received,
        sender_domain=mail.sender_domain,
        attachment_kind=attachment_kind,
        proposed_folder=proposed_folder,
        proposed_name=proposed_name,
        status=status,
        reason=reason,
    )


def _in_inventory_file(inventory: Sequence[InventoryEntry], name: str, size: int) -> bool:
    return any(entry.name == name and entry.size_bytes == size for entry in inventory)


def _in_inventory_document(
    inventory: Sequence[InventoryEntry], ruc: str | None, doc: str, name: str, size: int | None
) -> bool:
    for entry in inventory:
        if (
            ruc is not None
            and entry.supplier_ruc == ruc
            and entry.serie_numero is not None
            and entry.serie_numero.upper() == doc.upper()
        ):
            return True
        if size is not None and entry.size_bytes == size and entry.name == name:
            return True
    return False


def _statement_row(
    mail: _Mail, pdf: MediaFile, statement_rule: StatementRule, inventory: Sequence[InventoryEntry]
) -> Row | None:
    found = statement_rule(pdf.name)
    if found is None:
        return None
    year, proposed_name = found
    status, reason = (
        (_DUPLICATE, "inventory")
        if _in_inventory_file(inventory, proposed_name, len(pdf.data))
        else (_OK, "")
    )
    return _row(mail, _STATEMENT, f"{_COMPANY}/{_EECC}/{year}", proposed_name, status, reason)


async def _invoice_rows(
    mail: _Mail,
    xmls: Sequence[MediaFile],
    pdfs: Sequence[MediaFile],
    reader: FileReader,
    inventory: Sequence[InventoryEntry],
) -> list[Row]:
    rows: list[Row] = []
    seen: set[tuple[str | None, str]] = set()
    for index, xml in enumerate(xmls):
        text = await reader.read(xml)
        if text.kind == _CREDIT_NOTE:
            rows.append(_row(mail, _INVOICE, None, xml.name, _NEEDS_HUMAN, "credit note"))
            continue
        doc, ruc = text.doc, text.issuer
        if doc is None:
            rows.append(_row(mail, _INVOICE, None, xml.name, _NEEDS_HUMAN, "xml unreadable"))
            continue
        # shortcut: FileText has no XML issue date, so the folder takes the mail's year.
        year = mail.received.year if mail.received else None
        folder = None if year is None else f"{_COMPANY}/{_FACTURAS}/{year}"
        name = names.invoice_file_name("Factura", doc)
        size = len(pdfs[index].data) if index < len(pdfs) else None
        key = (ruc, doc.upper())
        if key in seen:
            status, reason = _DUPLICATE, "same mail"
        elif _in_inventory_document(inventory, ruc, doc, name, size):
            status, reason = _DUPLICATE, "inventory"
        else:
            status, reason = _OK, ""
        seen.add(key)
        rows.append(_row(mail, _INVOICE, folder, name, status, reason))
    return rows


async def classify(
    mail_in: Mail,
    files: Sequence[MediaFile],
    reader: FileReader,
    statement_rule: StatementRule,
    inventory: Sequence[InventoryEntry],
) -> list[Row]:
    """Return the dry-run rows for one mail: what filing each attachment would propose (R-9.16)."""
    mail = _Mail(mail_in.message_id, mail_in.received, _sender_domain(mail_in.sender))
    taken, _ = mail_filing.accepted(files)
    rows = [
        _row(mail, None, None, file.name, _NEEDS_HUMAN, "too big")
        for file in files
        if len(file.data) > mail_filing.MAX_BYTES
    ]
    pdfs = [file for file in taken if file.mime == _PDF_MIME]
    xmls = [file for file in taken if file.mime == _XML_MIME]
    invoice_pdfs: list[MediaFile] = []
    for pdf in pdfs:
        statement = _statement_row(mail, pdf, statement_rule, inventory)
        if statement is not None:
            rows.append(statement)
        elif _STATEMENT_NAME.fullmatch(pdf.name):
            rows.append(_row(mail, _STATEMENT, None, pdf.name, _NEEDS_HUMAN, "unknown account"))
        else:
            invoice_pdfs.append(pdf)
    rows.extend(await _invoice_rows(mail, xmls, invoice_pdfs, reader, inventory))
    for pdf in invoice_pdfs[len(xmls) :]:
        rows.append(_row(mail, _INVOICE, None, pdf.name, _NEEDS_HUMAN, "no xml"))
    return rows
