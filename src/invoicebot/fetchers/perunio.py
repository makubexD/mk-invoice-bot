"""The ``perunio`` fetcher: get an invoice's files through the SUNAT port (R-S5).

The port wraps the Perunio provider. A provider block is final for this fetcher and the chain
moves on; paid files that came with an error that cannot be retried are still delivered.
Once the port returns the download is paid, so no later failure may be one the chain or
the job queue retries. A port error is retryable (``TIMEOUT``) only when it says nothing may have
been billed: an ``SunatUnavailable`` that may have billed is ``MISSING_DOCS``, since a retry would pay
again. Of the ``invoicebot.sunat`` package this module imports only ``invoicebot.sunat.port``,
so the ``fetchers-are-low`` import contract holds.
"""

from __future__ import annotations

import asyncio
import contextlib
import errno
import hashlib
import logging
import os
import re
import stat
import uuid
from collections.abc import Awaitable, Callable, Iterator, Mapping
from pathlib import Path
from typing import Final

from invoicebot.channels.media_limits import DIRECTORY_MODE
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
    FILE_KINDS,
    DocFile,
    DocKey,
    FileKind,
    SunatBlocked,
    SunatInvalid,
    SunatPort,
    SunatPortError,
    SunatUnavailable,
    doc_key_text,
)

logger = logging.getLogger(__name__)

_NUMERO = re.compile(r"[0-9]{1,8}")

#: The folder, inside the invoice's own folder, where paid files wait for a later run (R-S5, E-D055).
PAID_DIRECTORY: Final = "perunio-paid"
#: The most a kept file may hold when it is read back: the size no Perunio file exceeds.
MAX_KEPT_BYTES: Final = 10 * 1024 * 1024
#: The mode of a kept file: the owner only.
FILE_MODE: Final = 0o600
#: The order the files are stored and returned in.
_KIND_ORDER: tuple[FileKind, ...] = ("pdf", "xml", "cdr")


class PerunioFetcher:
    """The ``perunio`` fetcher: one port call per fetch (R-S5)."""

    def __init__(
        self,
        port: SunatPort,
        kinds: frozenset[str],
        max_bytes: MediaMaxBytes,
        kinds_now: Callable[[], Awaitable[frozenset[str]]] | None = None,
    ) -> None:
        """Ask for ``kinds``, or for what ``kinds_now`` answers at each fetch, so a saved choice counts."""
        self._port = port
        self._kinds = kinds
        self._kinds_now = kinds_now
        self._max_bytes = max_bytes

    async def fetch(self, invoice: FetchInvoice, out_dir: Path) -> FetchResult:
        """Fetch ``invoice`` through the port and map every port error to a reason (R-S5).

        Every paid file is kept in ``<invoice folder>/perunio-paid/<key>/`` the moment the port
        returns or fails, before anything else can fail. A later run for the same key asks the port
        only for the kinds not kept (E-D055). A cancelled call, as at shutdown, keeps them too and
        stays cancelled.
        """
        try:
            key = _key(invoice)
        except SunatInvalid:
            return _failure(FetchReason.NOT_FOUND)
        kept_dir = paid_dir(out_dir.parent, key)
        where = _where(out_dir)
        kinds = self._kinds if self._kinds_now is None else await self._kinds_now()
        files = list(await asyncio.to_thread(load_paid, kept_dir, kinds, where))
        missing = kinds - {file.kind for file in files}
        if missing:
            try:
                fetched = await self._port.fetch_document(key, frozenset(missing))
            except asyncio.CancelledError as err:
                # no thread: a second cancel at shutdown could drop a write still queued for one
                keep_paid(kept_dir, getattr(err, "paid_files", ()), where)
                raise
            except SunatPortError as err:
                kept = await keep_paid_through_cancel(kept_dir, err.paid_files, where)
                reason = _reason_for(err)
                files.extend(err.paid_files)
                # a retry asks only for the kinds not kept, so only a kept timeout may be retried; paid
                # files that could not be kept would be paid again, so that error is final: deliver them
                if not files or (kept and reason is FetchReason.TIMEOUT):
                    logger.warning(
                        "perunio: failed: %s, reason %s, may_have_billed=%s",
                        type(err).__name__,
                        reason.value,
                        err.may_have_billed,
                        extra=where,
                    )
                    return _failure(reason)
                _log_delivered_despite(err, out_dir)
            else:
                await keep_paid_through_cancel(kept_dir, fetched.files, where)
                files.extend(fetched.files)
        files.sort(key=_kind_position)
        return _store(tuple(files), invoice, out_dir / doc_key_text(key), self._max_bytes)


def _kind_position(file: DocFile) -> int:
    """Return where ``file`` goes in the stored order; an unknown kind goes last."""
    return _KIND_ORDER.index(file.kind) if file.kind in _KIND_ORDER else len(_KIND_ORDER)


def _where(out_dir: Path) -> dict[str, str]:
    """Return the log fields naming the run: ``out_dir`` is ``<tmp>/<invoice_id>/<job_id>-<hex>``."""
    return {"invoice_id": out_dir.parent.name, "run": out_dir.name}


def paid_dir(invoice_dir: Path, key: DocKey) -> Path:
    """Return the folder that keeps the paid files of ``key`` inside ``invoice_dir`` (R-S5, R-S11)."""
    return invoice_dir / PAID_DIRECTORY / doc_key_text(key)


def paid_files_kept(invoice_dir: Path, invoice: FetchInvoice, kinds: frozenset[str]) -> bool:
    """Return whether ``invoice_dir`` keeps a readable paid file of every one of ``kinds`` (R-S5).

    A blocking read; call it off the event loop.
    """
    try:
        key = _key(invoice)
    except SunatInvalid:
        return False
    found = load_paid(paid_dir(invoice_dir, key), kinds, {})
    return bool(kinds) and kinds <= {file.kind for file in found}


def load_paid(kept_dir: Path, kinds: frozenset[str], where: Mapping[str, str]) -> tuple[DocFile, ...]:
    """Return the kept files of ``kinds`` in stored order, skipping one that cannot be read (E-D055).

    ``where`` holds the log fields naming the caller's run.

    Only whole files count: a ``.part`` leftover and an empty file are never read. Neither
    ``perunio-paid`` nor the key folder is followed when it is a symlink.
    """
    found: list[DocFile] = []
    try:
        with _open_dir(kept_dir.parent) as root_fd, _open_dir(kept_dir.name, root_fd) as folder_fd:
            for kind in _KIND_ORDER:
                if kind not in kinds:
                    continue
                try:
                    content = _read_regular(kind, folder_fd)
                except OSError as err:
                    logger.warning(
                        "perunio: reading a kept paid file failed: %s",
                        type(err).__name__,
                        extra=where,
                    )
                    continue
                if content:
                    found.append(DocFile(kind, kind, content, hashlib.sha256(content).hexdigest()))
    except FileNotFoundError:
        return ()  # nothing kept yet
    except OSError as err:  # a symlink or a file in place of a kept folder
        logger.warning("perunio: opening the kept folder failed: %s", type(err).__name__, extra=where)
        return ()
    return tuple(found)


@contextlib.contextmanager
def _open_dir(path: str | Path, dir_fd: int | None = None) -> Iterator[int]:
    """Yield a descriptor of the folder ``path`` (relative to ``dir_fd`` when given); a symlink is refused."""
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=dir_fd)
    try:
        yield fd
    finally:
        os.close(fd)


def _read_regular(name: str, dir_fd: int) -> bytes:
    """Return the bytes of the regular file ``name`` in ``dir_fd``, or ``b""`` when there is none.

    A missing file, a symlink or a non-regular file gives ``b""``. The open never follows a symlink and
    never blocks on a pipe. A file over ``MAX_KEPT_BYTES`` raises ``OSError``, which the caller skips
    like any unreadable file.
    """
    try:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dir_fd)
    except (FileNotFoundError, NotADirectoryError):
        return b""
    except OSError as err:
        if err.errno == errno.ELOOP:  # a symlink in place of the kept file
            return b""
        raise
    with os.fdopen(fd, "rb") as handle:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            return b""
        content = handle.read(MAX_KEPT_BYTES + 1)
    if len(content) > MAX_KEPT_BYTES:
        raise OSError(errno.EFBIG, "kept paid file is over the size cap")
    return content


def keep_paid(kept_dir: Path, files: tuple[DocFile, ...], where: Mapping[str, str]) -> bool:
    """Keep every paid file of a known kind in ``kept_dir``; never raises ``OSError`` (R-S5, E-D055).

    Returns False when a file could not be kept.

    Each file goes to a unique ``.part`` file, is flushed and synced, then renamed, so a half-written
    file is never read. A failure is logged with its type and the fetch goes on with the files in memory.
    """
    keepable = [file for file in files if file.kind in FILE_KINDS and file.content]
    if not keepable:
        return True
    try:
        kept_dir.parent.mkdir(mode=DIRECTORY_MODE, parents=True, exist_ok=True)
        with _open_dir(kept_dir.parent) as root_fd:
            # mkdir's mode is cut by the umask, and an old folder keeps its own
            os.fchmod(root_fd, DIRECTORY_MODE)
            with contextlib.suppress(FileExistsError):
                os.mkdir(kept_dir.name, DIRECTORY_MODE, dir_fd=root_fd)
            with _open_dir(kept_dir.name, root_fd) as folder_fd:
                for file in keepable:
                    _write_atomically(folder_fd, file)
    except OSError as err:
        logger.error("perunio: keeping a paid file failed: %s", type(err).__name__, extra=where)
        return False
    return True


async def keep_paid_through_cancel(
    kept_dir: Path, files: tuple[DocFile, ...], where: Mapping[str, str]
) -> bool:
    """Run :func:`keep_paid` in a thread, and still keep the files when cancelled (R-S5, E-D055).

    A cancel, as at shutdown, drops a write no thread has started, so it is then made on the loop. A write
    already running is only repeated.
    """
    try:
        return await asyncio.to_thread(keep_paid, kept_dir, files, where)
    except asyncio.CancelledError:
        keep_paid(kept_dir, files, where)
        raise


def _write_atomically(folder_fd: int, file: DocFile) -> None:
    """Write ``file`` to the folder ``folder_fd`` as ``<kind>``, through a unique private ``.part`` file."""
    part = f"{file.kind}.{uuid.uuid4().hex}.part"
    try:
        fd = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, FILE_MODE, dir_fd=folder_fd)
        with os.fdopen(fd, "wb") as handle:
            handle.write(file.content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(part, file.kind, src_dir_fd=folder_fd, dst_dir_fd=folder_fd)
        os.fsync(folder_fd)  # so a kept file survives a power loss and is not paid for again
    except OSError:
        with contextlib.suppress(OSError):
            os.unlink(part, dir_fd=folder_fd)
        raise


def _log_delivered_despite(err: SunatPortError, out_dir: Path) -> None:
    """Warn that paid files go out despite ``err``: its type, and the kind of a block; nothing else."""
    detail = f" ({err.kind})" if isinstance(err, SunatBlocked) else ""
    logger.warning(
        "perunio: delivered paid files despite %s%s", type(err).__name__, detail, extra=_where(out_dir)
    )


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
    where = _where(stem.parent)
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
