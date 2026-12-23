"""Decide whether a PDF's own text names an invoice (R-5.1, D242).

The text comes through the ``FileReader`` port so PDF parsing stays in the sandboxed helper; fetchers never
import ``filetext``.
"""

from __future__ import annotations

import re

from invoicebot.fetchers.base import FetchInvoice
from invoicebot.kernel.files import FileReader, MediaFile

_PDF_MIME = "application/pdf"
_PDF_NAME = "invoice.pdf"


def _doc_pattern(invoice: FetchInvoice) -> re.Pattern[str]:
    """Match the invoice's serie-numero with any zero padding and optional spaces around the hyphen."""
    serie = re.escape(invoice.serie)
    numero = str(int(invoice.numero))
    return re.compile(rf"(?<![A-Za-z0-9]){serie}\s*-\s*0*{numero}(?!\d)", re.IGNORECASE)


def _names_issuer(text: str, ruc: str) -> bool:
    """Return whether ``text`` holds ``ruc`` as a whole number, not part of a longer one."""
    return re.search(rf"(?<!\d){re.escape(ruc)}(?!\d)", text) is not None


async def names_invoice(reader: FileReader, data: bytes, invoice: FetchInvoice, *, need_issuer: bool) -> bool:
    """Return whether ``data``'s PDF text names ``invoice`` and, if ``need_issuer``, its RUC (R-5.1)."""
    text = (await reader.read(MediaFile(data, _PDF_MIME, _PDF_NAME))).text
    if not text or _doc_pattern(invoice).search(text) is None:
        return False
    return not need_issuer or _names_issuer(text, invoice.ruc_emisor)
