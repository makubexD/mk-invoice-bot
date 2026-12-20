"""The invoices that may be the one an expense lacks, from capture and from the mailbox (R-G20).

Only a candidate with a total can be filed without a person: capture's, or a mailbox PDF paired with its XML.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal
from pathlib import Path, PurePath

from invoicebot.kernel.capture_lookup import CapturedInvoice
from invoicebot.kernel.files import FileReader, FileText, MediaFile
from invoicebot.kernel.mail import MailMessage
from invoicebot.modules.expenses import reading

_CURRENCIES = frozenset({"PEN", "USD"})
#: Without an XML, only a number starting with these says what the document is.
_PDF_MAGIC = b"%PDF-"
_KIND_BY_LETTER = {"F": "factura", "B": "boleta"}
#: A note's number mention, removed from a PDF's text before reading its own number.
_NOTE_NUMBER = re.compile(
    r"\bnota de (?:cr[eé]dito|d[eé]bito)(?: electr[oó]nica)?[\s:]*(?:n[°º.ro]*\s*)?[FB][A-Z0-9]{3} ?- ?\d+",
    re.IGNORECASE,
)
#: A credit or debit note's own title: a line that starts with it, or the phrase followed by its series and
#: number. An invoice that only mentions a note ("sin nota de crédito no hay cambios") matches neither.
_NOTE_TITLE = re.compile(
    r"^[ \t]*nota de (?:cr[eé]dito|d[eé]bito)\b|" + _NOTE_NUMBER.pattern,
    re.IGNORECASE | re.MULTILINE,
)
#: A phrase only a credit or debit note prints, whatever the order of its title and the documents it names.
_NOTE_PHRASE = re.compile(
    r"\bdocumento\s+que\s+modifica\b"
    r"|\bdocumento\s+modificado\b"
    r"|\bdocumento\s+afectado\b"
    r"|\bmotivo\s+de\s+la\s+nota\b"
    r"|\bmotivo\s+de\s+emisi[oó]n\b",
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
    """Whether ``text`` is a credit or debit note's own title.

    A document states its own title before the documents it refers to, unless it prints a phrase only notes
    print, which makes it a note wherever its title stands.
    """
    plain = unicodedata.normalize("NFKC", text)
    note = _NOTE_TITLE.search(plain)
    if note is None:
        return False
    if _NOTE_PHRASE.search(plain):
        return True
    invoice = _INVOICE_TITLE.search(plain)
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
        _candidate(number, i.kind, i.total, i.currency, i.pdf_path)
        for i in invoices
        if (number := _number(i.doc)) is not None
    ]


async def mailed(messages: Sequence[MailMessage], reader: FileReader | None, ruc: str) -> list[Mailed]:
    """Return the candidates of the messages that belong to ``ruc``: an attachment's name or text holds it."""
    found: list[Mailed] = []
    for message in messages:
        found += [
            Mailed(message.received, replace(c, mailed=True, sender=message.sender, subject=message.subject))
            for c in await _of_message(message.files, reader, ruc)
        ]
    return found


async def _read(reader: FileReader | None, file: MediaFile) -> FileText:
    return FileText("") if reader is None else await reader.read(file)


def _is_pdf(file: MediaFile) -> bool:
    return file.mime == "application/pdf" or PurePath(file.name).suffix.lower() == ".pdf"


async def _of_message(files: Sequence[MediaFile], reader: FileReader | None, ruc: str) -> list[Candidate]:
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
        own = reading.doc_from_name(file.name) or reading.doc_from_text(_without_note_numbers(read.text))
        number = None if own is None else own[1]
        xml = _xml_of(number, xmls, only_pair=len(pdfs) == 1 and len(xmls) == 1)
        # A note is no invoice: its title before any invoice title (or a phrase only notes print), or the
        # only PDF beside a credit note's XML.
        note_xml = len(pdfs) == 1 and any(x.kind == "nota_credito" for x in xmls)
        if xml is None and (note_xml or _is_note(read.text)):
            continue
        candidate = _from_pdf(file, number) if xml is None else _from_xml(file, xml, ruc)
        if candidate is not None:
            found.append(candidate)
    return found


async def first_pdf(
    files: Sequence[MediaFile], reader: FileReader | None, *, ruc: str | None
) -> Candidate | None:
    """Return the first real PDF of ``files`` as an XML beside it describes it, or None.

    With ``ruc``, an XML of another issuer is no description of it.
    """
    pdfs = [file for file in files if _is_pdf(file) and file.data.startswith(_PDF_MAGIC)]
    if not pdfs:
        return None
    xmls = [await _read(reader, file) for file in files if file.mime == "application/xml"]
    own = reading.doc_from_name(pdfs[0].name) or reading.doc_from_text((await _read(reader, pdfs[0])).text)
    xml = _xml_of(None if own is None else own[1], xmls, only_pair=len(pdfs) == 1 and len(xmls) == 1)
    issuer = ruc or (None if xml is None else xml.issuer)
    return None if xml is None or issuer is None else _from_xml(pdfs[0], xml, issuer)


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
