"""The steps of an operation and which one is next (R-E7): the one place that decides it.

The list, the card and the reminders ask here. Pure: no database, no clock.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from invoicebot.modules.exports import records
from invoicebot.modules.exports.documents import Documents

Name = Literal["proforma", "load", "unit", "guide", "ticket", "packing", "bl", "sailing"]
Mark = Literal["✓", "→", "·"]


@dataclass(frozen=True, slots=True)
class Step:
    """One line of the card."""

    name: Name
    mark: Mark


def steps(
    operation: records.Operation, unit: records.Unit | None, noted: Documents | None = None
) -> tuple[Step, ...]:
    """Every step in order; the first not done is the next one. "Va al puerto" has no guide."""
    loading = (
        operation.load_mode,
        operation.booking,
        operation.container_type,
        operation.load_date,
        operation.load_time,
        operation.destination_port,
    )
    done: list[tuple[Name, bool]] = [
        ("proforma", True),  # an operation exists because it was confirmed
        ("load", all(fact is not None for fact in loading)),
        ("unit", unit is not None and unit.confirmed_at is not None),
    ]
    if operation.load_mode != "port":
        done.append(("guide", unit is not None and unit.guide_done_at is not None))
    noted = noted or Documents(operation.id)
    done += [
        ("ticket", noted.ticket_kg is not None),
        ("packing", noted.packing_list_at is not None and noted.invoice_ok_at is not None),
        ("bl", noted.bl_approved_at is not None or noted.sailed_on is not None),
        ("sailing", noted.closed_at is not None),
    ]
    following = next((name for name, is_done in done if not is_done), None)  # None once closed
    return tuple(Step(name, "✓" if is_done else "→" if name == following else "·") for name, is_done in done)


def next_step(
    operation: records.Operation, unit: records.Unit | None, noted: Documents | None = None
) -> Name:
    """The one step the operation waits for."""
    return next(step.name for step in steps(operation, unit, noted) if step.mark == "→")
