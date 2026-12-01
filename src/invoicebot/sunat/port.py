"""The ERP's SUNAT doorway: types, errors and the ``SunatPort`` Protocol (R-S1).

It imports only the standard library, so any module may import it.

``invoicebot/sunat/token.py`` already has an unrelated ``SunatUnavailable`` (the
validez API's, caught by ``pipeline/validate.py``). Port code imports
``SunatUnavailable`` only from ``invoicebot.sunat.port``.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Literal, Protocol, get_args

FileKind = Literal["pdf", "xml", "cdr"]
FILE_KINDS: frozenset[str] = frozenset(get_args(FileKind))

_TIPOS = frozenset({"01", "03", "07", "08", "09"})
_RUC_LEN = 11
_SERIE_LEN = 4


class SunatPortError(Exception):
    """Base of every error the SunatPort raises."""


class SunatInvalid(SunatPortError):
    """The request is malformed."""


class SunatNotFound(SunatPortError):
    """SUNAT has no such document or taxpayer."""


class SunatUnavailable(SunatPortError):
    """SUNAT or its provider is down; retry later."""

    def __init__(self, retry_after: int | None = None) -> None:
        """Keep the optional retry delay in seconds."""
        detail = "" if retry_after is None else f" (retry after {retry_after}s)"
        super().__init__(f"SUNAT unavailable{detail}")
        self.retry_after = retry_after


class SunatBlocked(SunatPortError):
    """The provider refuses us: quota spent, bad credentials or a changed page."""

    def __init__(self, kind: Literal["quota", "auth", "changed"]) -> None:
        """Keep why the provider blocked us."""
        super().__init__(f"SUNAT blocked: {kind}")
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
    content: bytes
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

    Every expected failure is one of the errors above: ``SunatUnavailable`` means try
    again later (after ``retry_after`` seconds when known), ``SunatBlocked`` means this
    provider will not answer until someone acts. Any other exception is a bug and
    propagates.
    """

    async def fetch_document(self, key: DocKey, kinds: frozenset[str]) -> Fetched:
        """Fetch the asked file kinds of one document.

        Returns:
            A ``Fetched`` with one ``DocFile`` per kind asked; ``credits_left`` is None
            when the provider is not metered.

        Raises:
            SunatInvalid: a kind outside ``FILE_KINDS``.
            SunatNotFound: the document, or one of the kinds asked, does not exist.
            SunatUnavailable: the provider is down; retry later.
            SunatBlocked: the provider refuses (quota, auth or a changed page).
        """
        ...

    async def lookup_ruc(self, ruc: str) -> Taxpayer:
        """Look a taxpayer up by RUC.

        Raises:
            SunatInvalid: ``ruc`` is not 11 digits (an implementation may also check
                the check digit).
            SunatNotFound: SUNAT has no such RUC.
            SunatUnavailable: the provider is down; retry later.
            SunatBlocked: the provider refuses (quota, auth or a changed page).
        """
        ...


def doc_key_text(key: DocKey) -> str:
    """Return ``<ruc>-<tipo>-<serie>-<numero>`` with a plain integer number.

    ``modo`` is not part of it: a ``recibido`` and an ``emitido`` key for the same
    document share one text.
    """
    return f"{key.ruc_emisor}-{key.tipo}-{key.serie}-{key.numero}"
