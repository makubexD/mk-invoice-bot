"""Reads an invoice or a guía from a PDF's text, with no XML to pair it with (R-9.16)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Final, Literal

from invoicebot.modules.expenses import reading
from invoicebot.modules.expenses.names import doc_text

#: A Peruvian RUC: eleven digits starting with 10, 15, 17 or 20.
_RUC: Final = re.compile(r"\b(?:10|15|17|20)\d{9}\b")
#: A guía's series and number: ``EG01-0000123`` reads as ``EG01-123``.
_GUIA_NUMBER: Final = re.compile(r"\b(E[GV]\d{2}|[TV]\d{3})\s*-\s*(\d{1,8})\b")
#: How many non-blank lines make a PDF's title.
_TITLE_LINES: Final = 8
#: The folded phrases that mark a text as a credit or debit note, as whole words.
_CREDIT_NOTE_PHRASE: Final = re.compile(
    r"\b(?:nota de credito|nota credito|nota de debito|nota debito|documento que modifica)\b"
)
#: A credit or debit note's series starts with one of these.
_CREDIT_NOTE_SERIES: Final = ("FC", "FD", "BC", "BD")
#: The folded phrase that marks a title as a guía, as whole words.
_GUIA_TITLE: Final = re.compile(r"\b(?:guia de remision|guia remision)\b")
#: Folded invoice words, as whole words: a guía title with one anywhere is ambiguous.
_INVOICE_WORD: Final = re.compile(r"\b(?:factura|boleta)\b")
#: The labels that name the total, as whole folded phrases and never after ``sub``.
_TOTAL_LABEL: Final = re.compile(
    r"(?<!sub)(?<!sub )(?<!sub-)\b(?:importe total|total a pagar|importe a pagar|total general)\b"
)
#: Folded words that mark a line as something else than the total, matched whole.
_NOT_TOTAL: Final = re.compile(
    r"\b(?:op\.|gravad\w*|inafect\w*|exonerad\w*|gratuit\w*|igv\b|isc\b|detrac\w*|anticipo\w*"
    r"|descuento\w*|percep\w*|retenc\w*|cuota\b|pendiente\b)"
)
#: A money with its symbol; its shape matches what ``reading`` reads.
_MONEY: Final = re.compile(
    r"(?:S/\.?|US\$|USD|\$)\s*(?:\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)(?:,\d+)?(?!\d)",
    re.IGNORECASE,
)
#: A thousands separator written as an apostrophe, never read as money.
_APOSTROPHE_THOUSANDS: Final = re.compile(r"\d'\d{3}")


@dataclass(frozen=True)
class PdfInvoice:
    """What an invoice's PDF text gives: number, kind, issuer, total and currency."""

    doc: str
    kind: str
    issuer: str
    total: Decimal
    currency: Literal["PEN", "USD"]


@dataclass(frozen=True)
class PdfGuia:
    """A guía's number read from its PDF text."""

    number: str


@dataclass(frozen=True)
class PdfUnreadable:
    """Why a PDF's text could not be read: the first field that is missing."""

    field: str


def _title_text(text: str) -> str:
    """Return a PDF's title: its first ``_TITLE_LINES`` non-blank lines, whitespace collapsed."""
    lines = [line for line in text.splitlines() if line.strip()][:_TITLE_LINES]
    return " ".join(" ".join(lines).split())


def _candidate_total(
    line: str, folded: str, label_end: int, today: date
) -> tuple[Decimal, Literal["PEN", "USD"]] | None:
    """Return the one symbol-bearing money after the label on a candidate line, else None."""
    moneys = list(_MONEY.finditer(folded))
    if len(moneys) != 1 or moneys[0].start() < label_end:
        return None
    proof = reading.read_proof(line, today)
    if proof.amount is None or proof.currency is None:
        return None
    return proof.amount, proof.currency


def _read_total(text: str, today: date) -> tuple[Decimal, Literal["PEN", "USD"]] | None:
    """Return the one total all candidate lines agree on, or None when missing or ambiguous."""
    found: set[tuple[Decimal, Literal["PEN", "USD"]]] = set()
    candidates = 0
    for line in text.splitlines():
        folded = reading.fold(line)
        label = _TOTAL_LABEL.search(folded)
        if label is None or _NOT_TOTAL.search(folded):
            continue
        candidates += 1
        if _APOSTROPHE_THOUSANDS.search(folded):
            return None
        money = _candidate_total(line, folded, label.end(), today)
        if money is None:
            return None
        found.add(money)
    if candidates == 0 or len(found) != 1:
        return None
    return next(iter(found))


def _is_credit_note(text: str) -> bool:
    """Return True when the folded text names a credit or debit note or its series is one."""
    if _CREDIT_NOTE_PHRASE.search(" ".join(reading.fold(text).split())):
        return True
    return any(found.group(1).startswith(_CREDIT_NOTE_SERIES) for found in reading.DOC.finditer(text.upper()))


def _read_doc(text: str) -> tuple[Literal["factura", "boleta"], str] | None:
    """Return the one distinct document number in the text, None when missing or several."""
    found: dict[str, Literal["factura", "boleta"]] = {}
    for match in reading.DOC.finditer(text.upper()):
        series, number = match.group(1), match.group(2)
        kind: Literal["factura", "boleta"] = "boleta" if series.startswith(("B", "EB")) else "factura"
        found[doc_text(series, number)] = kind
    if len(found) != 1:
        return None
    doc, kind = next(iter(found.items()))
    return kind, doc


def _guia_state(text: str) -> Literal["guia", "invoice", "ambiguous"]:
    """Return whether the text is a guía, an invoice, or both at once."""
    title = reading.fold(_title_text(text))
    if not _GUIA_TITLE.search(title):
        return "invoice"
    if _INVOICE_WORD.search(reading.fold(text)):
        return "ambiguous"
    return "guia"


def read_invoice(text: str, buyer_ruc: str, today: date) -> PdfInvoice | PdfUnreadable:
    """Read an invoice from its PDF text (R-9.16): number, total, issuer, buyer, first missing wins."""
    if _is_credit_note(text):
        return PdfUnreadable("credit note")
    found = _read_doc(text)
    if found is None:
        return PdfUnreadable("number")
    kind, doc = found
    total = _read_total(text, today)
    if total is None:
        return PdfUnreadable("total")
    rucs = list(dict.fromkeys(_RUC.findall(text)))
    if len(rucs) < 2:
        return PdfUnreadable("issuer")
    if len(rucs) > 2 or rucs[1] != buyer_ruc:
        return PdfUnreadable("buyer")
    issuer = rucs[0]
    amount, currency = total
    return PdfInvoice(
        doc=doc,
        kind="Factura" if kind == "factura" else "Boleta",
        issuer=issuer,
        total=amount,
        currency=currency,
    )


def read_pdf(text: str, buyer_ruc: str, today: date) -> PdfInvoice | PdfGuia | PdfUnreadable:
    """Read a PDF's text as a guía by its title, else as an invoice (R-9.16)."""
    if _is_credit_note(text):
        return PdfUnreadable("credit note")
    state = _guia_state(text)
    if state == "ambiguous":
        return PdfUnreadable("guia or invoice")
    if state == "invoice":
        return read_invoice(text, buyer_ruc, today)
    found = _GUIA_NUMBER.search(_title_text(text).upper())
    if found is None:
        return PdfUnreadable("guia number")
    return PdfGuia(f"{found.group(1)}-{int(found.group(2))}")
