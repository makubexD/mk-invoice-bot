"""The ``perunio`` fetcher: get an invoice's files through the SUNAT port (R-S5).

The port wraps the Perunio provider. A provider block is final for this fetcher and the chain
moves on. Of the ``invoicebot.sunat`` package this module imports only ``invoicebot.sunat.port``,
so the ``fetchers-are-low`` import contract holds.
"""

from __future__ import annotations

import re
from pathlib import Path

from invoicebot.config.models import MediaMaxBytes
from invoicebot.fetchers.base import FetchedFile, FetchInvoice, FetchReason, FetchResult, is_pdf
from invoicebot.fetchers.portal import sha256_hex, xml_reason
from invoicebot.sunat.port import (
    DocFile,
    DocKey,
    SunatBlocked,
    SunatInvalid,
    SunatNotFound,
    SunatPort,
    SunatUnavailable,
    doc_key_text,
)

PERUNIO_FETCHER = "perunio"
_NUMERO = re.compile(r"[0-9]{1,8}")


class PerunioFetcher:
    """The ``perunio`` fetcher: one port call per fetch (R-S5)."""

    def __init__(self, port: SunatPort, kinds: frozenset[str], max_bytes: MediaMaxBytes) -> None:
        self._port = port
        self._kinds = kinds
        self._max_bytes = max_bytes

    async def fetch(self, invoice: FetchInvoice, out_dir: Path) -> FetchResult:
        """Fetch ``invoice`` through the port and map every port error to a reason (R-S5)."""
        try:
            key = _key(invoice)
        except SunatInvalid:
            return _failure(FetchReason.NOT_FOUND)
        try:
            fetched = await self._port.fetch_document(key, self._kinds)
        except (SunatNotFound, SunatInvalid):
            return _failure(FetchReason.NOT_FOUND)
        except SunatUnavailable:
            return _failure(FetchReason.TIMEOUT)
        except SunatBlocked:
            return _failure(FetchReason.PROVIDER_BLOCKED)
        return _store(fetched.files, invoice, out_dir / doc_key_text(key), self._max_bytes)


def _failure(reason: FetchReason) -> FetchResult:
    """Return a failed result: no files."""
    return FetchResult(reason, (), None)


def _key(invoice: FetchInvoice) -> DocKey:
    """Build the port's key; raises SunatInvalid for a stored value no key can hold."""
    if _NUMERO.fullmatch(invoice.numero) is None:
        raise SunatInvalid("invalid DocKey.numero")
    return DocKey(invoice.ruc_emisor, invoice.tipo, invoice.serie, int(invoice.numero), "recibido")


def _store(
    files: tuple[DocFile, ...], invoice: FetchInvoice, stem: Path, max_bytes: MediaMaxBytes
) -> FetchResult:
    """Write and check the pdf and xml files; one bad file fails the fetch and keeps none (R-5.6).

    The CDR is not an invoice file (R-S5). ``stem`` comes from the key, never from ``DocFile.filename``,
    and the digest is computed here: the provider's name and hash are untrusted.
    """
    written: list[FetchedFile] = []
    reason: FetchReason | None = None
    for file in files:
        if file.kind == "cdr":
            continue
        reason = _size_or_type_reason(file, max_bytes)
        if reason is not None:
            break
        path = stem.with_name(f"{stem.name}.{file.kind}")
        path.write_bytes(file.content)
        written.append(FetchedFile(file.kind, path, len(file.content), sha256_hex(path)))
        if file.kind == "xml":
            reason = xml_reason(path, invoice)
            if reason is not None:
                break
    if reason is None and written:
        return FetchResult(FetchReason.OK, tuple(written), None)
    for stored in written:
        stored.path.unlink(missing_ok=True)
    return _failure(reason or FetchReason.NOT_FOUND)


def _size_or_type_reason(file: DocFile, max_bytes: MediaMaxBytes) -> FetchReason | None:
    """Return why ``file`` cannot be kept before it is written, or None (R-5.6)."""
    if file.kind == "pdf":
        if not is_pdf(file.content):
            return FetchReason.NOT_FOUND
        return FetchReason.TECHNICAL if len(file.content) > max_bytes.pdf else None
    return FetchReason.XML_INVALID if len(file.content) > max_bytes.xml else None
