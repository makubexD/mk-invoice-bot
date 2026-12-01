"""The one module that imports ``mk_sunat``: a ``SunatPort`` over the library (R-S2).

It maps the port's types to the library's and the library's errors to the port's.
The library's ``timeout_seconds`` bounds the whole call, so no timeout is added
around it: a cancelled call would lose ``paid_files``.
"""

from collections.abc import Callable
from typing import Literal, TypedDict

import httpx
import mk_sunat
from pydantic import SecretStr

from invoicebot.secrets import Secrets
from invoicebot.sunat.port import (
    FILE_KINDS,
    DocFile,
    DocKey,
    Fetched,
    SunatBlocked,
    SunatInvalid,
    SunatNotDownloadable,
    SunatNotFound,
    SunatPortError,
    SunatUnavailable,
)


class _Billing(TypedDict):
    """The billing keyword arguments every port error takes."""

    may_have_billed: bool
    paid_files: tuple[DocFile, ...]


#: The adapter name its ``Secrets`` view is scoped to.
ADAPTER = "perunio"
#: The secrets this adapter declares.
SECRETS = frozenset({"perunio_api_key"})


def _port_file(file: mk_sunat.DocFile) -> DocFile:
    """Return the port's ``DocFile`` for the library's."""
    return DocFile(kind=file.kind.value, filename=file.filename, content=file.content, sha256=file.sha256)


def _billing(err: mk_sunat.SunatError) -> _Billing:
    """Return the keyword arguments carrying a library error's billing facts."""
    return {
        "may_have_billed": err.may_have_billed,
        "paid_files": tuple(_port_file(f) for f in err.paid_files),
    }


def _blocked(kind: Literal["quota", "auth", "changed"]) -> Callable[[mk_sunat.SunatError], SunatPortError]:
    """Return a builder of ``SunatBlocked`` of ``kind``."""
    return lambda err: SunatBlocked(kind, **_billing(err))


def _unavailable(err: mk_sunat.SunatError) -> SunatPortError:
    """Return ``SunatUnavailable`` with the library error's retry delay."""
    retry_after = err.retry_after if isinstance(err, mk_sunat.ProviderUnavailable) else None
    return SunatUnavailable(retry_after, **_billing(err))


#: The library errors in the order tried; ``NotDownloadable`` is an ``InvalidKey``, so it is first.
_ERRORS: tuple[tuple[type[mk_sunat.SunatError], Callable[[mk_sunat.SunatError], SunatPortError]], ...] = (
    (mk_sunat.NotDownloadable, lambda err: SunatNotDownloadable(str(err), **_billing(err))),
    (mk_sunat.InvalidKey, lambda err: SunatInvalid(str(err), **_billing(err))),
    (mk_sunat.InvalidRuc, lambda err: SunatInvalid(str(err), **_billing(err))),
    (mk_sunat.NotFound, lambda err: SunatNotFound(str(err), **_billing(err))),
    (mk_sunat.ProviderUnavailable, _unavailable),
    (mk_sunat.QuotaExhausted, _blocked("quota")),
    (mk_sunat.AuthFailed, _blocked("auth")),
    (mk_sunat.SourceChanged, _blocked("changed")),
)


def _port_error(err: mk_sunat.SunatError) -> SunatPortError | None:
    """Return the port error for a library error, or None when the library error is a bug."""
    for lib_type, build in _ERRORS:
        if isinstance(err, lib_type):
            return build(err)
    return None


class MkSunatPort:
    """A ``SunatPort`` that downloads through Perunio with ``mk_sunat``."""

    def __init__(
        self, secrets: Secrets, timeout_seconds: float, client: httpx.AsyncClient | None = None
    ) -> None:
        """Read the Perunio key at once, so a missing one fails at startup."""
        key = secrets.get("perunio_api_key")
        self._fetch_cfg = mk_sunat.SunatConfig(
            providers=("perunio",),
            sol_enabled=False,
            perunio_api_key=SecretStr(key),
            timeout_seconds=timeout_seconds,
        )
        self._client = client

    async def fetch_document(self, key: DocKey, kinds: frozenset[str]) -> Fetched:
        """Fetch the asked file kinds of one document (R-S2)."""
        if not kinds or not kinds <= FILE_KINDS:
            raise SunatInvalid("kinds must be a non-empty set of pdf, xml or cdr")
        try:
            lib_key = mk_sunat.DocKey(
                ruc_emisor=key.ruc_emisor, tipo=key.tipo, serie=key.serie, numero=key.numero, modo=key.modo
            )
            fetched = await mk_sunat.fetch_document(
                self._fetch_cfg,
                lib_key,
                frozenset(mk_sunat.FileKind(kind) for kind in kinds),
                client=self._client,
            )
        except mk_sunat.SunatError as err:
            mapped = _port_error(err)
            if mapped is None:
                raise
            raise mapped from None
        return Fetched(
            key=key,
            files=tuple(_port_file(f) for f in fetched.files),
            provider=fetched.provider,
            fetched_at=fetched.fetched_at,
            credits_left=fetched.credits_left,
        )
