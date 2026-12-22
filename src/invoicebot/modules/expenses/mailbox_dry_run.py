"""What filing would do with one mail's files, without filing anything (R-9.16)."""

from __future__ import annotations

import csv
import io
import re
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from decimal import Decimal
from pathlib import PurePath
from typing import Any, Literal, Protocol

from psycopg import AsyncConnection

from invoicebot.kernel.files import FileReader, MediaFile
from invoicebot.modules.expenses import drive, mail_filing, names, pdf_invoice

type Status = Literal["ok", "duplicate", "needs-human"]
type StatementRule = Callable[[str], tuple[int, str] | None]
type CellEscape = Callable[[str], str]

#: The newest messages asked from the mailbox; hitting it marks the report ``capped``.
SEARCH_TOP = 500
#: How many attachments of one message the scan downloads; the rest are one ``too many`` row.
MAX_ATTACHMENTS = 8
CSV_NAME = "mailbox_dry_run.csv"
CSV_MIME = "text/csv"
CSV_COLUMNS: tuple[str, ...] = (
    "message_id",
    "date",
    "sender_domain",
    "attachment_kind",
    "proposed_folder",
    "proposed_name",
    "status",
    "reason",
    "issuer",
    "doc",
    "total",
    "currency",
)
_OTHER_MIME = "application/octet-stream"
_MAIL_EXTENSIONS = frozenset({".pdf", ".xml"})
#: An extension kept in an anonymous name: lower-case letters and digits, at most five.
_SAFE_EXTENSION = re.compile(r"[a-z0-9]{1,5}")

_COMPANY = "Empresa"
_FACTURAS = "Facturas"
_EECC = "EECC"
_INVOICE = "invoice"
_GUIA = "guia"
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
#: A document number read from an invoice XML: up to four letters or digits, a dash, up to eight digits.
_DOC = re.compile(r"[A-Z0-9]{1,4}-[0-9]{1,8}")
#: An issuer RUC read from an invoice XML: exactly eleven digits.
_ISSUER = re.compile(r"[0-9]{11}")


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
    issuer: str | None = field(default=None, compare=False)
    file_position: int | None = field(default=None, compare=False)
    doc: str | None = field(default=None, compare=False)
    total: Decimal | None = field(default=None, compare=False)
    currency: str | None = field(default=None, compare=False)
    guia: str | None = field(default=None, compare=False)
    guia_docs: tuple[str, ...] = field(default=(), compare=False)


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
class MailAttachment:
    """One downloaded mail attachment and its 0-based position in the mail."""

    position: int
    file: MediaFile


@dataclass(frozen=True)
class _Mail:
    """The fields every row of one mail shares."""

    message_id: str
    received: date | None
    sender_domain: str


@dataclass(frozen=True)
class MailCheck:
    """How one mail is read and checked: its reader, statement rule, inventory and buyer RUC (R-9.16)."""

    reader: FileReader
    statement_rule: StatementRule
    inventory: Sequence[InventoryEntry]
    buyer_ruc: str


@dataclass(frozen=True)
class _Invoice:
    """An invoice's values as an XML or a PDF gave them, before the shared row rules (R-9.16)."""

    kind: str
    doc: str
    issuer: str | None
    total: Decimal | None
    currency: str | None


@dataclass(frozen=True)
class _Guia:
    """An unpaired PDF whose text carries a guía number, with its mail position (R-9.16)."""

    pdf: MailAttachment
    number: str


def _sender_domain(header: str) -> str:
    """Return the domain of the one plain From address, or nothing."""
    unquoted = _QUOTED.sub("", header[:_HEADER_MAX])
    angle = _ANGLE.search(unquoted)
    address = (angle[1] if angle else header).strip()
    found = _PLAIN_ADDRESS.fullmatch(address)
    if len(header) > _HEADER_MAX or unquoted.count("<") > 1 or found is None:
        return ""
    return found[1].lower()


def _anonymous_name(position: int, original: str) -> str:
    """Return ``att-<position><ext>`` for a row from a mail file name, never the name itself (R-9.16)."""
    suffix = PurePath(original).suffix.lower().lstrip(".")
    ext = f".{suffix}" if _SAFE_EXTENSION.fullmatch(suffix) else ""
    return f"att-{position}{ext}"


def _stem(file: MediaFile) -> str:
    return PurePath(file.name).stem.lower()


def _pair_by_stem(
    xmls: Sequence[MailAttachment], pdfs: Sequence[MailAttachment]
) -> tuple[list[MailAttachment | None], list[MailAttachment]]:
    """Pair each XML with an unpaired PDF: same stem first, else the first unpaired PDF by position.

    Both sequences are in mail order. A mail is assumed to carry few invoices, so the linear scan is fine.
    """
    unpaired = list(pdfs)
    partners: list[MailAttachment | None] = []
    for xml in xmls:
        stem = _stem(xml.file)
        match = next((pdf for pdf in unpaired if _stem(pdf.file) == stem), None)
        if match is None and unpaired:
            match = unpaired[0]
        if match is not None:
            unpaired.remove(match)
        partners.append(match)
    return partners, unpaired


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
    mail: _Mail,
    pdf: MailAttachment,
    statement_rule: StatementRule,
    inventory: Sequence[InventoryEntry],
) -> Row | None:
    found = statement_rule(pdf.file.name)
    if found is None:
        return None
    year, proposed_name = found
    status, reason = (
        (_DUPLICATE, "inventory")
        if _in_inventory_file(inventory, proposed_name, len(pdf.file.data))
        else (_OK, "")
    )
    return replace(
        _row(mail, _STATEMENT, f"{_COMPANY}/{_EECC}/{year}", proposed_name, status, reason),
        file_position=pdf.position,
    )


def _invoice_row(
    mail: _Mail,
    check: MailCheck,
    seen: set[tuple[str | None, str]],
    invoice: _Invoice,
    attachment: MailAttachment,
    ok_reason: str,
) -> Row:
    """Return an invoice row with the folder, name and duplicate rules shared by XML and PDF sources."""
    # shortcut: FileText has no XML issue date, so the folder takes the mail's year.
    year = mail.received.year if mail.received else None
    folder = None if year is None else f"{_COMPANY}/{_FACTURAS}/{year}"
    name = names.invoice_file_name(invoice.kind, invoice.doc)
    size = len(attachment.file.data)
    key = (invoice.issuer, invoice.doc.upper())
    if key in seen:
        status, reason = _DUPLICATE, "same mail"
    elif _in_inventory_document(check.inventory, invoice.issuer, invoice.doc, name, size):
        status, reason = _DUPLICATE, "inventory"
    else:
        status, reason = _OK, ok_reason
    seen.add(key)
    return replace(
        _row(mail, _INVOICE, folder, name, status, reason),
        issuer=invoice.issuer,
        file_position=attachment.position,
        doc=invoice.doc,
        total=invoice.total,
        currency=invoice.currency,
    )


def _pdf_unreadable_row(mail: _Mail, pdf: MailAttachment, missing: str) -> Row:
    return _row(
        mail,
        _INVOICE,
        None,
        _anonymous_name(pdf.position, pdf.file.name),
        _NEEDS_HUMAN,
        f"pdf unreadable: {missing}",
    )


async def _pdf_row(
    mail: _Mail,
    pdf: MailAttachment,
    check: MailCheck,
    seen: set[tuple[str | None, str]],
    today: date,
) -> Row | _Guia:
    """Return the row for an unpaired PDF, or its number when it is a guía PDF (R-9.16)."""
    text = await check.reader.read(pdf.file)
    if not text.text:
        return _pdf_unreadable_row(mail, pdf, "text")
    found = pdf_invoice.read_pdf(text.text, check.buyer_ruc, today)
    if isinstance(found, pdf_invoice.PdfGuia):
        return _Guia(pdf, found.number)
    if isinstance(found, pdf_invoice.PdfUnreadable):
        return _pdf_unreadable_row(mail, pdf, found.field)
    invoice = _Invoice(found.kind, found.doc, found.issuer, found.total, found.currency)
    return _invoice_row(mail, check, seen, invoice, pdf, "read from pdf")


def _invoice_key(row: Row) -> tuple[str | None, str] | None:
    """Return the distinct key of an invoice row that is ok or a duplicate, if it has one (R-9.16)."""
    if row.attachment_kind != _INVOICE or row.status not in (_OK, _DUPLICATE) or row.doc is None:
        return None
    return (row.issuer, row.doc.upper())


def _guia_target(rows: Sequence[Row]) -> tuple[int | None, str]:
    """Return the ok invoice row a guía belongs to and why it has none when it does not (R-9.16)."""
    keys: dict[tuple[str | None, str], list[int]] = {}
    for index, row in enumerate(rows):
        key = _invoice_key(row)
        if key is not None:
            keys.setdefault(key, []).append(index)
    if len(keys) != 1:
        return None, "guia: several invoices" if keys else "guia: no invoice"
    indexes = next(iter(keys.values()))
    ok_index = next((index for index in indexes if rows[index].status == _OK), None)
    if ok_index is None:
        return None, "guia: invoice already filed"
    return ok_index, ""


def _guia_row(mail: _Mail, guia: _Guia, invoice_index: int | None, rows: Sequence[Row], reason: str) -> Row:
    """Return the guía row: named after its invoice's doc and folder when it has one (R-9.16)."""
    if invoice_index is None:
        row = _row(
            mail,
            _GUIA,
            None,
            _anonymous_name(guia.pdf.position, guia.pdf.file.name),
            _NEEDS_HUMAN,
            reason,
        )
    else:
        invoice = rows[invoice_index]
        row = _row(
            mail,
            _GUIA,
            invoice.proposed_folder,
            f"Guia_{invoice.doc}_{guia.number}.pdf",
            _OK,
            "guia of invoice",
        )
    return replace(row, file_position=guia.pdf.position, guia=guia.number)


def _add_guia_rows(mail: _Mail, rows: list[Row], guias: Sequence[_Guia]) -> list[Row]:
    """Return the rows plus one row per guía PDF, naming its number on the invoice row (R-9.16)."""
    result = list(rows)
    seen: set[str] = set()
    docs: dict[int, list[str]] = {}
    for guia in guias:
        invoice_index, reason = _guia_target(rows)
        guia_row = _guia_row(mail, guia, invoice_index, rows, reason)
        if invoice_index is None:
            result.append(guia_row)
            continue
        if guia.number in seen:
            result.append(replace(guia_row, status=_DUPLICATE, reason="same mail"))
            continue
        seen.add(guia.number)
        result.append(guia_row)
        numbers = docs.setdefault(invoice_index, [])
        if guia.number not in numbers:
            numbers.append(guia.number)
    for index, numbers in docs.items():
        result[index] = replace(result[index], guia_docs=tuple(numbers))
    return result


async def _invoice_rows(
    mail: _Mail,
    xmls: Sequence[MailAttachment],
    pdfs: Sequence[MailAttachment],
    check: MailCheck,
    today: date,
) -> list[Row]:
    partners, unpaired = _pair_by_stem(xmls, pdfs)
    rows: list[Row] = []
    seen: set[tuple[str | None, str]] = set()
    for xml, partner in zip(xmls, partners, strict=True):
        text = await check.reader.read(xml.file)
        if text.kind == _CREDIT_NOTE:
            rows.append(
                _row(
                    mail,
                    _INVOICE,
                    None,
                    _anonymous_name(xml.position, xml.file.name),
                    _NEEDS_HUMAN,
                    "credit note",
                )
            )
            continue
        doc, ruc = text.doc, text.issuer
        if doc is None or ruc is None or _DOC.fullmatch(doc) is None or _ISSUER.fullmatch(ruc) is None:
            rows.append(
                _row(
                    mail,
                    _INVOICE,
                    None,
                    _anonymous_name(xml.position, xml.file.name),
                    _NEEDS_HUMAN,
                    "xml unreadable",
                )
            )
            continue
        if text.buyer != check.buyer_ruc:
            rows.append(
                _row(
                    mail,
                    _INVOICE,
                    None,
                    _anonymous_name(xml.position, xml.file.name),
                    _NEEDS_HUMAN,
                    "buyer mismatch",
                )
            )
            continue
        if partner is None:
            rows.append(
                _row(
                    mail, _INVOICE, None, _anonymous_name(xml.position, xml.file.name), _NEEDS_HUMAN, "no pdf"
                )
            )
            continue
        kind = text.kind.capitalize() if text.kind else "Factura"
        invoice = _Invoice(kind, doc, ruc, text.total, text.currency)
        rows.append(_invoice_row(mail, check, seen, invoice, partner, ""))
    guias: list[_Guia] = []
    for pdf in unpaired:
        found = await _pdf_row(mail, pdf, check, seen, today)
        if isinstance(found, _Guia):
            guias.append(found)
        else:
            rows.append(found)
    return _add_guia_rows(mail, rows, guias)


async def classify(
    mail_in: Mail,
    files: Sequence[MailAttachment],
    check: MailCheck,
    today: date,
) -> list[Row]:
    """Return the dry-run rows for one mail: what filing each attachment would propose (R-9.16).

    XMLs pair with PDFs by stem first, then by position among the unpaired; a mail carries few invoices.
    An invoice XML whose buyer is not ``check.buyer_ruc`` (the company RUC) is ``needs-human``,
    "buyer mismatch". An unpaired PDF is read from its text; a guía PDF becomes its own row when the
    mail has exactly one invoice.
    """
    mail = _Mail(mail_in.message_id, mail_in.received, _sender_domain(mail_in.sender))
    taken: list[MailAttachment] = []
    for item in files:
        kept, _ = mail_filing.accepted([item.file])
        if kept:
            taken.append(MailAttachment(item.position, kept[0]))
    rows = [
        _row(mail, None, None, _anonymous_name(item.position, item.file.name), _NEEDS_HUMAN, "too big")
        for item in files
        if len(item.file.data) > mail_filing.MAX_BYTES
    ]
    pdfs = [item for item in taken if item.file.mime == _PDF_MIME]
    xmls = [item for item in taken if item.file.mime == _XML_MIME]
    invoice_pdfs: list[MailAttachment] = []
    for pdf in pdfs:
        statement = _statement_row(mail, pdf, check.statement_rule, check.inventory)
        if statement is not None:
            rows.append(statement)
        elif _STATEMENT_NAME.fullmatch(pdf.file.name):
            rows.append(
                _row(
                    mail,
                    _STATEMENT,
                    None,
                    _anonymous_name(pdf.position, pdf.file.name),
                    _NEEDS_HUMAN,
                    "unknown account",
                )
            )
        else:
            invoice_pdfs.append(pdf)
    rows.extend(await _invoice_rows(mail, xmls, invoice_pdfs, check, today))
    return rows


class MailboxHead(Protocol):
    """A message returned by the mailbox search: its identity, arrival time and raw From header."""

    @property
    def id(self) -> str:
        """Return the mailbox's message id."""
        ...

    @property
    def received_at(self) -> datetime:
        """Return when the message arrived."""
        ...

    @property
    def sender(self) -> str:
        """Return the From header as the sender wrote it."""
        ...


class AttachmentHead(Protocol):
    """A file listed on a message: its identity, listed name and size in bytes."""

    @property
    def id(self) -> str:
        """Return the mailbox's attachment id."""
        ...

    @property
    def name(self) -> str:
        """Return the attachment's name as the mailbox lists it."""
        ...

    @property
    def size(self) -> int:
        """Return the attachment's size in bytes."""
        ...


class MessageUnreadable(Exception):
    """One message cannot be read (for example it is too big); the scan reports it and goes on."""


class DryRunMailbox(Protocol):
    """The read-only mailbox operations the scan uses: search, list attachments and download."""

    async def search(self, term: str, top: int) -> Sequence[MailboxHead]:
        """Return up to ``top`` recent messages matching ``term``, newest first."""
        ...

    async def attachments(self, message_id: str) -> Sequence[AttachmentHead]:
        """Return the attachments of ``message_id``; raise ``MessageUnreadable`` when it cannot be read."""
        ...

    async def download(self, message_id: str, attachment_id: str, max_bytes: int) -> bytes:
        """Return one attachment's bytes; raise ``ValueError`` when it is larger than ``max_bytes``."""
        ...


class ReportSink(Protocol):
    """Where the dry-run CSV goes: one file into the caller's private folder."""

    async def put_file(self, folder_id: str, name: str, data: bytes, mime: str) -> str:
        """Create the file ``name`` in ``folder_id`` and return its id."""
        ...


@dataclass(frozen=True)
class Run:
    """One dry run: the first day read, the buyer to check, the id its rows are stored under and today."""

    since: date
    run_id: uuid.UUID
    buyer_ruc: str
    today: date


@dataclass(frozen=True)
class ReportTarget:
    """Where the dry-run CSV goes and how its cells are escaped."""

    sink: ReportSink
    csv_folder: str
    escape: CellEscape


async def load_inventory(conn: AsyncConnection[Any]) -> list[InventoryEntry]:
    """Return the files of the old Drive tree recorded by ``reconcile_inventory`` (R-9.16)."""
    cur = await conn.execute("SELECT supplier_ruc, serie_numero, name, size_bytes FROM reconcile_inventory")
    return [InventoryEntry(*row) for row in await cur.fetchall()]


def _csv_cells(row: Row) -> tuple[str, ...]:
    return (
        row.message_id,
        "" if row.received is None else row.received.isoformat(),
        row.sender_domain,
        row.attachment_kind or "",
        row.proposed_folder or "",
        row.proposed_name,
        row.status,
        row.reason,
        row.issuer or "",
        row.doc or "",
        "" if row.total is None else format(row.total, "f"),
        row.currency or "",
    )


def csv_bytes(rows: Sequence[Row], escape: CellEscape) -> bytes:
    """Return the dry-run report CSV, with a header and every cell through ``escape`` (R-9.16)."""
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer)
    writer.writerow(CSV_COLUMNS)
    for row in rows:
        writer.writerow([escape(cell) for cell in _csv_cells(row)])
    return buffer.getvalue().encode("utf-8-sig")


async def _attachment_file(
    mailbox: DryRunMailbox, message_id: str, attachment: AttachmentHead
) -> MediaFile | None:
    """Download one attachment when its listed size fits; None means it is too big (R-9.16)."""
    if attachment.size > mail_filing.MAX_BYTES:
        return None
    try:
        data = await mailbox.download(message_id, attachment.id, mail_filing.MAX_BYTES)
    except ValueError:
        return None
    ext = PurePath(attachment.name).suffix.lower().lstrip(".")
    return MediaFile(data, drive.EXTENSIONS.get(ext, _OTHER_MIME), attachment.name)


@dataclass(frozen=True)
class MailRead:
    """One message's dry-run rows and the downloaded attachments that went into ``classify``."""

    rows: list[Row]
    files: list[MailAttachment]


async def read_mail(
    mailbox: DryRunMailbox,
    message: MailboxHead,
    check: MailCheck,
    today: date,
) -> MailRead:
    """Return one message's rows and downloaded files, reporting over-cap or extra files.

    ``rows`` skips non-PDF/XML files; ``files`` holds the downloaded attachments that went into ``classify``,
    which checks every invoice's buyer against ``check.buyer_ruc``.
    """
    received = message.received_at.date()
    mail = _Mail(message.id, received, _sender_domain(message.sender))
    attachments = await mailbox.attachments(message.id)
    eligible = [
        (position, attachment)
        for position, attachment in enumerate(attachments)
        if PurePath(attachment.name).suffix.lower() in _MAIL_EXTENSIONS
    ]
    kept, extra = eligible[:MAX_ATTACHMENTS], eligible[MAX_ATTACHMENTS:]
    files: list[MailAttachment] = []
    too_big: list[Row] = []
    for position, attachment in kept:
        file = await _attachment_file(mailbox, message.id, attachment)
        if file is None:
            too_big.append(
                _row(mail, None, None, _anonymous_name(position, attachment.name), _NEEDS_HUMAN, "too big")
            )
        else:
            files.append(MailAttachment(position, file))
    rows = [
        *await classify(Mail(message.id, received, message.sender), files, check, today),
        *too_big,
    ]
    if extra:
        position, attachment = extra[0]
        rows.append(
            _row(mail, None, None, _anonymous_name(position, attachment.name), _NEEDS_HUMAN, "too many")
        )
    return MailRead(rows, files)


def _is_capped(count: int, oldest: date | None, since: date) -> bool:
    """Say whether SEARCH_TOP came back inside the window: oldest is on or after since."""
    return count == SEARCH_TOP and oldest is not None and oldest >= since


_INSERT_ROW = """
INSERT INTO mailbox_dry_run
    (run_id, row_no, message_id, received, sender_domain, attachment_kind,
     proposed_folder, proposed_name, status, reason)
VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
"""


async def scan(
    mailbox: DryRunMailbox,
    reader: FileReader,
    conn: AsyncConnection[Any],
    target: ReportTarget,
    *,
    run: Run,
    statement_rule: StatementRule,
) -> list[Row]:
    """Report what filing would do with the mailbox since ``since``, writing the table and one CSV (R-9.16).

    Only ``search``, ``attachments``, ``download`` and one ``put_file`` are called. The rows are
    inserted on the caller's connection without committing.
    """
    inventory = await load_inventory(conn)
    check = MailCheck(reader, statement_rule, inventory, run.buyer_ruc)
    messages = await mailbox.search("", SEARCH_TOP)
    rows: list[Row] = []
    for message in messages:
        received = message.received_at.date()
        if received < run.since:
            break
        try:
            rows.extend((await read_mail(mailbox, message, check, run.today)).rows)
        except MessageUnreadable:
            mail = _Mail(message.id, received, _sender_domain(message.sender))
            rows.append(_row(mail, None, None, "", _NEEDS_HUMAN, "unreadable"))
    oldest = messages[-1].received_at.date() if messages else None
    if _is_capped(len(messages), oldest, run.since):
        rows.append(
            Row(
                message_id="",
                received=None,
                sender_domain="",
                attachment_kind=None,
                proposed_folder=None,
                proposed_name="",
                status=_NEEDS_HUMAN,
                reason="capped",
            )
        )
    for row_no, row in enumerate(rows):
        await conn.execute(
            _INSERT_ROW,
            (
                run.run_id,
                row_no,
                row.message_id,
                row.received,
                row.sender_domain,
                row.attachment_kind,
                row.proposed_folder,
                row.proposed_name,
                row.status,
                row.reason,
            ),
        )
    await target.sink.put_file(target.csv_folder, CSV_NAME, csv_bytes(rows, target.escape), CSV_MIME)
    return rows
