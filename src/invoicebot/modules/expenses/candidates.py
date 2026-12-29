"""The invoices that may be the one an expense lacks, from capture and from the mailbox (R-G20).

Only a candidate with a total can be filed without a person: capture's, or a mailbox PDF paired with its XML
or, from a known vendor, read whole (D242).
"""

from __future__ import annotations

import asyncio
import re
import unicodedata
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path, PurePath
from zoneinfo import ZoneInfo

from invoicebot.kernel.capture_lookup import CapturedInvoice
from invoicebot.kernel.files import FileReader, FileText, MediaFile
from invoicebot.kernel.mail import MailMessage
from invoicebot.modules.expenses import pdf_invoice, reading

_CURRENCIES = frozenset({"PEN", "USD"})
#: Without an XML, only a number starting with these says what the document is.
_PDF_MAGIC = b"%PDF-"
_PDF_MIME = "application/pdf"
_KIND_BY_LETTER = {"F": "factura", "B": "boleta"}
#: A credit or debit note's own title line: it ends after the note's name, says "electrónica" (not as a
#: label before a colon), or goes on to the RUC.
_OWN_NOTE_TITLE = re.compile(
    r"^[ \t]*nota[ \t]+de[ \t]+(?:cr[eé]dito|d[eé]bito)"
    r"(?:[ \t]*\r?$|[ \t]+electr[oó]nica(?![ \t]*(?::|relacionad|asociad|aplicad|emitid))|[ \t]+r\.?u\.?c\b)",
    re.IGNORECASE | re.MULTILINE,
)
_RELATED_HEADING = re.compile(r"\bdocumentos?\s+relacionados?\b", re.IGNORECASE)
#: A note's number mention, never taken for the invoice's number.
_NOTE_NUMBER = re.compile(
    r"\bnota\s+de\s+(?:cr[eé]dito|d[eé]bito)"
    r"(?:\s+(?:electr[oó]nica|relacionada))*"
    r"[\s:]*(?:n(?:[°o]|ro)\.?\s*)?"
    r"(?:" + reading.DOC.pattern + r")",
    re.IGNORECASE,
)
#: An invoice's own title: its full name anywhere, any spacing, or a line that starts with the word.
_INVOICE_TITLE = re.compile(
    r"\bfactura\s+(?:de\s+venta\s+)?electr[oó]nica\b"
    r"|\bboleta\s+de\s+venta\b"
    r"|^[ \t]*(?:factura|boleta)\b",
    re.IGNORECASE | re.MULTILINE,
)


def _is_note(text: str) -> bool:
    """Whether ``text`` is a credit or debit note rather than an invoice that mentions one."""
    plain = unicodedata.normalize("NFKC", text)
    own = _OWN_NOTE_TITLE.search(plain)
    invoice = _INVOICE_TITLE.search(plain)
    # On an invoice (its title, then "documentos relacionados") a note on its own line is a table row.
    if own is not None and (
        invoice is None or _RELATED_HEADING.search(plain, invoice.end(), own.start()) is None
    ):
        return True
    note = _NOTE_NUMBER.search(plain)
    if note is None:
        return False
    return invoice is None or note.start() < invoice.start()


def _without_note_numbers(text: str) -> str:
    """Return ``text`` with every related note's number mention removed (R-G20)."""
    return _NOTE_NUMBER.sub(" ", unicodedata.normalize("NFKC", text))


@dataclass(frozen=True)
class Candidate:
    """One factura or boleta with its PDF; ``total`` and ``currency`` are both set or both None.

    ``mailed`` marks one that rests only on what a sender wrote, so a person must pick it (E-D093).
    """

    doc: str
    kind: str
    total: Decimal | None
    currency: str | None
    pdf: bytes | Path
    mailed: bool = False
    #: Of a mailed one: what the person is shown of the mail that brought this file (E-D191).
    sender: str = ""
    subject: str = ""
    #: Of a captured one: capture's invoice id. Filing it moves the Drive file the reader uploaded for it,
    #: in place of an upload (E-D882).
    capture_id: int | None = None


@dataclass(frozen=True)
class Company:
    """The buyer a PDF read without its XML must name, and the day its dates are judged by (D242)."""

    ruc: str
    today: date


def company_on(ruc: str, now: datetime, tz: ZoneInfo) -> Company | None:
    """Return the company as of ``now``'s day in ``tz``, or None when its RUC is not known."""
    return Company(ruc, now.astimezone(tz).date()) if ruc else None


@dataclass(frozen=True)
class Mailed:
    """A candidate found in the mailbox and the day its message arrived."""

    received: date
    candidate: Candidate


def _candidate(
    doc: str, kind: str, total: Decimal | None, currency: str | None, pdf: bytes | Path
) -> Candidate:
    if (total := reading.usable_total(total)) is None or currency not in _CURRENCIES:
        return Candidate(doc, kind, None, None, pdf)
    return Candidate(doc, kind, total, currency, pdf)


def _number(text: str | None) -> str | None:
    found = None if text is None else reading.doc_from_text(text)
    return None if found is None else found[1]


def captured(invoices: Iterable[CapturedInvoice]) -> list[Candidate]:
    """Return capture's invoices as candidates, their numbers written as the bot writes them."""
    return [
        replace(_candidate(number, i.kind, i.total, i.currency, i.pdf_path), capture_id=i.invoice_id)
        for i in invoices
        if (number := _number(i.doc)) is not None
    ]


async def mailed(
    messages: Sequence[MailMessage], reader: FileReader | None, ruc: str, company: Company | None = None
) -> list[Mailed]:
    """Return the candidates of the messages that belong to ``ruc``: an attachment's name or text holds it.

    With ``company``, a PDF with no XML gets its total from its own text when that names the company.
    """
    found: list[Mailed] = []
    for message in messages:
        found += [
            Mailed(message.received, replace(c, mailed=True, sender=message.sender, subject=message.subject))
            for c in await _of_message(message.files, reader, ruc, company)
        ]
    return found


async def _read(reader: FileReader | None, file: MediaFile) -> FileText:
    return FileText("") if reader is None else await reader.read(file)


def _is_pdf(file: MediaFile) -> bool:
    return file.mime == _PDF_MIME or PurePath(file.name).suffix.lower() == ".pdf"


async def _of_message(
    files: Sequence[MediaFile], reader: FileReader | None, ruc: str, company: Company | None = None
) -> list[Candidate]:
    # A mailed file is anyone's: only real PDF bytes are saved as an invoice.
    pdfs = [
        (file, await _read(reader, file))
        for file in files
        if _is_pdf(file) and file.data.startswith(_PDF_MAGIC)
    ]
    xmls = [await _read(reader, file) for file in files if not _is_pdf(file)]
    belongs = any(xml.issuer == ruc for xml in xmls) or any(
        ruc in file.name or ruc in read.text for file, read in pdfs
    )
    if not belongs:
        return []
    found = []
    for file, read in pdfs:
        is_note = _is_note(read.text)
        text = read.text if is_note else _without_note_numbers(read.text)
        own = reading.doc_from_name(file.name) or reading.doc_from_text(text)
        number = None if own is None else own[1]
        xml = _xml_of(number, xmls, only_pair=len(pdfs) == 1 and len(xmls) == 1)
        # A note keeps its own number and is no invoice: skip it, and the only PDF beside a credit note's XML.
        note_xml = len(pdfs) == 1 and any(x.kind == "nota_credito" for x in xmls)
        if xml is None and (note_xml or is_note):
            continue
        if xml is None:
            candidate = _from_text(file, read.text, company, ruc) or _from_pdf(file, number)
        else:
            candidate = _from_xml(file, xml, ruc)
        if candidate is not None:
            found.append(candidate)
    return found


async def first_pdf(
    files: Sequence[MediaFile], reader: FileReader | None, *, ruc: str | None, company: Company | None = None
) -> Candidate | None:
    """Return the first real PDF of ``files`` as an XML beside it or its own text describes it, or None.

    With ``ruc``, an XML or a PDF of another issuer is no description of it. A PDF with no XML counts
    only with ``company``, when its text gives number, total, currency and both parties (D242).
    """
    pdfs = [file for file in files if _is_pdf(file) and file.data.startswith(_PDF_MAGIC)]
    if not pdfs:
        return None
    xmls = [await _read(reader, file) for file in files if file.mime == "application/xml"]
    text = None
    named = reading.doc_from_name(pdfs[0].name)
    if named is None:
        text = (await _read(reader, pdfs[0])).text
        named = reading.doc_from_text(text)
    xml = _xml_of(None if named is None else named[1], xmls, only_pair=len(pdfs) == 1 and len(xmls) == 1)
    if xml is None:
        # An XML that disagrees, or no vendor RUC to compare, leaves the PDF to a person.
        if company is None or ruc is None or xmls:
            return None
        text = (await _read(reader, pdfs[0])).text if text is None else text
        # A crafted text can make the reading slow, so it runs off the event loop.
        return await asyncio.to_thread(_from_text, pdfs[0], text, company, ruc)
    issuer = ruc or xml.issuer
    return None if issuer is None else _from_xml(pdfs[0], xml, issuer)


async def pdf_currency(  # six arguments, the lint limit
    reader: FileReader | None, data: bytes, ruc: str, doc: str, total: Decimal, company: Company | None
) -> str | None:
    """Return the currency the PDF's own text gives receipt ``doc`` of issuer ``ruc``, or None (R-G58).

    Two readings of the text. The one that files a PDF (D242), when it reads the text whole for that
    issuer and the company, answers alone: its currency with that number and that total, else None,
    since a kept file of another receipt must not name this one's currency. When it finds no such
    invoice, as with a ticket, what the text itself states answers (``pdf_invoice.stated_currency``).
    """
    if company is None or not data.startswith(_PDF_MAGIC):
        return None
    file = MediaFile(data, _PDF_MIME, "factura.pdf")
    text = (await _read(reader, file)).text
    # A crafted text can make either reading slow, so both run off the event loop.
    return await asyncio.to_thread(_text_currency, file, text, company, ruc, doc, total)


def _text_currency(  # six arguments, the lint limit
    file: MediaFile, text: str, company: Company, ruc: str, doc: str, total: Decimal
) -> str | None:
    """Return ``pdf_currency``'s answer from the PDF's text: the strict reading's, else what it states."""
    found = _from_text(file, text, company, ruc)
    if found is None:
        return pdf_invoice.stated_currency(text, ruc, company.ruc, doc, total)
    return found.currency if (found.doc, found.total) == (doc, total) else None


def _xml_of(number: str | None, xmls: Sequence[FileText], *, only_pair: bool) -> FileText | None:
    """Return the XML of this PDF: the one with its number, or the only one beside a PDF with none."""
    for xml in xmls:
        xml_number = _number(xml.doc)
        if xml_number is not None and (number == xml_number or (number is None and only_pair)):
            return xml
    return None


def _from_xml(file: MediaFile, xml: FileText, ruc: str) -> Candidate | None:
    """Return nothing for another issuer's document, or one that is no factura or boleta."""
    number = _number(xml.doc)
    if number is None or xml.issuer != ruc or xml.kind is None:
        return None
    return _candidate(number, xml.kind, xml.total, xml.currency, file.data)


def _from_text(file: MediaFile, text: str, company: Company | None, ruc: str | None) -> Candidate | None:
    """Return the invoice the PDF's own text describes, only when every value of it is read (D242)."""
    if company is None:
        return None
    found = pdf_invoice.read_pdf(text, company.ruc, company.today)
    if not isinstance(found, pdf_invoice.PdfInvoice) or (ruc is not None and found.issuer != ruc):
        return None
    number = _number(found.doc)
    if number is None:
        return None
    return _candidate(number, found.kind.lower(), found.total, found.currency, file.data)


def _from_pdf(file: MediaFile, number: str | None) -> Candidate | None:
    kind = None if number is None else _KIND_BY_LETTER.get(number[0])
    if number is None or kind is None:
        return None
    return Candidate(number, kind, None, None, file.data)


def merge(first: Sequence[Candidate], then: Sequence[Candidate]) -> list[Candidate]:
    """Return one candidate per number, in number order.

    ``first`` wins over ``then``. Within ``then`` a total beats none, and two different totals leave none.
    """
    later: dict[str, Candidate] = {}
    conflicting: set[str] = set()
    for candidate in then:
        kept = later.get(candidate.doc)
        if kept is None or (kept.total is None and candidate.doc not in conflicting):
            later[candidate.doc] = candidate
        elif None not in (kept.total, candidate.total) and (candidate.total, candidate.currency) != (
            kept.total,
            kept.currency,
        ):
            conflicting.add(candidate.doc)
            later[candidate.doc] = replace(kept, total=None, currency=None)
    found = later | {candidate.doc: candidate for candidate in first}
    return [found[doc] for doc in sorted(found)]
