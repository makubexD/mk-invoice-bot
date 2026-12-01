"""Padrón lookup: the issuer's razón social and SUNAT state by RUC (R-2.5, D123).

The padrón is a full SUNAT RUC table imported by hand; one lookup is a
primary-key read. Every function takes the caller's connection and never
commits: the caller owns the transaction.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from psycopg import AsyncConnection

from invoicebot.store import kv

#: An 11-digit RUC, ASCII digits only; valid RUCs never start with 0.
_RUC_PATTERN = re.compile(r"[0-9]{11}")

#: The most RUCs one ``names`` call resolves; a larger batch raises ValueError (D216).
MAX_PADRON_BATCH = 20000

#: The primary-key lookup the ``padron_pkey`` index serves (R-2.5).
LOOKUP_SQL = """
    SELECT ruc, razon_social, estado, condicion
    FROM padron
    WHERE ruc = %s
"""

#: The address columns of the SUNAT RUC file, in its order (R-S16).
ADDRESS_COLUMNS: tuple[str, ...] = (
    "ubigeo",
    "tipo_via",
    "nombre_via",
    "codigo_zona",
    "tipo_zona",
    "numero",
    "interior",
    "lote",
    "departamento",
    "manzana",
    "kilometro",
)

#: The ``kv`` key holding when the RUC file was last loaded, as ISO text (R-S16).
RUC_LOADED_KEY = "padron.ruc_loaded_at"

#: One RUC's row with its address columns (R-S16).
ENTRY_SQL = (
    f"SELECT ruc, razon_social, estado, condicion, {', '.join(ADDRESS_COLUMNS)} "  # noqa: S608  # nosec B608  # only module-constant column names are interpolated
    "FROM padron WHERE ruc = %s"
)

#: The razón social of every listed RUC the padrón carries, in one query (D216).
NAMES_SQL = """
    SELECT ruc, razon_social
    FROM padron
    WHERE ruc = ANY(%s)
"""


@dataclass(frozen=True)
class PadronRow:
    """The padrón columns the pipeline reads for an issuer (R-2.5)."""

    ruc: str
    razon_social: str
    estado: str
    condicion: str


async def lookup(conn: AsyncConnection[Any], ruc: str) -> PadronRow | None:
    """Return the padrón row for ``ruc``, or None when the padrón has no such RUC (R-2.5).

    A value that is not 11 ASCII digits is not a RUC, so it returns None without a
    query. Does not commit.
    """
    if _RUC_PATTERN.fullmatch(ruc) is None:
        return None
    cur = await conn.execute(LOOKUP_SQL, (int(ruc),))
    row = await cur.fetchone()
    if row is None:
        return None
    return PadronRow(
        ruc=str(row[0]),
        razon_social=str(row[1]),
        estado=str(row[2]),
        condicion=str(row[3]),
    )


@dataclass(frozen=True)
class PadronAddress:
    """The address columns of one padrón row, empty text when SUNAT gave none (R-S16)."""

    ubigeo: str
    tipo_via: str
    nombre_via: str
    codigo_zona: str
    tipo_zona: str
    numero: str
    interior: str
    lote: str
    departamento: str
    manzana: str
    kilometro: str


@dataclass(frozen=True)
class PadronEntry:
    """One RUC's padrón row with its address (R-S16)."""

    row: PadronRow
    address: PadronAddress


async def entry(conn: AsyncConnection[Any], ruc: str) -> PadronEntry | None:
    """Return the padrón row and address for ``ruc``, or None when the padrón has no such RUC (R-S16).

    A value that is not 11 ASCII digits is not a RUC, so it returns None without a
    query. Does not commit.
    """
    if _RUC_PATTERN.fullmatch(ruc) is None:
        return None
    cur = await conn.execute(ENTRY_SQL, (int(ruc),))
    found = await cur.fetchone()
    if found is None:
        return None
    return PadronEntry(
        row=PadronRow(
            ruc=str(found[0]),
            razon_social=str(found[1]),
            estado=str(found[2]),
            condicion=str(found[3]),
        ),
        address=PadronAddress(*(str(value) for value in found[4:])),
    )


async def loaded_at(conn: AsyncConnection[Any]) -> datetime | None:
    """Return when the RUC file was last loaded, or None when it never was (R-S16).

    Does not commit.
    """
    text = await kv.get(conn, RUC_LOADED_KEY)
    return None if text is None else datetime.fromisoformat(text)


async def names(conn: AsyncConnection[Any], rucs: Sequence[str]) -> dict[str, str]:
    """Return the razón social for each of ``rucs`` the padrón carries (D216).

    RUCs the padrón does not carry, and values that are not 11 ASCII digits, are left
    out of the result. An empty ``rucs`` returns ``{}`` without a query. More than
    ``MAX_PADRON_BATCH`` RUCs raises ValueError. Does not commit.
    """
    if len(rucs) > MAX_PADRON_BATCH:
        raise ValueError(f"at most {MAX_PADRON_BATCH} RUCs per lookup, got {len(rucs)}")
    numeric_rucs = [int(ruc) for ruc in rucs if _RUC_PATTERN.fullmatch(ruc) is not None]
    if not numeric_rucs:
        return {}
    cur = await conn.execute(NAMES_SQL, (numeric_rucs,))
    return {str(row[0]): str(row[1]) for row in await cur.fetchall()}
