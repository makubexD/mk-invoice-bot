"""The yearly number series shared by quotations and purchases (mvp2b spec R-Q22, R-Q51)."""

import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from typing import Annotated, Any, Final
from zoneinfo import ZoneInfo

from psycopg import AsyncConnection
from pydantic import StringConstraints

from invoicebot.kernel.config import ErpConfig

# The series' prefix is a ``sales`` setting that a purchase with no sale reads too (R-Q51), so its
# key, shape and default live here.
PREFIX_KEY: Final = "sales.number_prefix"
DEFAULT_PREFIX: Final = "COT"
_FOLDER_NAME_MAX: Final = 60
Prefix = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9]{1,8}$")]

# The statement locks the year's row until the caller's transaction ends, so two records never
# take one number and a rolled-back one leaves no gap.
_NEXT_NUMBER_SQL = """
    INSERT INTO k_numbers (year, last_n) VALUES (%s, %s)
    ON CONFLICT (year) DO UPDATE SET last_n = GREATEST(k_numbers.last_n, EXCLUDED.last_n - 1) + 1
    RETURNING last_n
"""


async def next_number(conn: AsyncConnection[Any], prefix: str, year: int, folder_names: Iterable[str]) -> str:
    """Take the year's next number, as ``<prefix>-<year>-<NNN>``; never commits.

    ``folder_names`` are the operations folder's, read before the caller's transaction: a number
    already used there is never given again.
    """
    # Six digits at most: a longer run is not a number of this series.
    pattern = re.compile(rf"{re.escape(prefix)}-{year}-(\d{{3,6}})(?!\d)")
    found = (int(match.group(1)) for name in folder_names if (match := pattern.match(name)))
    cursor = await conn.execute(_NEXT_NUMBER_SQL, (year, max(found, default=0) + 1))
    row = await cursor.fetchone()
    if row is None:
        raise RuntimeError("the number series returned no row")
    return f"{prefix}-{year}-{row[0]:03d}"


@dataclass(frozen=True, slots=True)
class Series:
    """What a new record's number is made of (R-Q22, R-Q51).

    ``folder_names`` are the operations folder's, read before the caller's transaction.
    """

    prefix: str
    timezone: str
    folder_names: Iterable[str]


async def next_in(conn: AsyncConnection[Any], series: Series, at: datetime) -> str:
    """Take the next number of the year ``at`` falls in, in the owner's zone; never commits."""
    year = at.astimezone(ZoneInfo(series.timezone)).year
    return await next_number(conn, series.prefix, year, series.folder_names)


#: Where a quotation, ours or a supplier's, is kept inside a record's folder.
QUOTE_FOLDER = "1_Cotizacion"


def folder_name(number: str, short_name: str) -> str:
    """``<number>_<short name>``, with nothing Drive or a download would trip on."""
    safe = "".join(c if c.isprintable() and c not in "/\\" else " " for c in short_name)
    return f"{number}_{' '.join(safe.split())[:_FOLDER_NAME_MAX].rstrip()}"


def host_prefix(erp: ErpConfig) -> str:
    """The prefix the host file gives, before any change from /admin."""
    return str(erp.modules.get("sales", {}).get("number_prefix", DEFAULT_PREFIX))
