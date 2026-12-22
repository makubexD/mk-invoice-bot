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
_TITLE_LINES: Final = 5
#: The folded words that mark a title as a guía.
_GUIA_TITLE: Final = ("guia de remision", "guia remision")
#: The labels that name the total on a folded line.
_TOTAL_LABELS: Final = ("importe total", "total a pagar", "importe a pagar", "total general", "total venta")
#: The folded words that mark a line as something else than the total.
_NOT_TOTAL: Final = (
    "op.",
    "gravad",
    "inafect",
    "exonerad",
    "gratuit",
    "igv",
    "isc",
    "detrac",
    "anticipo",
    "descuento",
    "percep",
    "retenc",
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


def _is_total_line(line: str) -> bool:
    folded = reading.fold(line)
    return any(label in folded for label in _TOTAL_LABELS) and not any(word in folded for word in _NOT_TOTAL)


def _read_total(text: str, today: date) -> tuple[Decimal, Literal["PEN", "USD"]] | None:
    """Return the one distinct total among the labelled lines, or None when none or several agree."""
    lines = text.splitlines()
    found: set[tuple[Decimal, Literal["PEN", "USD"]]] = set()
    for index, line in enumerate(lines):
        if not _is_total_line(line):
            continue
        proof = reading.read_proof("\n".join(lines[index : index + 2]), today)
        if proof.amount is not None and proof.currency is not None:
            found.add((proof.amount, proof.currency))
    return next(iter(found)) if len(found) == 1 else None


def _is_guia_title(text: str) -> bool:
    nonblank = [line for line in text.splitlines() if line.strip()]
    title = reading.fold("\n".join(nonblank[:_TITLE_LINES]))
    return any(words in title for words in _GUIA_TITLE)


def read_invoice(text: str, buyer_ruc: str, today: date) -> PdfInvoice | PdfUnreadable:
    """Read an invoice from its PDF text (R-9.16): number, total, issuer, buyer, first missing wins."""
    found = reading.doc_from_text(text)
    if found is None:
        return PdfUnreadable("number")
    kind, doc = found
    total = _read_total(text, today)
    if total is None:
        return PdfUnreadable("total")
    rucs = _RUC.findall(text)
    if not rucs:
        return PdfUnreadable("issuer")
    issuer = rucs[0]
    if issuer == buyer_ruc or buyer_ruc not in rucs[1:]:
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
    if not _is_guia_title(text):
        return read_invoice(text, buyer_ruc, today)
    found = _GUIA_NUMBER.search(text)
    if found is None:
        return PdfUnreadable("guia number")
    return PdfGuia(f"{found.group(1).upper()}-{int(found.group(2))}")
