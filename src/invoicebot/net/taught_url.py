"""Validation of a portal link a sender teaches in chat (R-11.4).

The URL and address checks are the request guard's in :mod:`invoicebot.net.guard`; this module
adds only the taught-link limits: at most 300 visible ASCII characters, the default port, no fragment
and a plain host that is neither an IP literal, punycode nor SUNAT's or a look-alike of it (D227). A
link that passes is returned without the portal's session address (D193).
"""

from __future__ import annotations

import ipaddress
import re
import unicodedata
from enum import StrEnum
from urllib.parse import urlsplit, urlunsplit

from invoicebot.extract.fields import is_printed_host
from invoicebot.net.guard import GuardReason, Resolver, check_url, resolve_and_check
from invoicebot.sunat_origins import looks_like_sunat_host

#: Longest a taught link may be, in characters (R-11.4).
MAX_TAUGHT_URL_CHARS = 300
#: The BR-F02 answer that says the sender does not know the portal, after normalization.
DONT_KNOW_FORMS = frozenset({"nose"})
#: Visible ASCII only: ``urlsplit`` drops tabs and newlines, so the host checked could differ from
#: the host shown (D191).
_URL_CHARS_PATTERN = re.compile(r"[!-~]+")
#: A whole ASP.NET cookieless session segment, such as ``(S(abc123))`` (D193).
_SESSION_SEGMENT_PATTERN = re.compile(r"\([A-Za-z]\([^/()]*\)\)")
#: A ``;jsessionid=...`` suffix of one path segment, in any case (D193).
_JSESSIONID_PATTERN = re.compile(r";jsessionid=[^/]*", re.IGNORECASE)


class TaughtUrlReason(StrEnum):
    """Why a taught link was refused, beyond the request guard's own reason codes."""

    TOO_LONG = "too_long"
    IP_LITERAL = "ip_literal"
    FRAGMENT = "fragment"
    BAD_CHARS = "bad_chars"
    BAD_HOST = "bad_host"
    SUNAT = "sunat"


class TaughtUrlError(ValueError):
    """A taught link was refused; ``reason`` says why."""

    def __init__(self, reason: GuardReason | TaughtUrlReason) -> None:
        super().__init__(str(reason))
        self.reason = reason


def is_dont_know(text: str) -> bool:
    """Return whether ``text`` answers BR-F02 with "don't know" (R-11.4).

    Accepts "no sé", "no se" and "nose" in any case and spacing.
    """
    decomposed = unicodedata.normalize("NFD", text.casefold())
    without_accents = "".join(char for char in decomposed if not unicodedata.combining(char))
    return "".join(without_accents.split()) in DONT_KNOW_FORMS


def looks_like_url(text: str) -> bool:
    """Return whether ``text`` is one token whose scheme is ``https`` or ``http`` (R-11.4).

    A ticket often prints ``http``; :func:`https_form` upgrades it before the guard sees it,
    so the bot itself never opens an ``http`` link. Shape only: no DNS, length or host checks.
    :func:`check_taught_url` performs those later and its refusal repeats BR-F02.
    """
    stripped = text.strip()
    if not stripped or any(char.isspace() for char in stripped):
        return False
    try:
        return urlsplit(stripped).scheme.lower() in {"https", "http"}
    except ValueError:
        return False


def https_form(text: str) -> str:
    """Return ``text`` with an ``http`` scheme replaced by ``https``; any other text unchanged (R-11.4)."""
    stripped = text.strip()
    if stripped[:7].lower() == "http://":
        return "https://" + stripped[7:]
    return stripped


def without_session(url: str) -> str:
    """Return ``url`` without the portal's session address in its path (D193).

    ASP.NET puts a cookieless session in whole path segments, such as ``(S(abc123))``,
    and some portals append ``;jsessionid=...`` to one segment. Both change on every
    visit, so they must be neither stored nor probed. The rest of the path, the query
    and the fragment stay; a path whose segments were all dropped becomes ``/``.
    """
    parts = urlsplit(url)
    path = _without_session_path(parts.path)
    if path == parts.path:
        return url
    return urlunsplit((parts.scheme, parts.netloc, path, parts.query, parts.fragment))


def _without_session_path(path: str) -> str:
    """Return ``path`` without session segments and ``;jsessionid=`` suffixes (D193)."""
    kept: list[str] = []
    for segment in path.split("/"):
        if _SESSION_SEGMENT_PATTERN.fullmatch(segment) is not None:
            continue
        kept.append(_JSESSIONID_PATTERN.sub("", segment))
    cleaned = "/".join(kept)
    if not cleaned and path:
        return "/"
    return cleaned


def taught_url_refusal(url: str) -> GuardReason | TaughtUrlReason | None:
    """Return why ``url`` may not be offered or taught, or None; nothing is resolved (R-11.4, D191)."""
    if len(url) > MAX_TAUGHT_URL_CHARS:
        return TaughtUrlReason.TOO_LONG
    if _URL_CHARS_PATTERN.fullmatch(url) is None:
        return TaughtUrlReason.BAD_CHARS
    refusal = check_url(url, frozenset())
    if refusal is not None:
        return refusal
    parts = urlsplit(url)
    if parts.fragment:
        return TaughtUrlReason.FRAGMENT
    return _host_refusal(parts.hostname or "")


def _host_refusal(host: str) -> TaughtUrlReason | None:
    """Return why a link to ``host`` is refused, or None (R-11.4, D191); ``check_url`` checked its port."""
    if _is_ip_literal(host):
        return TaughtUrlReason.IP_LITERAL
    if not is_printed_host(host):
        return TaughtUrlReason.BAD_HOST
    return TaughtUrlReason.SUNAT if looks_like_sunat_host(host) else None


async def check_taught_url(text: str, resolver: Resolver) -> str:
    """Return the cleaned link ``text`` teaches, or raise :class:`TaughtUrlError` (R-11.4).

    The link must pass :func:`taught_url_refusal` and its host must resolve only to
    addresses the request guard allows. The returned link loses its session address
    (D193), so teaching it again compares equal to the one already stored.
    """
    url = text.strip()
    refusal = taught_url_refusal(url)
    if refusal is not None:
        raise TaughtUrlError(refusal)
    _, unsafe = await resolve_and_check(urlsplit(url).hostname or "", resolver)
    if unsafe is not None:
        raise TaughtUrlError(unsafe)
    return without_session(url)


def _is_ip_literal(host: str) -> bool:
    """Return whether ``host`` is an IPv4 or IPv6 literal, brackets already stripped."""
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return False
    return True
