"""Reads an invoice or a guía from a PDF's text, with no XML to pair it with (R-9.16)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Final, Literal

from invoicebot.modules.expenses import reading

#: A Peruvian RUC: eleven digits starting with 10, 15, 17 or 20.
_RUC: Final = re.compile(r"\b(?:10|15|17|20)\d{9}\b")
#: A guía's series and number: ``EG01-0000123`` reads as ``EG01-123``.
_GUIA_NUMBER: Final = re.compile(r"\b(E[GV]\d{2}|[TV]\d{3})\s*-\s*(\d{1,8})\b")
#: How many non-blank lines make a PDF's title.
_TITLE_LINES: Final = 8
#: The folded words that mark a title as a credit or debit note.
_CREDIT_NOTE_TITLE: Final = ("nota de credito", "nota de debito")
#: The folded words that mark a title as a guía.
_GUIA_TITLE: Final = ("guia de remision", "guia remision")
#: The labels that name the total, as whole folded phrases and never after ``sub``.
_TOTAL_LABEL: Final = re.compile(
    r"(?<!sub)(?<!sub )(?<!sub-)\b(?:"
    r"importe total|total a pagar|importe a pagar|total general|total venta"
    r")\b"
)
#: Folded words that mark a line as something else than the total, matched whole.
_NOT_TOTAL: Final = re.compile(
    r"\b(?:op\.|gravad\w*|inafect\w*|exonerad\w*|gratuit\w*|igv\b|isc\b|detrac\w*|anticipo\w*"
    r"|descuento\w*|percep\w*|retenc\w*)"
)
#: A money with its symbol; its shape matches what ``reading`` reads.
_MONEY: Final = re.compile(
    r"(?:S/\.?|US\$|USD|\$)\s*(?:\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)(?:,\d+)?(?!\d)",
    re.IGNORECASE,
)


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
    """Return a PDF's title: its first ``_TITLE_LINES`` non-blank lines."""
    return "\n".join([line for line in text.splitlines() if line.strip()][:_TITLE_LINES])


def _read_total(text: str, today: date) -> tuple[Decimal, Literal["PEN", "USD"]] | None:
    """Return the one distinct labelled total on its own line, or None when none or several agree."""
    found: set[tuple[Decimal, Literal["PEN", "USD"]]] = set()
    for line in text.splitlines():
        folded = reading.fold(line)
        label = _TOTAL_LABEL.search(folded)
        if label is None or _NOT_TOTAL.search(folded):
            continue
        moneys = list(_MONEY.finditer(folded))
        if len(moneys) != 1 or moneys[0].start() < label.end():
            continue
        proof = reading.read_proof(line, today)
        if proof.amount is not None and proof.currency is not None:
            found.add((proof.amount, proof.currency))
    return next(iter(found)) if len(found) == 1 else None


def _is_credit_note_title(text: str) -> bool:
    title = reading.fold(_title_text(text))
    return any(words in title for words in _CREDIT_NOTE_TITLE)


def _is_guia_title(text: str) -> bool:
    title = reading.fold(_title_text(text))
    has_guia = any(words in title for words in _GUIA_TITLE)
    return has_guia and "factura" not in title and "boleta" not in title


def read_invoice(text: str, buyer_ruc: str, today: date) -> PdfInvoice | PdfUnreadable:
    """Read an invoice from its PDF text (R-9.16): number, total, issuer, buyer, first missing wins."""
    if _is_credit_note_title(text):
        return PdfUnreadable("credit note")
    found = reading.doc_from_text(text)
    if found is None:
        return PdfUnreadable("number")
    kind, doc = found
    total = _read_total(text, today)
    if total is None:
        return PdfUnreadable("total")
    rucs = list(dict.fromkeys(_RUC.findall(text)))
    if not rucs:
        return PdfUnreadable("issuer")
    issuer = rucs[0]
    if len(rucs) < 2 or rucs[1] != buyer_ruc:
        return PdfUnreadable("buyer")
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
    if _is_credit_note_title(text):
        return PdfUnreadable("credit note")
    if not _is_guia_title(text):
        return read_invoice(text, buyer_ruc, today)
    found = _GUIA_NUMBER.search(_title_text(text).upper())
    if found is None:
        return PdfUnreadable("guia number")
    return PdfGuia(f"{found.group(1)}-{int(found.group(2))}")
