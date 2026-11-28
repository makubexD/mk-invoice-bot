"""Padrón lookup: the issuer's razón social and SUNAT state by RUC (R-2.5, D123).

The padrón is a full SUNAT RUC table imported by hand; one lookup is a
primary-key read. Every function takes the caller's connection and never
commits: the caller owns the transaction.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from psycopg import AsyncConnection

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
