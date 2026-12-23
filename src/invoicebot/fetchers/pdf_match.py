"""Decide whether a PDF's own text names an invoice (R-5.1, D242).

The text comes through the ``FileReader`` port so PDF parsing stays in the sandboxed helper; fetchers never
import ``filetext``.
"""

from __future__ import annotations

import re
from decimal import Decimal

from invoicebot.fetchers.base import FetchInvoice
from invoicebot.kernel.files import FileReader, MediaFile

_PDF_MIME = "application/pdf"
_PDF_NAME = "invoice.pdf"

#: A credit or debit note cites an invoice wherever it says so; text order follows the drawing, not the page.
_NOTE = re.compile(r"NOTA\s+(?:DE\s+)?(?:CR[EÉ]DITO|D[EÉ]BITO)|DOCUMENTO\s+QUE\s+MODIFICA", re.IGNORECASE)
#: A guía's title, not the "Guía de remisión: ..." field a factura carries.
_GUIA_TITLE = re.compile(r"GU[IÍ]A\s+DE\s+REMISI[OÓ]N(?![^\n]{0,20}:)", re.IGNORECASE)
_INVOICE_TITLE = re.compile(r"\b(?:FACTURA|BOLETA)\b", re.IGNORECASE)
_AMOUNT = re.compile(r"(?:(?<=[Ss]/\.)|(?<![\d.,]))(?:\d{1,3}(?:,\d{3})+|\d+)\.\d{2}(?![.,]?\d)")


def _doc_pattern(invoice: FetchInvoice) -> re.Pattern[str]:
    """Match the invoice's serie-numero with any zero padding and optional spaces around the hyphen."""
    serie = re.escape(invoice.serie)
    numero = str(int(invoice.numero))
    return re.compile(rf"(?<![A-Za-z0-9]){serie}\s*-\s*0*{numero}(?!\d)", re.IGNORECASE)


def _names_issuer(text: str, ruc: str) -> bool:
    """Return whether ``text`` holds ``ruc`` as a whole number, not part of a longer one."""
    return re.search(rf"(?<!\d){re.escape(ruc)}(?!\d)", text) is not None


def _is_citing_document(text: str) -> bool:
    """Return whether ``text`` is a note, or a guía whose title comes before any factura or boleta one."""
    if _NOTE.search(text) is not None:
        return True
    guia = _GUIA_TITLE.search(text)
    if guia is None:
        return False
    title = _INVOICE_TITLE.search(text)
    return title is None or guia.start() < title.start()


def _states_total(text: str, total: Decimal) -> bool:
    """Return whether one of the amounts printed in ``text`` is ``total``."""
    return any(Decimal(amount.replace(",", "")) == total for amount in _AMOUNT.findall(text))


async def names_invoice(reader: FileReader, data: bytes, invoice: FetchInvoice, *, need_issuer: bool) -> bool:
    """Return whether ``data``'s PDF is ``invoice`` by its own text (R-5.1).

    The text must hold the serie-numero and the total and must not be a note or a guía that cites the
    invoice; with ``need_issuer`` it must hold the issuer's RUC too.
    """
    text = (await reader.read(MediaFile(data, _PDF_MIME, _PDF_NAME))).text
    if not text or _doc_pattern(invoice).search(text) is None:
        return False
    if _is_citing_document(text) or not _states_total(text, invoice.total):
        return False
    return not need_issuer or _names_issuer(text, invoice.ruc_emisor)
