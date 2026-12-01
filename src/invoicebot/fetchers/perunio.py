"""The ``perunio`` fetcher: get an invoice's files through the SUNAT port (R-S5).

The port wraps the Perunio provider. A provider block is final for this fetcher and the chain
moves on. Of the ``invoicebot.sunat`` package this module imports only ``invoicebot.sunat.port``,
so the ``fetchers-are-low`` import contract holds.
"""

from __future__ import annotations

from pathlib import Path

from invoicebot.fetchers.base import FetchedFile, FetchInvoice, FetchReason, FetchResult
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


class PerunioFetcher:
    """The ``perunio`` fetcher: one port call per fetch (R-S5)."""

    def __init__(self, port: SunatPort, kinds: frozenset[str]) -> None:
        self._port = port
        self._kinds = kinds

    async def fetch(self, invoice: FetchInvoice, out_dir: Path) -> FetchResult:
        """Fetch ``invoice`` through the port and map every port error to a reason (R-S5)."""
        try:
            key = _key(invoice)
        except (SunatInvalid, ValueError):
            return _failure(FetchReason.NOT_FOUND)
        try:
            fetched = await self._port.fetch_document(key, self._kinds)
        except (SunatNotFound, SunatInvalid):
            return _failure(FetchReason.NOT_FOUND)
        except SunatUnavailable:
            return _failure(FetchReason.TIMEOUT)
        except SunatBlocked:
            return _failure(FetchReason.PROVIDER_BLOCKED)
        return FetchResult(FetchReason.OK, _write(fetched.files, key, out_dir), None)


def _failure(reason: FetchReason) -> FetchResult:
    """Return a failed result: no files."""
    return FetchResult(reason, (), None)


def _key(invoice: FetchInvoice) -> DocKey:
    """Build the port's key; raises SunatInvalid, or ValueError for a ``numero`` that is no integer."""
    return DocKey(invoice.ruc_emisor, invoice.tipo, invoice.serie, int(invoice.numero), "recibido")


def _write(files: tuple[DocFile, ...], key: DocKey, out_dir: Path) -> tuple[FetchedFile, ...]:
    """Write the pdf and xml files into ``out_dir``; the CDR is not an invoice file (R-S5)."""
    written: list[FetchedFile] = []
    for file in files:
        if file.kind == "cdr":
            continue
        # The name is built from the key, never from file.filename: a provider's filename is untrusted.
        path = out_dir / f"{doc_key_text(key)}.{file.kind}"
        path.write_bytes(file.content)
        written.append(FetchedFile(file.kind, path, len(file.content), file.sha256))
    return tuple(written)
