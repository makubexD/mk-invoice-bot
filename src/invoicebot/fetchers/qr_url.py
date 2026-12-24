"""Decide which QR document URLs the bot may request, and fetch them (R-5.2, R-5.6, R-5.10).

A scanned QR code points at a document on SUNAT or on a configured portal. Only
``https`` URLs on those hosts are fetched; everything else is refused before a
request is made. :class:`QrUrlFetcher` follows redirects one checked hop at a time
and writes the invoice's files by kind. :func:`download` is that guarded download,
shared with the fetcher that follows a receipt's own link (D254).
"""

from __future__ import annotations

import asyncio
import logging
import zlib
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal
from urllib.parse import urljoin, urlsplit

import httpx

from invoicebot.config.models import MediaMaxBytes, StoreDirectory
from invoicebot.fetchers.base import (
    ASCII_WHITESPACE,
    UTF8_BOM,
    FetchedFile,
    FetchInvoice,
    FetchReason,
    FetchResult,
    is_pdf,
)
from invoicebot.fetchers.portal import sha256_hex, xml_reason
from invoicebot.net.guard import HTTPS_PORT, GuardReason
from invoicebot.net.http import GuardBlocked
from invoicebot.sunat_origins import is_sunat_host

logger = logging.getLogger(__name__)

#: The name this fetcher uses in a flow's ``fetchers`` list (R-5.2).
QR_URL_FETCHER = "qr_url"
#: Redirect hops followed before the URL counts as a loop and is refused (R-5.10).
MAX_REDIRECTS = 3
#: The first bytes that make a ``<`` document an HTML page rather than an XML (R-5.4).
_HTML_PREFIXES = (b"<!doctype html", b"<html")
_IDENTITY_ENCODING = "identity"
#: Sent with every download: the body's bytes on the wire are the bytes kept.
_IDENTITY = {"Accept-Encoding": _IDENTITY_ENCODING}
#: zlib's window setting that reads a gzip header and trailer.
_GZIP_WBITS = 31

_DocumentKind = Literal["pdf", "xml", "html"]

#: The result of a download that ran into its read or overall deadline (R-5.1).
_TIMEOUT_RESULT = FetchResult(FetchReason.TIMEOUT, (), None)


def allowed_hosts(directory: StoreDirectory) -> frozenset[str]:
    """Return the lowercased hosts of every portal that has a URL (R-5.2)."""
    hosts: set[str] = set()
    for portal in directory.portals.values():
        if portal.url is None:
            continue
        host = urlsplit(portal.url).hostname
        if host is not None:
            hosts.add(host.lower())
    return frozenset(hosts)


def https_host(url: str) -> str | None:
    """Return the lower-case host of a plain https URL, else None (R-5.10).

    Plain means the default port and no user name or password.
    """
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return None
    if parts.scheme != "https" or port not in (None, HTTPS_PORT):
        return None
    if parts.username is not None or parts.password is not None:
        return None
    host = parts.hostname
    return None if host is None else host.lower()


def is_allowed(url: str, hosts: frozenset[str]) -> bool:
    """Return whether ``url`` is an https URL on SUNAT or an allowed host (R-5.2, R-5.10)."""
    host = https_host(url)
    return host is not None and (is_sunat_host(host) or host in hosts)


@dataclass(frozen=True)
class Reply:
    """One HTTP hop: its status, its redirect target and, for a 200, its body."""

    status: int
    location: str | None
    body: bytes


class TooManyRedirects(Exception):
    """The redirect chain is longer than ``MAX_REDIRECTS`` (R-5.10)."""


class BodyTooLarge(Exception):
    """The body outgrew the download's cap, on the wire or decoded (R-5.6)."""


class UnreadableBody(Exception):
    """The answer's body has an encoding the download does not read."""


async def download(http: httpx.AsyncClient, url: str, allowed: Callable[[str], bool], cap: int) -> Reply:
    """Return the final hop of ``url``, following at most ``MAX_REDIRECTS`` redirects (R-5.10).

    Every hop must pass ``allowed`` before it is requested, and a 200's body is
    read under ``cap`` bytes (R-5.6).

    Raises:
        GuardBlocked: a hop is not allowed or is no URL.
        TooManyRedirects: the chain is longer than ``MAX_REDIRECTS``.
        BodyTooLarge: the body is over ``cap``.
        UnreadableBody: the body's encoding is not read.
        httpx.HTTPError: the request failed.
    """
    current = url
    redirects = 0
    while True:
        if not allowed(current):
            raise GuardBlocked(GuardReason.BAD_URL)
        reply = await _send(http, current, cap)
        if not _is_redirect(reply.status) or reply.location is None:
            return reply
        if redirects >= MAX_REDIRECTS:
            raise TooManyRedirects
        try:
            current = urljoin(current, reply.location)
        except ValueError as err:
            raise GuardBlocked(GuardReason.BAD_URL) from err
        redirects += 1


async def _send(http: httpx.AsyncClient, url: str, cap: int) -> Reply:
    """Make one un-followed GET, reading a 200's body under ``cap`` (R-5.6)."""
    try:
        # identity: a compressed body is small on the wire and large in memory.
        async with http.stream("GET", url, follow_redirects=False, headers=_IDENTITY) as response:
            if response.status_code != httpx.codes.OK:
                return Reply(response.status_code, response.headers.get("location"), b"")
            raw = await _read_raw(response, cap)
            return Reply(
                response.status_code, None, _decoded(raw, response.headers.get("content-encoding"), cap)
            )
    except httpx.InvalidURL as err:
        raise GuardBlocked(GuardReason.BAD_URL) from err


async def _read_raw(response: httpx.Response, cap: int) -> bytes:
    """Read the body as sent, refusing it once its bytes on the wire pass ``cap`` (R-5.6)."""
    chunks: list[bytes] = []
    total = 0
    async for chunk in response.aiter_raw():
        total += len(chunk)
        if total > cap:
            raise BodyTooLarge
        chunks.append(chunk)
    return b"".join(chunks)


def _decoded(raw: bytes, content_encoding: str | None, cap: int) -> bytes:
    """Return the body behind its ``Content-Encoding``, never more than ``cap`` bytes (R-5.6).

    A server may compress although identity was asked for. One gzip layer is
    decoded under the cap; any other encoding is not read.
    """
    encoding = (content_encoding or _IDENTITY_ENCODING).strip().lower()
    if encoding == _IDENTITY_ENCODING:
        return raw
    if encoding != "gzip":
        raise UnreadableBody
    decoder = zlib.decompressobj(wbits=_GZIP_WBITS)
    try:
        body = decoder.decompress(raw, cap + 1)
    except zlib.error as err:
        raise UnreadableBody from err
    if len(body) > cap or decoder.unconsumed_tail:
        raise BodyTooLarge
    if not decoder.eof:
        raise UnreadableBody
    return body


class QrUrlFetcher:
    """Fetch an invoice's files from the URL its QR code carried (R-5.2, R-5.6)."""

    def __init__(
        self,
        http: httpx.AsyncClient,
        hosts: frozenset[str],
        max_bytes: MediaMaxBytes,
        timeout_s: float,
    ) -> None:
        """Keep the client, the allowed hosts, the body caps and the fetch deadline (R-5.1)."""
        self._http = http
        self._hosts = hosts
        self._max_bytes = max_bytes
        self._timeout_s = timeout_s

    async def fetch(self, invoice: FetchInvoice, out_dir: Path) -> FetchResult:
        """Fetch ``invoice``'s document from its QR URL and report why (R-5.1, R-5.2, R-5.6)."""
        url = invoice.document_url
        if url is None:
            return FetchResult(FetchReason.NO_URL, (), None)
        try:
            async with asyncio.timeout(self._timeout_s):
                reply = await download(
                    self._http,
                    url,
                    lambda each: is_allowed(each, self._hosts),
                    max(self._max_bytes.pdf, self._max_bytes.xml),
                )
        except (GuardBlocked, TooManyRedirects) as err:
            logger.warning("qr url fetch blocked", extra={"error": type(err).__name__})
            return FetchResult(FetchReason.GUARD_BLOCKED, (), None)
        except (TimeoutError, httpx.TimeoutException) as err:
            logger.warning("qr url fetch timed out", extra={"error": type(err).__name__})
            return _TIMEOUT_RESULT
        except (httpx.HTTPError, BodyTooLarge, UnreadableBody) as err:
            logger.warning("qr url fetch failed", extra={"error": type(err).__name__})
            return FetchResult(FetchReason.TECHNICAL, (), None)
        if reply.status != httpx.codes.OK:
            logger.warning("qr url fetch failed", extra={"status": reply.status})
            return FetchResult(FetchReason.TECHNICAL, (), None)
        return _store(reply.body, out_dir, invoice, self._max_bytes)


def _is_redirect(status: int) -> bool:
    """Return whether ``status`` is a redirect the fetcher follows (R-5.10)."""
    return 300 <= status < 400


def classify(data: bytes) -> _DocumentKind | None:
    """Return what the body is, judged by its first bytes (R-5.6)."""
    if is_pdf(data):
        return "pdf"
    body = data.removeprefix(UTF8_BOM).lstrip(ASCII_WHITESPACE)
    if body.startswith(b"<"):
        # HTML pages are a not-found answer (R-5.4).
        if body[:64].lower().startswith(_HTML_PREFIXES):
            return "html"
        return "xml"
    return None


def _store(data: bytes, out_dir: Path, invoice: FetchInvoice, max_bytes: MediaMaxBytes) -> FetchResult:
    """Write the body under its kind and return it, or why it is unusable (R-5.6)."""
    kind = classify(data)
    if kind is None or kind == "html":
        return FetchResult(FetchReason.NOT_FOUND, (), None)
    cap = max_bytes.pdf if kind == "pdf" else max_bytes.xml
    if len(data) > cap:
        return FetchResult(FetchReason.TECHNICAL, (), None)
    path = out_dir / f"{kind}.{kind}"
    path.write_bytes(data)
    digest = sha256_hex(path)
    if kind == "xml":
        reason = xml_reason(path, invoice)
        if reason is not None:
            path.unlink(missing_ok=True)
            return FetchResult(reason, (), None)
    return FetchResult(FetchReason.OK, (FetchedFile(kind, path, len(data), digest),), None)
