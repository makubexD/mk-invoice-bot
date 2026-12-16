"""Outbound request checks and the operating system's resolver (R-5.10).

The URL and address checks take a URL or a resolver answer and return a reason code, so the
same checks run in tests and in the browser helper (D82). :class:`SystemResolver` resolves a
host through the OS and returns the address list those checks judge.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import functools
import ipaddress
import socket
from collections.abc import Callable, Iterable
from enum import StrEnum
from typing import Protocol
from urllib.parse import SplitResult, urlsplit

#: Carrier-grade NAT; not ``is_private`` but unreachable from the public internet.
CGNAT_NETWORK = ipaddress.ip_network("100.64.0.0/10")
#: NAT64; the last 32 bits are the IPv4 address the request would really reach.
NAT64_NETWORK = ipaddress.ip_network("64:ff9b::/96")
#: IPv6 site-local; deprecated, not ``is_private``, but some legacy networks still route it.
SITE_LOCAL_NETWORK = ipaddress.ip_network("fec0::/10")
_IPV4_MASK = 0xFFFFFFFF
#: Schemes that may reach the network at all; everything else is blocked outright.
NETWORK_SCHEMES = frozenset({"http", "https"})
#: Longest a host may take to resolve before the guard treats it as unresolvable (R-5.10).
DNS_TIMEOUT_S = 5.0
#: Lookups in flight at once in a resolver's own pool, so a hung resolver fills only this one
#: and not the default executor ``asyncio.to_thread`` shares (R-9.10).
DNS_WORKERS = 4
#: One ``getaddrinfo`` answer: family, type, protocol, canonical name and socket address.
type AddressInfo = tuple[
    socket.AddressFamily,
    socket.SocketKind,
    int,
    str,
    tuple[str, int] | tuple[str, int, int, int] | tuple[int, bytes],
]
#: The lookup a resolver runs off the event loop; injectable so tests can script or hang it.
#: ``Iterable`` rather than ``list`` so ``socket.getaddrinfo``'s result type is accepted as is.
type GetAddrInfo = Callable[..., Iterable[AddressInfo]]


HTTPS_PORT = 443


class GuardReason(StrEnum):
    """Why a request was refused; the values are the codes BR-F08 records."""

    SCHEME_BLOCKED = "scheme_blocked"
    HTTP_NOT_ALLOWED = "http_not_allowed"
    PRIVATE_ADDRESS = "private_address"
    UNRESOLVABLE = "unresolvable"
    BAD_URL = "bad_url"


class Resolver(Protocol):
    """Resolves a host to IP address strings.

    Invariant: returns every address the host resolves to, and an empty list when the host
    resolves to none.
    """

    async def resolve(self, host: str) -> list[str]:
        """Return one address string per answer for ``host``."""
        ...


class SystemResolver:
    """Resolve hosts through the operating system's resolver, within a deadline (R-5.10).

    Lookups run in a small executor of their own, so a hung resolver cannot occupy the
    default executor that ``asyncio.to_thread`` shares (R-9.10).
    """

    def __init__(
        self,
        timeout_s: float = DNS_TIMEOUT_S,
        getaddrinfo: GetAddrInfo = socket.getaddrinfo,
    ) -> None:
        self._timeout_s = timeout_s
        self._getaddrinfo = getaddrinfo
        self._executor = concurrent.futures.ThreadPoolExecutor(
            max_workers=DNS_WORKERS, thread_name_prefix="dns"
        )

    async def resolve(self, host: str) -> list[str]:
        """Return the host's unique address strings in answer order; none if it fails or times out."""
        loop = asyncio.get_running_loop()
        lookup = functools.partial(self._getaddrinfo, host, None, type=socket.SOCK_STREAM)
        try:
            async with asyncio.timeout(self._timeout_s):
                answers = await loop.run_in_executor(self._executor, lookup)
        except (TimeoutError, socket.gaierror, UnicodeError):
            # UnicodeError: the idna codec refuses an empty or over-long label ("a..b.com").
            return []
        addresses: list[str] = []
        for answer in answers:
            address = answer[4][0]
            if isinstance(address, str) and address not in addresses:
                addresses.append(address)
        return addresses


def _own_port(parts: SplitResult, scheme: str) -> bool:
    """Whether an https URL names no port or 443: an invoice's URL must not probe other ports.

    An http URL is only allowed for a host the owner listed, so its port is the owner's choice.
    ``scheme`` is the lower-cased one ``check_url`` already read.
    """
    try:
        port = parts.port
    except ValueError:
        return False
    return scheme != "https" or port in (None, HTTPS_PORT)


def check_url(url: str, http_hosts: frozenset[str]) -> GuardReason | None:
    """Return why ``url`` may not be requested, or ``None`` when it may."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return GuardReason.BAD_URL
    scheme = parts.scheme.lower()
    if scheme not in NETWORK_SCHEMES:
        return GuardReason.SCHEME_BLOCKED
    if parts.username is not None or parts.password is not None or not parts.hostname:
        return GuardReason.BAD_URL
    if not _own_port(parts, scheme):
        return GuardReason.BAD_URL
    if scheme == "http" and parts.hostname.lower() not in http_hosts:
        return GuardReason.HTTP_NOT_ALLOWED
    return None


def check_addresses(addresses: Iterable[str]) -> GuardReason | None:
    """Return why any of ``addresses`` may not be contacted, or ``None`` when all may."""
    for raw in addresses:
        try:
            address = ipaddress.ip_address(raw)
        except ValueError:
            return GuardReason.BAD_URL
        if _is_blocked(address):
            return GuardReason.PRIVATE_ADDRESS
    return None


type CheckAddresses = Callable[[Iterable[str]], GuardReason | None]


async def resolve_and_check(
    host: str, resolver: Resolver, check: CheckAddresses = check_addresses
) -> tuple[str, GuardReason | None]:
    """Resolve ``host`` once and return the first address to pin, or the reason to refuse.

    ``check`` judges the whole answer; tests pass their own to allow loopback servers.
    """
    addresses = await resolver.resolve(host)
    if not addresses:
        return "", GuardReason.UNRESOLVABLE
    return addresses[0], check(addresses)


def _is_blocked(address: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(address, ipaddress.IPv6Address):
        embedded = _embedded_ipv4(address)
        if embedded is not None:
            address = embedded
    return (
        address.is_private
        or address.is_loopback
        or address.is_link_local
        or address.is_multicast
        or address.is_reserved
        or address.is_unspecified
        or address in CGNAT_NETWORK
        or address in SITE_LOCAL_NETWORK
    )


def _embedded_ipv4(address: ipaddress.IPv6Address) -> ipaddress.IPv4Address | None:
    """The IPv4 address an IPv6 transition address wraps, or ``None``.

    Covers IPv4-mapped, 6to4 (``sixtofour``) and NAT64, whose last 32 bits hold the
    IPv4 address the request really reaches.
    """
    if address.ipv4_mapped is not None:
        return address.ipv4_mapped
    if address.sixtofour is not None:
        return address.sixtofour
    if address in NAT64_NETWORK:
        return ipaddress.IPv4Address(int(address) & _IPV4_MASK)
    return None
