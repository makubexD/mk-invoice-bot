"""The one module that imports ``mk_sunat``: a ``SunatPort`` and a ``Validator`` over it (R-S2, R-4.4).

It maps the port's types to the library's and the library's errors to the port's.
The library's ``timeout_seconds`` bounds the whole call, so no timeout is added
around it. A cancellation from outside keeps its type and carries ``paid_files``.
"""

import asyncio
import dataclasses
import logging
from collections.abc import Awaitable, Callable
from datetime import date
from decimal import Decimal
from typing import Any, Literal, TypedDict

import httpx
import mk_sunat
import psycopg
from psycopg import AsyncConnection
from pydantic import SecretStr

from invoicebot.extract.fields import Reading
from invoicebot.logging import error_where
from invoicebot.secrets import Secrets
from invoicebot.store import padron
from invoicebot.store.db import Pool
from invoicebot.store.invoices import CpStatus
from invoicebot.sunat.port import (
    FILE_KINDS,
    DocFile,
    DocKey,
    Fetched,
    SunatBlocked,
    SunatDownloadsOff,
    SunatInvalid,
    SunatNotDownloadable,
    SunatNotFound,
    SunatPortError,
    SunatUnavailable,
    Taxpayer,
)

logger = logging.getLogger(__name__)


class _Billing(TypedDict):
    """The billing keyword arguments every port error takes."""

    may_have_billed: bool
    paid_files: tuple[DocFile, ...]


#: The adapter name its ``Secrets`` view is scoped to.
ADAPTER = "perunio"
#: The secrets this adapter declares.
PERUNIO_KEY = "perunio_api_key"
SECRETS = frozenset({PERUNIO_KEY})

#: The same pair for the apiperu check (R-4.4).
APIPERU_ADAPTER = "apiperu"
APIPERU_KEY = "apiperu_token"
APIPERU_SECRETS = frozenset({APIPERU_KEY})
#: The codes apiperu passes on that mean SUNAT's ``estadoCp`` (D244); any other is no answer.
_ESTADO_CP_CODES = frozenset({"0", "1", "2", "3", "4"})


def _port_file(file: mk_sunat.DocFile) -> DocFile:
    """Return the port's ``DocFile`` for the library's."""
    return DocFile(kind=file.kind.value, filename=file.filename, content=file.content, sha256=file.sha256)


def _paid_files(err: BaseException) -> tuple[DocFile, ...]:
    """Return the port files of what the library had paid for when ``err`` escaped it."""
    return tuple(_port_file(f) for f in getattr(err, "paid_files", ()))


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


def _port_error(err: mk_sunat.SunatError) -> SunatPortError:
    """Return the port error for a library error; one the table lacks is a blocked ``changed`` source.

    A raw library error would escape the fetcher's ``SunatPortError`` catch, and the job queue would
    retry and pay again (R-S5).
    """
    for lib_type, build in _ERRORS:
        if isinstance(err, lib_type):
            return build(err)
    logger.error("sunat: unmapped library error: %s", type(err).__name__)
    return SunatBlocked("changed", **_billing(err))


def _log_fetch_error(err: mk_sunat.SunatError) -> None:
    """Warn of a failed download: the error's type, the library's own message and whether it may have billed.

    The message names the HTTP status and code or the httpx error's type, never the key or the URL
    (``perunio._error_for`` and its request handler build it so).
    """
    logger.warning(
        "sunat: download failed: %s: %s (may_have_billed=%s)", type(err).__name__, err, err.may_have_billed
    )


class _PadronNotLoaded(Exception):
    """The RUC file was never loaded, so the padrón cannot answer."""


class PadronTables:
    """The padrón tables as a ``mk_sunat.PadronSource`` (R-S16).

    Reads on ``conn`` when given, else each lookup borrows its own pool connection.
    ``locales`` is always empty: the anexo file is not loaded, since nothing reads it (E-D059).
    """

    def __init__(self, pool: Pool, conn: AsyncConnection[Any] | None = None) -> None:
        """Keep the pool the lookups borrow from, and the caller's connection to read on instead."""
        self._pool = pool
        self._conn = conn

    async def buscar(self, ruc: str) -> mk_sunat.PadronMatch | None:
        """Return the padrón row of ``ruc`` with its load time, or None when it has none."""
        if self._conn is not None:
            # a savepoint: a failed read must not abort the caller's transaction, which goes on to write
            async with self._conn.transaction():
                return await self._match(self._conn, ruc)
        async with self._pool.connection() as conn:
            return await self._match(conn, ruc)

    async def _match(self, conn: AsyncConnection[Any], ruc: str) -> mk_sunat.PadronMatch | None:
        """Read the padrón row of ``ruc`` on ``conn``."""
        loaded = await padron.loaded_at(conn)
        if loaded is None:
            raise _PadronNotLoaded
        found = await padron.entry(conn, ruc)
        if found is None:
            return None
        return mk_sunat.PadronMatch(
            contribuyente=mk_sunat.Contribuyente(
                ruc=found.row.ruc,
                razon_social=found.row.razon_social,
                estado=found.row.estado,
                condicion=found.row.condicion,
                **dataclasses.asdict(found.address),
            ),
            locales=(),
            descargado_at=loaded,
        )


#: Why apiperu refuses every check until someone acts (BR-O12).
ApiperuRefusal = Literal["quota", "auth"]

#: The library errors that mean every later check is refused too, with BR-O12's reason for each.
_REFUSALS: tuple[tuple[type[mk_sunat.SunatError], ApiperuRefusal], ...] = (
    (mk_sunat.QuotaExhausted, "quota"),
    (mk_sunat.AuthFailed, "auth"),
)


class ApiperuValidator:
    """A ``Validator`` that asks apiperu through ``mk_sunat`` (R-4.4)."""

    def __init__(
        self,
        secrets: Secrets,
        timeout_seconds: float,
        on_refused: Callable[[ApiperuRefusal], Awaitable[None]],
        client: httpx.AsyncClient | None = None,
    ) -> None:
        """Read the apiperu token at once.

        ``on_refused`` hears why apiperu refuses the call (BR-O12).
        """
        self._on_refused = on_refused
        self._cfg = mk_sunat.SunatConfig(
            providers=("perunio",),
            sol_enabled=False,
            apiperu_token=SecretStr(secrets.get(APIPERU_KEY)),
            timeout_seconds=timeout_seconds,
        )
        self._client = client

    async def check(self, reading: Reading) -> CpStatus | None:
        """Ask once about ``reading``; ``None``, with no request, when it cannot make one."""
        request = _validation_request(reading)
        if request is None:
            return None
        ruc, tipo, serie, numero, issued, total = request
        try:
            # ``modo`` is not sent; every receipt checked is one the company received
            key = mk_sunat.DocKey(ruc_emisor=ruc, tipo=tipo, serie=serie, numero=numero, modo="recibido")
            answer = await mk_sunat.validate_document(
                self._cfg, key, issue_date=issued, total=total, client=self._client
            )
        except mk_sunat.SunatError as err:
            logger.warning("sunat: apiperu gave no answer: %s", type(err).__name__)
            await self._report(err)
            return None
        except Exception as err:  # never let the queue retry this and pay again
            logger.error("sunat: unexpected apiperu failure: %s at %s", type(err).__name__, error_where(err))
            return None
        if answer.codigo not in _ESTADO_CP_CODES:
            logger.warning("sunat: apiperu answered an unknown code %s", answer.codigo)
            return None
        logger.info("sunat: apiperu answered code %s", answer.codigo)
        return CpStatus(estado_cp=int(answer.codigo), estado_ruc=None, cond_domi_ruc=None)

    async def _report(self, err: mk_sunat.SunatError) -> None:
        """Pass on a refusal that stops every later check too (BR-O12)."""
        reason = next((name for kind, name in _REFUSALS if isinstance(err, kind)), None)
        if reason is None:
            return
        try:
            await self._on_refused(reason)
        except Exception as failure:  # as above: a retry would call apiperu again
            logger.error(
                "sunat: apiperu alert failed: %s at %s", type(failure).__name__, error_where(failure)
            )


def _validation_request(reading: Reading) -> tuple[str, str, str, int, date, Decimal] | None:
    """Return the issuer, type, series, number, date and total to ask about, or ``None`` if one is missing."""
    ruc, tipo, serie = (reading.value(name) for name in ("ruc_emisor", "tipo", "serie"))
    numero = reading.value("numero")
    issued, total = reading.fecha(), reading.amount("total")
    if ruc is None or tipo is None or serie is None or numero is None:
        return None
    if issued is None or total is None or not (numero.isascii() and numero.isdigit()):
        return None
    return ruc, tipo, serie, int(numero), issued, total


class MkSunatPort:
    """A ``SunatPort`` that downloads through Perunio and reads SUNAT's public rate file with ``mk_sunat``."""

    def __init__(
        self,
        secrets: Secrets | None,
        timeout_seconds: float,
        lookup_timeout_seconds: float,
        pool: Pool,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        """Read the Perunio key at once; without one only the lookups work (E-D660)."""
        key = "" if secrets is None or secrets.missing else secrets.get(PERUNIO_KEY)
        self._lookup_cfg = mk_sunat.SunatConfig(
            providers=("perunio",), sol_enabled=False, timeout_seconds=lookup_timeout_seconds
        )
        self._fetch_cfg = (
            self._lookup_cfg.model_copy(
                update={"perunio_api_key": SecretStr(key), "timeout_seconds": timeout_seconds}
            )
            if key
            else None
        )
        self._pool = pool
        self._client = client

    async def fetch_document(self, key: DocKey, kinds: frozenset[str]) -> Fetched:
        """Fetch the asked file kinds of one document (R-S2); without a key, refuse unasked (E-D660)."""
        if self._fetch_cfg is None:
            raise SunatDownloadsOff("no Perunio key")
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
        except asyncio.CancelledError as err:
            # the same cancellation goes on, with the paid files as port types
            vars(err)["paid_files"] = _paid_files(err)
            raise
        except mk_sunat.SunatError as err:
            _log_fetch_error(err)
            raise _port_error(err) from None
        except Exception as err:
            logger.error("sunat: unexpected library failure: %s at %s", type(err).__name__, error_where(err))
            # v0.2.1 attaches the files already paid for to whatever escapes it
            raise SunatBlocked("changed", may_have_billed=True, paid_files=_paid_files(err)) from None
        return Fetched(
            key=key,
            files=tuple(_port_file(f) for f in fetched.files),
            provider=fetched.provider,
            fetched_at=fetched.fetched_at,
            credits_left=fetched.credits_left,
        )

    async def lookup_ruc(self, ruc: str, conn: object | None = None) -> Taxpayer:
        """Look a taxpayer up in the padrón tables, within the lookup deadline (R-S1, R-S2).

        With ``conn`` the read runs on the caller's connection, so a chat lookup holds one connection.

        Raises:
            TypeError: ``conn`` is given but is not a psycopg async connection.
        """
        if conn is not None and not isinstance(conn, AsyncConnection):
            raise TypeError("conn must be a psycopg AsyncConnection")
        try:
            found = await mk_sunat.lookup_ruc(self._lookup_cfg, ruc, source=PadronTables(self._pool, conn))
        except _PadronNotLoaded:
            raise SunatUnavailable(None) from None
        except mk_sunat.SunatError as err:
            raise _port_error(err) from None
        except (ValueError, psycopg.Error) as err:
            # a bad stored load time, or a lookup waiting on the table swap: one lookup fails, no more
            logger.error("sunat: padrón lookup failed: %s", type(err).__name__)
            raise SunatUnavailable(None) from None
        return Taxpayer(
            ruc=found.ruc,
            razon_social=found.razon_social,
            estado=found.estado,
            condicion=found.condicion,
            direccion_fiscal=found.direccion_fiscal,
            establishments=(),
            source=found.source,
            fetched_at=found.fetched_at,
        )

    async def exchange_rate(self, day: date) -> Decimal:
        """Return SUNAT's USD selling rate for ``day``, which can only be today's (R-Q15, E-D725).

        The library reads SUNAT's public file and refuses a ``day`` the file does not list, so a past
        day costs one read and gives no rate.

        Raises:
            SunatUnavailable: the file can't be read (within ``lookup_timeout_seconds``, which bounds
                this fetch too) or doesn't list ``day``.
        """
        try:
            found = await mk_sunat.exchange_rate(self._lookup_cfg, day, client=self._client)
        except mk_sunat.NotFound as err:  # expected: a past day, or today before SUNAT lists it
            logger.info("sunat: no exchange rate listed: %s", type(err).__name__)
            raise SunatUnavailable(None) from None
        except mk_sunat.SunatError as err:
            logger.warning("sunat: no exchange rate: %s", type(err).__name__)
            raise SunatUnavailable(None) from None
        except Exception as err:  # a failure outside the library's own errors still means "no rate"
            logger.error("sunat: unexpected rate failure: %s at %s", type(err).__name__, error_where(err))
            raise SunatUnavailable(None) from None
        return found.venta
