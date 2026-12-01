"""The ``perunio`` fetcher: get an invoice's files through the SUNAT port (R-S5).

The port wraps the Perunio provider. A provider block is final for this fetcher and the chain
moves on. Once the port returns the download is paid, so no later failure may be one the chain or
the job queue retries. A port error is retryable (``TIMEOUT``) only when it says nothing may have
been billed: an ``SunatUnavailable`` that may have billed is ``MISSING_DOCS``, since a retry would pay
again. Of the ``invoicebot.sunat`` package this module imports only ``invoicebot.sunat.port``,
so the ``fetchers-are-low`` import contract holds.
"""

from __future__ import annotations

import contextlib
import logging
import re
from pathlib import Path

from invoicebot.config.models import MediaMaxBytes
from invoicebot.fetchers.base import (
    TECHNICAL_REASONS,
    FetchedFile,
    FetchInvoice,
    FetchReason,
    FetchResult,
    is_pdf,
)
from invoicebot.fetchers.portal import sha256_hex, xml_reason
from invoicebot.sunat.port import (
    DocFile,
    DocKey,
    SunatBlocked,
    SunatInvalid,
    SunatPort,
    SunatPortError,
    SunatUnavailable,
    doc_key_text,
)

logger = logging.getLogger(__name__)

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
        except SunatPortError as err:
            return _failure(_reason_for(err))
        return _store(fetched.files, invoice, out_dir / doc_key_text(key), self._max_bytes)


def _reason_for(err: SunatPortError) -> FetchReason:
    """Return a port error's fetch reason; only a failure that cannot have billed may be retried (R-S5)."""
    if isinstance(err, SunatUnavailable):
        return FetchReason.MISSING_DOCS if err.may_have_billed else FetchReason.TIMEOUT
    if isinstance(err, SunatBlocked):
        return FetchReason.PROVIDER_BLOCKED
    return FetchReason.NOT_FOUND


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
    """Store the paid files; a failure keeps none and is never retried (R-5.6, R-S5).

    Only the pdf and xml are invoice files (R-S5). ``stem`` comes from the key, not ``DocFile.filename``.
    A storing failure is MISSING_DOCS: a technical reason or a raised OSError would pay again.
    """
    paths: list[Path] = []
    written: list[FetchedFile] = []
    # ``pipeline/fetch`` names the run folder ``<data_dir>/tmp/<invoice_id>/<job_id>-<hex>``.
    where = {"invoice_id": stem.parent.parent.name, "run": stem.parent.name}
    try:
        reason = _write(files, invoice, stem, max_bytes, written, paths)
    except OSError as err:
        logger.error("perunio: storing a paid download failed: %s", type(err).__name__, extra=where)
        reason = FetchReason.MISSING_DOCS
    else:
        if reason is not None:
            logger.warning("perunio: a paid download was dropped: %s", reason.value, extra=where)
    if reason is None and written:
        return FetchResult(FetchReason.OK, tuple(written), None)
    _discard(paths)
    # xml_reason reports its own read OSError as TECHNICAL.
    if reason in TECHNICAL_REASONS:
        reason = FetchReason.MISSING_DOCS
    return _failure(reason or FetchReason.NOT_FOUND)


def _write(
    files: tuple[DocFile, ...],
    invoice: FetchInvoice,
    stem: Path,
    max_bytes: MediaMaxBytes,
    written: list[FetchedFile],
    paths: list[Path],
) -> FetchReason | None:
    """Write and check the pdf and xml files; return the first bad file's reason, or None (R-5.6).

    ``paths`` gets each path before its write, so the caller can remove a half-written file.
    The digest is computed here: the provider's hash is untrusted.

    Raises:
        OSError: when a file cannot be written or hashed.
    """
    for file in files:
        # An allow-list: any other kind from a provider must not reach a path or a consumer.
        if file.kind not in ("pdf", "xml"):
            continue
        reason = _size_or_type_reason(file, max_bytes)
        if reason is not None:
            return reason
        path = stem.with_name(f"{stem.name}.{file.kind}")
        paths.append(path)
        path.write_bytes(file.content)
        written.append(FetchedFile(file.kind, path, len(file.content), sha256_hex(path)))
        if file.kind == "xml":
            reason = xml_reason(path, invoice)
            if reason is not None:
                return reason
    return None


def _discard(paths: list[Path]) -> None:
    """Remove whatever exists at ``paths``, including a half-written file; never raises OSError."""
    for path in paths:
        # A path that cannot be removed must not raise: the job queue would retry and pay again.
        with contextlib.suppress(OSError):
            path.unlink(missing_ok=True)


def _size_or_type_reason(file: DocFile, max_bytes: MediaMaxBytes) -> FetchReason | None:
    """Return why ``file`` cannot be kept before it is written, or None (R-5.6, R-S5)."""
    if file.kind == "pdf":
        if not is_pdf(file.content):
            return FetchReason.NOT_FOUND
        return FetchReason.MISSING_DOCS if len(file.content) > max_bytes.pdf else None
    return FetchReason.XML_INVALID if len(file.content) > max_bytes.xml else None
