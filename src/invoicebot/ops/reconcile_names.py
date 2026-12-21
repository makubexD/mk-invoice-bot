"""Parse the RUC and serie-numero out of a Drive file name for the reconcile inventory (R-9.16)."""

import re
from dataclasses import dataclass

_RUC = re.compile(r"(?<!\d)((?:10|15|17|20)\d{9})(?!\d)")
_SERIE_NUMERO = re.compile(r"(?<![A-Za-z0-9])([A-Za-z][A-Za-z0-9]{3}-\d{1,8})(?!\d)")


@dataclass(frozen=True)
class ParsedName:
    """The RUC and serie-numero found in a file name; each is None when absent."""

    ruc: str | None
    serie_numero: str | None


def parse_name(name: str) -> ParsedName:
    """R-9.16: return the RUC and serie-numero in ``name`` without logging any of it."""
    ruc = _RUC.search(name)
    serie_numero = _SERIE_NUMERO.search(name)
    return ParsedName(
        ruc=ruc.group(1) if ruc else None,
        serie_numero=serie_numero.group(1).upper() if serie_numero else None,
    )
