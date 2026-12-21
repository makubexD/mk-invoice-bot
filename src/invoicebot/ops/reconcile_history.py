"""Pure planner for importing old quotations and shipments as history (brief 1221-1410).

Decides from the historic rows of ``reconcile_inventory`` which quotations and shipment folders to
create and which files are conflicts. No I/O: the command reads the rows and applies the plan.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime
from zoneinfo import ZoneInfo

from invoicebot.ops.reconcile_inventory import EXPORTACIONES_FOLDER

LIMA_TIMEZONE = "America/Lima"
LIMA = ZoneInfo(LIMA_TIMEZONE)
# shortcut: the old proforma naming is private, so a ``Prof`` file name is guessed as a quotation.
QUOTE_PATTERN = re.compile(r"^Prof[\s_-]*(\d+)", re.IGNORECASE)
QUOTE_PREFIX = "Prof"
# shortcut: a shipment is guessed as the folder two levels under ``Exportaciones``.
SHIPMENT_PATH_PARTS = 3
DUPLICATE_NUMBER = "duplicate number"
NO_SHIPMENT_FOLDER = "no shipment folder"


@dataclass(frozen=True)
class InventoryRow:
    """One ``reconcile_inventory`` row the planner reads."""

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
    return "/".join(parts[:SHIPMENT_PATH_PARTS]), parts[1]


def _readable(rows: Sequence[InventoryRow]) -> list[InventoryRow]:
    """Return the historic rows under ``Exportaciones``, ordered by drive id."""
    selected = [row for row in rows if row.historic and row.folder_path.split("/")[0] == EXPORTACIONES_FOLDER]
    return sorted(selected, key=lambda row: row.drive_id)


def _plan(
    rows: Sequence[InventoryRow],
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
                continue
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


def plan_history(rows: Sequence[InventoryRow]) -> HistoryPlan:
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
