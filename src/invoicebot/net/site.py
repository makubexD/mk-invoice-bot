"""Whether a host is in an approved host's site under the Public Suffix List (D193, D221)."""

from __future__ import annotations

import ipaddress
from functools import cache

from publicsuffixlist import PublicSuffixList


@cache
def _suffix_list() -> PublicSuffixList:
    """Return the bundled Public Suffix List, loaded once; it is never fetched at run time (D221)."""
    return PublicSuffixList()


def is_approved_host(host: str, approved_host: str) -> bool:
    """Return whether *host* is in the taught host's site (D193, D221).

    The taught host's site is its registrable domain under the Public Suffix List, private section
    included. An empty approved host passes nothing; an IP literal or a bare public suffix has no
    site, so only that exact host passes.
    """
    if not approved_host:
        return False
    if host == approved_host:
        return True
    try:
        ipaddress.ip_address(approved_host)
    except ValueError:
        pass
    else:
        return False
    site = _suffix_list().privatesuffix(approved_host)
    if site is None:
        return False
    return host == site or host.endswith(f".{site}")
