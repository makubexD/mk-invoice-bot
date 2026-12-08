"""The yearly number series shared by quotations and purchases (mvp2b spec R-Q22, R-Q51)."""

import re
from collections.abc import Iterable
from typing import Any

from psycopg import AsyncConnection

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
