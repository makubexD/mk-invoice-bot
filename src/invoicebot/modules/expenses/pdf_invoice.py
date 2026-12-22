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
_GUIA: Final = re.compile(r"\b(E[GV]\d{2})\s*[-‐‑–—−]\s*(\d{1,8})\b")


@dataclass(frozen=True)
class PdfInvoice:
    """What an invoice's PDF text gives: number, kind, issuer, total and currency."""

    doc: str
    kind: str
    issuer: str
    total: Decimal
    currency: Literal["PEN", "USD"]


@dataclass(frozen=True)
class PdfUnreadable:
    """Why an invoice's PDF text could not be read: the first field that is missing."""

    field: str


def read_invoice(text: str, buyer_ruc: str, today: date) -> PdfInvoice | PdfUnreadable:
    """Read an invoice from its PDF text (R-9.16): number, total, issuer, buyer, first missing wins."""
    found = reading.doc_from_text(text)
    if found is None:
        return PdfUnreadable("number")
    kind, doc = found
    proof = reading.read_proof(text, today)
    if proof.amount is None or proof.currency is None:
        return PdfUnreadable("total")
    rucs = _RUC.findall(text)
    issuer = next((ruc for ruc in rucs if ruc != buyer_ruc), None)
    if issuer is None:
        return PdfUnreadable("issuer")
    if buyer_ruc not in rucs:
        return PdfUnreadable("buyer")
    return PdfInvoice(
        doc=doc,
        kind="Factura" if kind == "factura" else "Boleta",
        issuer=issuer,
        total=proof.amount,
        currency=proof.currency,
    )


def guia_number(text: str) -> str | None:
    """Return the guía's number as ``EG01-123``, None when the text has none or is an invoice (R-9.16)."""
    if reading.doc_from_text(text) is not None:
        return None
    found = _GUIA.search(text)
    if found is None:
        return None
    return f"{found.group(1).upper()}-{int(found.group(2))}"
