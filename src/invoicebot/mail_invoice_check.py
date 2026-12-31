"""The mailed-invoice checker: capture's PDF reader and SUNAT's existence check as one port (R-I15, R-I16).

The reader capture's ``extract`` step uses reads the PDF, so the invoice's number, date and total are what
capture will store; the dedupe and the SUNAT question then agree with it (E-D652).
"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from uuid import uuid4

from invoicebot.config.models import Config
from invoicebot.extract.fields import Reading
from invoicebot.extract.qr_payload import canonical_numero
from invoicebot.kernel.mail_invoice import Confirmation, MailInvoice
from invoicebot.pipeline.handlers import TMP_DIRECTORY
from invoicebot.pipeline.probe_files import PdfReader
from invoicebot.pipeline.validate import qualifies
from invoicebot.sunat import verdict
from invoicebot.sunat.validator import Validator

logger = logging.getLogger(__name__)

#: SUNAT document types the inbox registers: factura and boleta.
KINDS = frozenset({"01", "03"})


class CaptureMailInvoiceChecker:
    """Reads with ``reader`` and asks ``validator``; the helper reads a file, so the PDF is staged in tmp."""

    def __init__(self, cfg: Config, data_dir: Path, reader: PdfReader, validator: Validator) -> None:
        self._cfg = cfg
        self._tmp = data_dir / TMP_DIRECTORY
        self._reader = reader
        self._validator = validator

    async def read(self, pdf: bytes) -> MailInvoice | None:
        """Return the invoice the PDF reads as, or None."""
        reading = await self._read(pdf)
        if reading is None or reading.missing_required() or not qualifies(reading, self._cfg):
            return None
        serie, numero = reading.value("serie"), reading.value("numero")
        issuer = reading.value("ruc_emisor")
        if serie is None or numero is None or issuer is None or reading.value("tipo") not in KINDS:
            return None
        number = canonical_numero(numero) if numero.isdecimal() else numero
        return MailInvoice(issuer, f"{serie.upper()}-{number}", reading)

    async def confirm(self, invoice: MailInvoice) -> Confirmation:
        """Ask SUNAT; no answer is not a refusal."""
        reading = invoice.reading
        if not isinstance(reading, Reading):
            return Confirmation.NO_ANSWER
        status = await self._validator.check(reading)
        if status is None:
            return Confirmation.NO_ANSWER
        return Confirmation.CONFIRMED if verdict.confirms(status.estado_cp) else Confirmation.UNCONFIRMED

    async def _read(self, pdf: bytes) -> Reading | None:
        path = self._tmp / f"mail-invoice-{uuid4().hex}.pdf"
        try:
            await asyncio.to_thread(_write, path, pdf)
            return await self._reader(path)
        except (OSError, RuntimeError, TimeoutError) as err:
            # The helper timed out, was killed or failed: a file that cannot be read is no invoice. Only the
            # error type is logged, never anything of the file.
            logger.warning("mail invoice: the PDF could not be read (%s)", type(err).__name__)
            return None
        finally:
            await asyncio.to_thread(path.unlink, True)


def _write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
