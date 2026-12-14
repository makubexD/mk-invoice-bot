"""The ERP's file reader: a photo or PDF in the sandboxed text helper, an invoice XML by capture's parser.

Reading is a help, never a gate (E-D045): every failure gives an empty ``FileText``. No text or file name
is logged.
"""

from __future__ import annotations

import asyncio
import json
import logging
import sys
from dataclasses import dataclass, field, replace
from pathlib import PurePath

from invoicebot.config.models import Extraction, MediaLimits
from invoicebot.extract.ubl import (
    XmlRejected,
    credit_note,
    invoice_buyer,
    invoice_currency,
    invoice_lines,
    parse_invoice_xml,
)
from invoicebot.helper import run_helper
from invoicebot.kernel.files import CreditNote, FileText, InvoiceLine, MediaFile
from invoicebot.pipeline.extract import extract_helper_env

logger = logging.getLogger(__name__)

HELPER_MODULE = "invoicebot.extract.text"
MAX_OUTPUT_BYTES = 256 * 1024
#: The currencies an expense can be filed in; any other leaves the total for the person to type.
_CURRENCIES = frozenset({"PEN", "USD"})
#: SUNAT document types an expense can be backed by.
_KINDS = {"01": "factura", "03": "boleta"}


@dataclass(frozen=True)
class HelperReader:
    """A ``FileReader``; ``helper_prefix`` is the sandbox wrapper (D147).

    ``slot`` is the app's heavy slot, held while the helper runs; it is not reentrant.
    """

    extraction: Extraction
    media: MediaLimits
    helper_prefix: tuple[str, ...]
    slot: asyncio.Semaphore = field(repr=False)

    async def read(self, file: MediaFile) -> FileText:
        """Return the text of ``file``, or an empty one when it cannot be read."""
        try:
            # The mime decides first: a sender may name a PDF or a photo anything (D227).
            if file.mime == "application/pdf":
                return await self._from_helper("pdf", file.data, self.media.max_bytes.pdf)
            if file.mime.startswith("image/"):
                return await self._from_helper("photo", file.data, self.media.max_bytes.image)
            if file.mime.endswith("/xml") or PurePath(file.name).suffix.lower() == ".xml":
                return await asyncio.to_thread(_from_xml, file.data)
        except (XmlRejected, OSError, TimeoutError, RuntimeError, ValueError, KeyError, TypeError) as err:
            logger.warning("file reading failed: %s", type(err).__name__)
        return FileText("")

    async def _from_helper(self, kind: str, data: bytes, max_bytes: int) -> FileText:
        if len(data) > max_bytes:
            return FileText("")
        ocr = self.extraction.ocr
        argv = [
            *self.helper_prefix,
            sys.executable,
            "-P",
            "-m",
            HELPER_MODULE,
            kind,
            str(max_bytes),
            str(self.extraction.max_image_px),
            str(self.media.max_pdf_pages),
            ocr.engine,
            ocr.lang,
            str(ocr.psm),
            str(ocr.timeout_s),
        ]
        env = extract_helper_env(self.media)
        async with self.slot:
            stdout = await run_helper(argv, data, env, self.extraction.helper_timeout_s, MAX_OUTPUT_BYTES)
        text = json.loads(stdout)["text"]
        if not isinstance(text, str):
            raise TypeError("helper text is not a string")
        return FileText(text)


def _from_xml(data: bytes) -> FileText:
    if (note := credit_note(data)) is not None:
        return FileText("", kind="nota_credito", credit_note=CreditNote(*note))
    reading = parse_invoice_xml(data)
    serie, numero = reading.fields.get("serie"), reading.fields.get("numero")
    doc = None if serie is None or numero is None else f"{serie.value}-{numero.value}"
    issuer, tipo = reading.fields.get("ruc_emisor"), reading.fields.get("tipo")
    currency, total = invoice_currency(data), reading.amount("total")
    base = FileText(
        "",
        doc=doc,
        issuer=None if issuer is None else issuer.value,
        kind=None if tipo is None else _KINDS.get(tipo.value),
        lines=tuple(InvoiceLine(*line) for line in invoice_lines(data)),
        buyer=invoice_buyer(data),
        stated_total=total,
        stated_currency=currency,
    )
    if currency not in _CURRENCIES:
        return base
    return replace(base, total=total, currency=None if total is None else currency)
