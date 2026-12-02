"""Reading SUNAT's padrón and importing it into the database (R-2.5, D123).

The padrón ZIP holds one ``|``-separated text file in ISO-8859-1 with a header
row. Its first four columns are RUC, razón social, estado and condición; the
eleven address columns after them are kept (R-S16). ``import_padron`` streams
those lines into a staging table and swaps it in without holding them in memory.
"""

from __future__ import annotations

import asyncio
import io
import itertools
import re
import zipfile
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TextIO

from psycopg import AsyncConnection, errors, sql

from invoicebot.channels.media_limits import check_zip
from invoicebot.store import kv
from invoicebot.store.padron import ADDRESS_COLUMNS, RUC_LOADED_KEY

_ENCODING = "iso-8859-1"
_COLUMN_COUNT = 4
_ADDRESS_COUNT = len(ADDRESS_COLUMNS)
_FIELD_COUNT = _COLUMN_COUNT + _ADDRESS_COUNT
#: SUNAT writes ``-`` for an address part it has none of.
_NO_VALUE = "-"
_TEXT_SUFFIX = ".txt"
#: SUNAT ships one text member compressed at about 4:1; the caps mirror the media limits.
_MAX_ZIP_ENTRIES = 20
_MAX_ZIP_RATIO = 50
_RUC_PATTERN = re.compile(r"[0-9]{11}")
#: psycopg 3.3 never flushes libpq's send buffer during one COPY on Linux, so each batch is its own COPY.
_COPY_BATCH_ROWS = 10_000
#: A new padrón smaller than this share of the current one is refused, so a truncated or
#: header-only file never empties the RUC lookup (R-2.5).
MIN_KEPT_SHARE = 0.5
#: How long the swap waits for ``padron``'s lock: a chat transaction can hold a read of it open, and
#: the swap's ``DROP TABLE`` queues every later lookup behind itself while it waits.
SWAP_LOCK_TIMEOUT = "2s"
#: The swap's tries before it gives up, and the pause between them.
SWAP_ATTEMPTS = 3
SWAP_PAUSE_S = 1.0
_COPY_SQL = (
    f"COPY padron_staging (ruc, razon_social, estado, condicion, {', '.join(ADDRESS_COLUMNS)}) FROM STDIN"
)


class PadronShrankError(ValueError):
    """The new padrón has under ``MIN_KEPT_SHARE`` of the current rows; the old one stays (R-2.5)."""


class PadronSwapBusy(RuntimeError):
    """``padron`` stayed locked by other transactions through every swap try; the old one stays (R-S16)."""


@dataclass
class Skipped:
    """Mutable count of the malformed padrón lines ``rows`` skipped (R-2.5)."""

    count: int = 0


@dataclass(frozen=True)
class ImportResult:
    """The padrón rows written and the malformed lines skipped (R-2.5)."""

    rows: int
    skipped: int


def parse_line(line: str) -> tuple[str, ...] | None:
    """Return the RUC, razón social, estado, condición and eleven address values of ``line`` (R-2.5, R-S16).

    The line ending is stripped, then the line is split on ``|``, each field
    stripped and the one empty field a trailing ``|`` leaves dropped. With exactly
    15 fields the address values are the last eleven, ``-`` read as empty; any
    other count (a value holding a literal backslash-pipe gives one more) leaves them empty.
    Returns ``None`` when the line has fewer than four columns or its first
    column is not an 11-digit RUC.
    """
    columns = [column.strip() for column in line.rstrip("\r\n").split("|")]
    if columns[-1] == "":
        columns.pop()
    if len(columns) < _COLUMN_COUNT:
        return None
    head = tuple(columns[:_COLUMN_COUNT])
    if _RUC_PATTERN.fullmatch(head[0]) is None:
        return None
    if len(columns) != _FIELD_COUNT:
        return (*head, *[""] * _ADDRESS_COUNT)
    return (*head, *("" if value == _NO_VALUE else value for value in columns[_COLUMN_COUNT:]))


def rows(lines: Iterable[str], skipped: Skipped) -> Iterator[tuple[str, ...]]:
    """Yield the padrón rows of ``lines`` and count the malformed ones (R-2.5).

    The first line is the header. A line ``parse_line`` rejects increments
    ``skipped.count``.
    """
    for index, line in enumerate(lines):
        if index == 0:
            continue
        parsed = parse_line(line)
        if parsed is None:
            skipped.count += 1
            continue
        yield parsed


@contextmanager
def open_member(zip_path: Path) -> Iterator[TextIO]:
    """Open the padrón ZIP's single ``.txt`` member as ISO-8859-1 text (R-2.5).

    A ZIP with too many entries or too much compression is rejected before it
    is read; one with zero or several ``.txt`` members raises ``ValueError``.
    Closing the text wrapper closes the ZIP member and the archive.
    """
    check_zip(zip_path, _MAX_ZIP_ENTRIES, _MAX_ZIP_RATIO)
    with zipfile.ZipFile(zip_path) as archive:
        members = [name for name in archive.namelist() if name.endswith(_TEXT_SUFFIX)]
        if len(members) != 1:
            raise ValueError(f"the padrón ZIP must hold one .txt member, found {len(members)}")
        with archive.open(members[0]) as raw, io.TextIOWrapper(raw, encoding=_ENCODING, newline="") as text:
            yield text


async def import_padron(conn: AsyncConnection[Any], zip_path: Path) -> ImportResult:
    """Stream ``zip_path`` into ``padron`` through a staging table (R-2.5).

    :func:`load_staging`, then :func:`swap_staging`. The caller's connection must
    be in autocommit.
    """
    result = await load_staging(conn, zip_path)
    await swap_staging(conn)
    return result


async def load_staging(conn: AsyncConnection[Any], zip_path: Path) -> ImportResult:
    """Copy ``zip_path`` into a fresh ``padron_staging`` table, leaving ``padron`` untouched (R-2.5).

    The staging table is dropped and recreated from ``padron``, with the address columns added when
    ``padron`` lacks them. The caller's
    connection must be in autocommit: each batch of rows is its own ``COPY``,
    whose end flushes libpq's send buffer, so memory stays flat. A new padrón
    under ``MIN_KEPT_SHARE`` of the current rows drops the staging table and
    raises :class:`PadronShrankError`.
    """
    skipped = Skipped()
    imported = 0
    await conn.execute("DROP TABLE IF EXISTS padron_staging")
    await conn.execute("CREATE TABLE padron_staging (LIKE padron INCLUDING ALL)")
    # An older image's refresh can swap in a padrón without the address columns after the migration ran;
    # the staging copy gets them here, with the migration's defaults, so the swap repairs the table.
    # keep the column type and default equal to migration 0027's, which cannot import from the app
    adds = sql.SQL(", ").join(
        sql.SQL("ADD COLUMN IF NOT EXISTS {} text NOT NULL DEFAULT ''").format(sql.Identifier(column))
        for column in ADDRESS_COLUMNS
    )
    await conn.execute(sql.SQL("ALTER TABLE padron_staging {}").format(adds))
    with open_member(zip_path) as lines:
        for batch in itertools.batched(rows(lines, skipped), _COPY_BATCH_ROWS):
            async with conn.cursor().copy(_COPY_SQL) as copy:
                for ruc, *others in batch:
                    await copy.write_row((int(ruc), *others))
                    imported += 1
    await _refuse_if_shrunk(conn, imported)
    return ImportResult(rows=imported, skipped=skipped.count)


async def swap_staging(conn: AsyncConnection[Any]) -> None:
    """Replace ``padron`` with ``padron_staging`` and stamp the load time, in one transaction (R-S16).

    Each try waits at most :data:`SWAP_LOCK_TIMEOUT` for the lock; a try that times out rolls back whole,
    so the old padrón stays, and is repeated up to :data:`SWAP_ATTEMPTS` times with a pause.

    Raises:
        PadronSwapBusy: every try timed out on the lock; the old padrón is kept and the staging table dropped.
    """
    for attempt in range(1, SWAP_ATTEMPTS + 1):
        try:
            await _swap_once(conn)
        except errors.LockNotAvailable as err:
            if attempt == SWAP_ATTEMPTS:
                await conn.execute("DROP TABLE IF EXISTS padron_staging")  # takes no lock on padron
                raise PadronSwapBusy(f"padron stayed locked through {SWAP_ATTEMPTS} swap tries") from err
            await asyncio.sleep(SWAP_PAUSE_S)
        else:
            return


async def _swap_once(conn: AsyncConnection[Any]) -> None:
    """Run the swap in one transaction that waits at most :data:`SWAP_LOCK_TIMEOUT` for a lock."""
    async with conn.transaction():
        await conn.execute(sql.SQL("SET LOCAL lock_timeout = {}").format(sql.Literal(SWAP_LOCK_TIMEOUT)))
        await conn.execute("DROP TABLE padron")
        await conn.execute("ALTER TABLE padron_staging RENAME TO padron")
        await conn.execute("ALTER INDEX padron_staging_pkey RENAME TO padron_pkey")
        cur = await conn.execute("SELECT now()")
        [(loaded,)] = await cur.fetchall()
        await kv.put(conn, RUC_LOADED_KEY, loaded.isoformat(), ttl=None)


async def _refuse_if_shrunk(conn: AsyncConnection[Any], imported: int) -> None:
    """Drop the staging table and raise when ``imported`` is under the kept share (R-2.5)."""
    cur = await conn.execute("SELECT count(*) FROM padron")
    row = await cur.fetchone()
    current = int(row[0]) if row is not None else 0
    if imported < current * MIN_KEPT_SHARE:
        await conn.execute("DROP TABLE padron_staging")
        raise PadronShrankError(f"new padron has {imported} rows, current has {current}")
