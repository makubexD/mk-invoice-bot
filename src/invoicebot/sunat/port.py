"""The ERP's SUNAT doorway: types, errors and the ``SunatPort`` Protocol (R-S1).

It imports only the standard library, so any module may import it.

``invoicebot/sunat/token.py`` already has an unrelated ``SunatUnavailable`` (the
validez API's, caught by ``pipeline/validate.py``). Port code imports
``SunatUnavailable`` only from ``invoicebot.sunat.port``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import Literal, Protocol, get_args

FileKind = Literal["pdf", "xml", "cdr"]
FILE_KINDS: frozenset[str] = frozenset(get_args(FileKind))

_TIPOS = frozenset({"01", "03", "07", "08", "09"})
_RUC_LEN = 11
_SERIE_LEN = 4


class SunatPortError(Exception):
    """Base of every error the SunatPort raises.

    ``may_have_billed``: the provider may have charged for the request that failed.
    ``paid_files``: files already downloaded, and charged, earlier in the same call.
    """

    def __init__(
        self,
        message: str = "",
        *,
        may_have_billed: bool = False,
        paid_files: tuple[DocFile, ...] = (),
    ) -> None:
        """Keep the message and the billing facts."""
        super().__init__(message)
        self.may_have_billed = may_have_billed
        self.paid_files = paid_files


class SunatInvalid(SunatPortError):
    """The request is malformed."""


class SunatNotFound(SunatPortError):
    """SUNAT has no such document or taxpayer."""


class SunatNotDownloadable(SunatPortError):
    """The key may be right, but the provider cannot give the file (a guía, Perunio `NO_DESCARGABLE`).

    A sibling of ``SunatInvalid`` on purpose: never ask the person to correct the key (E-D057).
    """


class SunatDownloadsOff(SunatNotDownloadable):
    """No provider key is stored, so nothing was asked of the provider (E-D660)."""


class SunatUnavailable(SunatPortError):
    """SUNAT or its provider is down; retry later."""

    def __init__(
        self,
        retry_after: int | None = None,
        *,
        may_have_billed: bool = False,
        paid_files: tuple[DocFile, ...] = (),
    ) -> None:
        """Keep the optional retry delay in seconds."""
        detail = "" if retry_after is None else f" (retry after {retry_after}s)"
        super().__init__(f"SUNAT unavailable{detail}", may_have_billed=may_have_billed, paid_files=paid_files)
        self.retry_after = retry_after


#: Why the provider blocks us: quota spent, bad credentials or a changed response (R-S1).
BlockKind = Literal["quota", "auth", "changed"]


class SunatBlocked(SunatPortError):
    """The provider refuses us: quota spent, bad credentials or a changed page."""

    def __init__(
        self,
        kind: BlockKind,
        *,
        may_have_billed: bool = False,
        paid_files: tuple[DocFile, ...] = (),
    ) -> None:
        """Keep why the provider blocked us."""
        super().__init__(f"SUNAT blocked: {kind}", may_have_billed=may_have_billed, paid_files=paid_files)
        self.kind = kind


def is_ruc(text: str) -> bool:
    """Return whether ``text`` has a RUC's shape: 11 ASCII digits (the check digit is the library's job)."""
    return len(text) == _RUC_LEN and text.isascii() and text.isdigit()


def _check_key(ruc_emisor: str, tipo: str, serie: str, numero: int) -> str | None:
    """Return the name of the first wrong DocKey field, or None."""
    if not is_ruc(ruc_emisor):
        return "ruc_emisor"
    if tipo not in _TIPOS:
        return "tipo"
    if len(serie) != _SERIE_LEN or not (serie.isascii() and serie.isalnum()) or serie != serie.upper():
        return "serie"
    if numero < 1:
        return "numero"
    return None


@dataclass(frozen=True)
class DocKey:
    """Identifies one electronic document."""

    ruc_emisor: str
    tipo: str
    serie: str
    numero: int
    modo: Literal["recibido", "emitido"]

    def __post_init__(self) -> None:
        """Reject a malformed key; the RUC check digit is the library's job."""
        bad = _check_key(self.ruc_emisor, self.tipo, self.serie, self.numero)
        if bad is not None:
            raise SunatInvalid(f"invalid DocKey.{bad}")


@dataclass(frozen=True)
class DocFile:
    """One file of a fetched document."""

    kind: FileKind
    filename: str
    content: bytes = field(repr=False)
    sha256: str


@dataclass(frozen=True)
class Fetched:
    """The files fetched for one document."""

    key: DocKey
    files: tuple[DocFile, ...]
    provider: Literal["perunio", "sol"]
    fetched_at: datetime
    credits_left: int | None


@dataclass(frozen=True)
class Establishment:
    """One establishment of a taxpayer."""

    codigo: str
    tipo: str
    direccion: str
    ubigeo: str | None


@dataclass(frozen=True)
class Taxpayer:
    """A taxpayer as SUNAT's RUC register describes it."""

    ruc: str
    razon_social: str
    estado: str
    condicion: str
    direccion_fiscal: str
    establishments: tuple[Establishment, ...]
    source: str
    fetched_at: datetime


class SunatPort(Protocol):
    """What the ERP needs from SUNAT.

    Every expected failure is one of the errors above, and each carries ``may_have_billed``
    and ``paid_files``: ``SunatUnavailable`` means try again later (after ``retry_after``
    seconds when known), ``SunatBlocked`` means this provider will not answer until someone
    acts. Every call returns or fails within its deadline; a passed deadline is
    ``SunatUnavailable``. Any other exception is a bug and propagates.
    """

    async def fetch_document(self, key: DocKey, kinds: frozenset[str]) -> Fetched:
        """Fetch the asked file kinds of one document.

        Returns:
            A ``Fetched`` with one ``DocFile`` per kind asked; ``credits_left`` is None
            when the provider is not metered.

        A cancelled call stays a ``CancelledError`` and may carry ``paid_files``, a tuple of
        ``DocFile`` already charged, which the caller keeps before it re-raises.

        Raises:
            SunatInvalid: a kind outside ``FILE_KINDS``.
            SunatNotFound: the document, or one of the kinds asked, does not exist.
            SunatNotDownloadable: the provider cannot give the file; the key is not at fault.
            SunatUnavailable: the provider is down; retry later.
            SunatBlocked: the provider refuses (quota, auth or a changed page).
        """
        ...

    async def lookup_ruc(self, ruc: str, conn: object | None = None) -> Taxpayer:
        """Look a taxpayer up by RUC.

        ``conn`` is the caller's open database connection, opaque here so the port stays free of
        any driver; an implementation that reads the database uses it instead of borrowing another
        from the pool, and one that does not ignores it.

        Raises:
            SunatInvalid: ``ruc`` is not 11 digits (an implementation may also check
                the check digit).
            SunatNotFound: SUNAT has no such RUC.
            SunatUnavailable: the provider is down; retry later.
            SunatBlocked: the provider refuses (quota, auth or a changed page).
        """
        ...

    async def exchange_rate(self, day: date) -> Decimal:
        """Return SUNAT's USD selling rate in soles for ``day`` (R-Q15).

        The real adapter reads today's rate only.

        Raises:
            SunatUnavailable: no rate can be read.
        """
        ...


def doc_key_text(key: DocKey) -> str:
    """Return ``<ruc>-<tipo>-<serie>-<numero>`` with a plain integer number.

    ``modo`` is not part of it: a ``recibido`` and an ``emitido`` key for the same
    document share one text.
    """
    return f"{key.ruc_emisor}-{key.tipo}-{key.serie}-{key.numero}"
