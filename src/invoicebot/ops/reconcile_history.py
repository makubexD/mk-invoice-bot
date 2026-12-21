"""Pure planner and applier for importing old quotations and shipments as history (brief 1221-1410).

Decides from the historic rows of ``reconcile_inventory`` which quotations and shipment folders to
create and which files are conflicts. The loader reads only historic export rows that carry a
``modified_at``, so ``HistoricRow.modified_at`` is always a datetime.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any
from zoneinfo import ZoneInfo

from psycopg import AsyncConnection

from invoicebot.ops.reconcile_inventory import COMPANY_FOLDER, EXPORTACIONES_FOLDER

LIMA_TIMEZONE = "America/Lima"
LIMA = ZoneInfo(LIMA_TIMEZONE)
#: Top of the old export tree as ``reconcile_inventory`` stores it.
HISTORY_PREFIX = f"{COMPANY_FOLDER}/{EXPORTACIONES_FOLDER}"
# shortcut: the old proforma naming is private, so a ``Prof`` file name is guessed as a quotation.
QUOTE_PATTERN = re.compile(r"^Prof[\s_-]*(\d+)", re.IGNORECASE)
QUOTE_PREFIX = "Prof"
# shortcut: a shipment is guessed as the folder two levels under ``Exportaciones``; part 3 is taken as
# the year without checking it, and a folder that leaves the plan (all its files moved) is not recomputed.
SHIPMENT_PATH_PARTS = 4
DUPLICATE_NUMBER = "duplicate number"
NO_SHIPMENT_FOLDER = "no shipment folder"

_SELECT_HISTORIC_SQL = """
SELECT drive_id, folder_path, name, modified_at, historic
FROM reconcile_inventory
WHERE historic
  AND (folder_path = %s OR folder_path LIKE %s)
  AND modified_at IS NOT NULL
ORDER BY drive_id
"""
_INSERT_QUOTE_SQL = """
INSERT INTO history_quotes (number, source_drive_id, folder_path, file_name, document_date)
VALUES (%s, %s, %s, %s, %s)
ON CONFLICT (number) DO NOTHING
"""
_INSERT_SHIPMENT_SQL = """
INSERT INTO history_shipments (source_folder, year, file_count, first_date, last_date)
VALUES (%s, %s, %s, %s, %s)
ON CONFLICT (source_folder) DO UPDATE SET
    file_count = EXCLUDED.file_count,
    first_date = EXCLUDED.first_date,
    last_date = EXCLUDED.last_date
"""
_COUNT_QUOTES_SQL = "SELECT count(*) FROM history_quotes WHERE number = ANY(%s::text[])"
_COUNT_SHIPMENTS_SQL = "SELECT count(*) FROM history_shipments WHERE source_folder = ANY(%s::text[])"


@dataclass(frozen=True)
class HistoricRow:
    """One historic ``reconcile_inventory`` row with a modified date."""

    drive_id: str
    folder_path: str
    name: str
    modified_at: datetime
    historic: bool


@dataclass(frozen=True)
class QuoteRecord:
    """A historic quotation to insert into ``history_quotes``."""

    number: str
    source_drive_id: str
    folder_path: str
    file_name: str
    document_date: date


@dataclass(frozen=True)
class ShipmentRecord:
    """A historic shipment folder to insert into ``history_shipments``."""

    source_folder: str
    year: str
    file_count: int
    first_date: date
    last_date: date


@dataclass(frozen=True)
class Conflict:
    """An inventory row the planner cannot place."""

    drive_id: str
    reason: str


@dataclass(frozen=True)
class HistoryPlan:
    """The result of planning the history import."""

    quotes: tuple[QuoteRecord, ...]
    shipments: tuple[ShipmentRecord, ...]
    conflicts: tuple[Conflict, ...]


@dataclass(frozen=True)
class Counts:
    """How many planned quotations and shipments already exist in the history tables."""

    quotes: int
    shipments: int


@dataclass
class _ShipmentBuilder:
    """Accumulates the dates of the files of one shipment folder."""

    year: str
    dates: list[date]


def lima_date(moment: datetime) -> date:
    """Return the Lima calendar date of ``moment``."""
    return moment.astimezone(LIMA).date()


def quote_number(name: str) -> str | None:
    """Return the normalised quotation number of a file name, or None if it is not one."""
    match = QUOTE_PATTERN.match(name)
    if match is None:
        return None
    return f"{QUOTE_PREFIX}{int(match.group(1))}"


def shipment_folder(folder_path: str) -> tuple[str, str] | None:
    """Return ``(source_folder, year)`` for a shipment folder path, or None if too shallow."""
    parts = [part for part in folder_path.split("/") if part]
    if len(parts) < SHIPMENT_PATH_PARTS:
        return None
    return "/".join(parts[:SHIPMENT_PATH_PARTS]), parts[2]


def _readable(rows: Sequence[HistoricRow]) -> list[HistoricRow]:
    """Return the historic rows under ``Empresa/Exportaciones``, ordered by drive id."""
    selected = [
        row for row in rows if row.historic and "/".join(row.folder_path.split("/")[:2]) == HISTORY_PREFIX
    ]
    return sorted(selected, key=lambda row: row.drive_id)


def _plan(
    rows: Sequence[HistoricRow],
) -> tuple[list[QuoteRecord], list[Conflict], dict[str, _ShipmentBuilder]]:
    """Walk the rows once, producing quotes, conflicts and shipment accumulators."""
    quotes: list[QuoteRecord] = []
    conflicts: list[Conflict] = []
    seen_numbers: set[str] = set()
    shipments: dict[str, _ShipmentBuilder] = {}
    for row in rows:
        number = quote_number(row.name)
        if number is not None:
            if number in seen_numbers:
                conflicts.append(Conflict(row.drive_id, DUPLICATE_NUMBER))
            else:
                seen_numbers.add(number)
                quotes.append(
                    QuoteRecord(
                        number=number,
                        source_drive_id=row.drive_id,
                        folder_path=row.folder_path,
                        file_name=row.name,
                        document_date=lima_date(row.modified_at),
                    )
                )
        folder = shipment_folder(row.folder_path)
        if folder is None:
            if number is None:
                conflicts.append(Conflict(row.drive_id, NO_SHIPMENT_FOLDER))
            continue
        source_folder, year = folder
        builder = shipments.setdefault(source_folder, _ShipmentBuilder(year=year, dates=[]))
        builder.dates.append(lima_date(row.modified_at))
    return quotes, conflicts, shipments


def plan_history(rows: Sequence[HistoricRow]) -> HistoryPlan:
    """Plan the history import from inventory rows; pure, no I/O (brief 1221-1410)."""
    quotes, conflicts, shipments = _plan(_readable(rows))
    records = tuple(
        ShipmentRecord(
            source_folder=source_folder,
            year=builder.year,
            file_count=len(builder.dates),
            first_date=min(builder.dates),
            last_date=max(builder.dates),
        )
        for source_folder, builder in sorted(shipments.items())
    )
    return HistoryPlan(quotes=tuple(quotes), shipments=records, conflicts=tuple(conflicts))


async def load_rows(conn: AsyncConnection[Any]) -> list[HistoricRow]:
    """Read the historic export inventory rows that carry a modified date."""
    cur = await conn.execute(_SELECT_HISTORIC_SQL, (HISTORY_PREFIX, f"{HISTORY_PREFIX}/%"))
    return [
        HistoricRow(
            drive_id=drive_id,
            folder_path=folder_path,
            name=name,
            modified_at=modified_at,
            historic=historic,
        )
        for drive_id, folder_path, name, modified_at, historic in await cur.fetchall()
    ]


async def apply_plan(conn: AsyncConnection[Any], plan: HistoryPlan) -> None:
    """Insert the planned history; the caller owns the transaction and commits."""
    for quote in plan.quotes:
        await conn.execute(
            _INSERT_QUOTE_SQL,
            (
                quote.number,
                quote.source_drive_id,
                quote.folder_path,
                quote.file_name,
                quote.document_date,
            ),
        )
    for shipment in plan.shipments:
        await conn.execute(
            _INSERT_SHIPMENT_SQL,
            (
                shipment.source_folder,
                shipment.year,
                shipment.file_count,
                shipment.first_date,
                shipment.last_date,
            ),
        )


async def _count(conn: AsyncConnection[Any], query: str, values: list[str]) -> int:
    """Return the integer scalar of a count query over ``values``."""
    cur = await conn.execute(query, (values,))
    row = await cur.fetchone()
    return 0 if row is None else int(row[0])


async def count_existing(conn: AsyncConnection[Any], plan: HistoryPlan) -> Counts:
    """Count how many planned quotations and shipments are already in the history tables."""
    quotes = await _count(conn, _COUNT_QUOTES_SQL, [quote.number for quote in plan.quotes])
    shipments = await _count(
        conn, _COUNT_SHIPMENTS_SQL, [shipment.source_folder for shipment in plan.shipments]
    )
    return Counts(quotes=quotes, shipments=shipments)


def render_report(plan: HistoryPlan, existing: Counts) -> str:
    """Render the history import counts; no names, paths or other file data appear."""
    reasons = Counter(conflict.reason for conflict in plan.conflicts)
    lines = [
        f"quotes: {len(plan.quotes)}",
        f"shipments: {len(plan.shipments)}",
        f"quotes already exist: {existing.quotes}",
        f"shipments already exist: {existing.shipments}",
        f"conflicts: {len(plan.conflicts)}",
    ]
    lines.extend(f"  {reason}: {count}" for reason, count in sorted(reasons.items()))
    return "\n".join(lines)
