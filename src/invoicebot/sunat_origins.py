"""The SUNAT origins on which SOL credentials may be typed (R-9.10).

The list is hard-coded in source on purpose: ``config/sunat_sol.yaml`` cannot
widen it, so a changed config file never moves the credentials off SUNAT.
"""

from __future__ import annotations

import re
from urllib.parse import urlsplit

#: The SOL fetcher's name and the name of its secrets view (R-5.7, R-9.10).
SUNAT_SOL = "sunat_sol"

#: The exact ``scheme://host`` origins SOL signs in and queries on (R-9.10).
SUNAT_ORIGINS = frozenset({"https://api-seguridad.sunat.gob.pe", "https://e-menu.sunat.gob.pe"})

_ALLOWED_PORTS = (None, 443)

#: SUNAT's own domain: its hosts serve SUNAT's pages, never an issuer's portal (R-5.2, D189).
SUNAT_DOMAIN = "sunat.gob.pe"


def is_sunat_host(host: str) -> bool:
    """True when ``host`` is SUNAT's domain or one of its subdomains, in any case (R-5.2, D189)."""
    host = host.lower()
    return host == SUNAT_DOMAIN or host.endswith(f".{SUNAT_DOMAIN}")


#: The name a SUNAT look-alike host carries as one of its parts (R-5.2, D227).
_SUNAT_NAME = "sunat"
#: The misreads folded, in this order, before a host part is compared to ``sunat`` (D227).
_SUNAT_FOLDS = (("5", "s"), ("v", "u"), ("4", "a"), ("7", "t"))
#: The characters a host is split on into the parts that are compared (D227).
_HOST_PART_PATTERN = re.compile(r"[.-]")


def looks_like_sunat_host(host: str) -> bool:
    """True when ``host`` is SUNAT's or one of its dot or hyphen parts folds to ``sunat`` (R-5.2, D227).

    ``sunat.gob.pe.evil.com``, ``5unat.gob.pe`` and ``e-sunat.com`` look like SUNAT and are never
    offered or taught as a portal; ``misunat.pe`` keeps ``sunat`` inside a longer part and passes.
    """
    return is_sunat_host(host) or any(
        _folded(part) == _SUNAT_NAME for part in _HOST_PART_PATTERN.split(host.lower())
    )


def _folded(part: str) -> str:
    """Return ``part`` with each of :data:`_SUNAT_FOLDS` applied in order (D227)."""
    for old, new in _SUNAT_FOLDS:
        part = part.replace(old, new)
    return part


def is_sunat_origin(url: str) -> bool:
    """True only for an ``https`` URL on one of :data:`SUNAT_ORIGINS` (R-9.10).

    A look-alike host, a plain-http URL, userinfo, or any port other than none
    or 443 is refused. Anything ``urlsplit`` cannot parse is refused too, so
    the guard never raises.
    """
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return False
    if parts.scheme != "https" or parts.username is not None or parts.password is not None:
        return False
    if port not in _ALLOWED_PORTS:
        return False
    hostname = parts.hostname
    return hostname is not None and f"https://{hostname.lower()}" in SUNAT_ORIGINS
