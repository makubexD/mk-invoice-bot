"""Parse a document key typed as chat text: RUC, optional tipo, series, number (R-S8, R-S9, spec 4)."""

from __future__ import annotations

import re
from dataclasses import dataclass

from invoicebot.extract.fields import RUC_LENGTH
from invoicebot.extract.validate import is_valid_ruc
from invoicebot.sunat.port import DocKey

_SEPARATOR = r"[\s-]+"
#: The whole text: a run of 8 to 12 digits, an optional tipo, a series, a number, an optional NC/ND suffix.
_KEY = re.compile(
    rf"(?P<ruc>\d{{8,12}}){_SEPARATOR}(?:(?P<tipo>01|03|07|08){_SEPARATOR})?"
    rf"(?P<serie>[A-Z][A-Z0-9]{{3}}){_SEPARATOR}(?P<numero>\d{{1,8}})(?:{_SEPARATOR}(?P<suffix>NC|ND))?",
    re.IGNORECASE | re.ASCII,
)
_SUFFIX_TIPO = {"NC": "07", "ND": "08"}
_BOLETA_SERIE_PREFIX = "B"
_BOLETA_TIPO = "03"
_FACTURA_TIPO = "01"


@dataclass(frozen=True)
class KeyText:
    """A document key read from text: ``numero`` has no leading zeros, ``serie`` is upper case."""

    ruc: str
    tipo: str
    serie: str
    numero: str

    def doc_key(self) -> DocKey:
        """Return the key as the port takes it, for a received document."""
        return DocKey(
            ruc_emisor=self.ruc, tipo=self.tipo, serie=self.serie, numero=int(self.numero), modo="recibido"
        )


@dataclass(frozen=True)
class BadRuc:
    """A key whose RUC is wrong: ``digits`` long; ``check_digit`` is True when 11 digits fail the check."""

    digits: int
    check_digit: bool


def parse_key_text(text: str) -> KeyText | BadRuc | None:
    """Return the key the whole ``text`` spells, a ``BadRuc`` for a key with a bad RUC, else None.

    Anything that is not wholly a key is None, so an ordinary reply is never taken for one (E-D019).
    """
    match = _KEY.fullmatch(text.strip())
    if match is None:
        return None
    numero = int(match["numero"])
    if numero == 0:
        return None
    ruc = match["ruc"]
    if len(ruc) != RUC_LENGTH:
        return BadRuc(len(ruc), check_digit=False)
    if not is_valid_ruc(ruc):
        return BadRuc(RUC_LENGTH, check_digit=True)
    serie = match["serie"].upper()
    return KeyText(
        ruc=ruc, tipo=_tipo(match["tipo"], match["suffix"], serie), serie=serie, numero=str(numero)
    )


def _tipo(explicit: str | None, suffix: str | None, serie: str) -> str:
    """Return the tipo: an explicit one wins, then an NC/ND suffix, then a B series, else 01 (R-S9)."""
    if explicit is not None:
        return explicit
    if suffix is not None:
        return _SUFFIX_TIPO[suffix.upper()]
    return _BOLETA_TIPO if serie.startswith(_BOLETA_SERIE_PREFIX) else _FACTURA_TIPO
