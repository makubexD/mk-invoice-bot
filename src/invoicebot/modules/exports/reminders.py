"""The reminders of the loading, the unsent documents and the BL, and the sweep that sends them.

R-E18, R-E19, R-E26, R-E28 and mvp3 spec §4.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from psycopg import AsyncConnection

from invoicebot.kernel import store
from invoicebot.kernel.live_settings import LiveSection
from invoicebot.kernel.notices import notice_settings
from invoicebot.kernel.registry import TaskContext
from invoicebot.modules.exports import bl, documents, ids, issues, records
from invoicebot.modules.exports.screens import button
from invoicebot.modules.exports.settings import ExportsSettings
from invoicebot.modules.sales import api as sales_api

#: How often the sweep runs.
EVERY = timedelta(minutes=5)
#: How often a reminder comes back on the loading day.
_ON_THE_DAY = timedelta(hours=1)
#: How often the BL one comes back while the draft waits (R-E28).
_BL_EVERY = timedelta(hours=4)


@dataclass(frozen=True, slots=True)
class Window:
    """The hours of a day in which a reminder may be sent."""

    start: time
    until: time

    def holds(self, moment: datetime) -> bool:
        """Whether ``moment``, in the owner's time zone, is inside; the end minute counts whole."""
        return self.start <= moment.time().replace(second=0, microsecond=0) <= self.until


def next_due(now: datetime, loading: date, window: Window, every: timedelta = _ON_THE_DAY) -> datetime:
    """When to remind after ``now``, both in the owner's time zone.

    After ``every`` while it is still ``loading`` and inside the window, else at the next ``window.start``.
    Counted from ``now``, so what was missed while stopped is not sent again.
    """
    later = now + every
    if later.date() == loading and window.holds(later):
        return later
    start = datetime.combine(now.date(), window.start, now.tzinfo)
    return start if start > now else start + timedelta(days=1)


async def run(task: TaskContext, settings: LiveSection[ExportsSettings]) -> None:
    """Plan the new reminders, then send each due one in its own transaction."""
    summary_at = notice_settings(task.settings).summary_at
    async with task.transaction() as conn:
        await records.plan_guide_reminders(conn, task.timezone)
        documents_at = settings.current.documents_at
        await records.plan_document_reminders(conn, task.timezone, documents_at, summary_at)
        await records.plan_bl_reminders(conn, _BL_EVERY)
    while await _one_due(task, settings.current):
        pass
    while await _one_unsent(task, summary_at):
        pass
    while await _one_unapproved(task, settings.current):
        pass


async def _one_unsent(task: TaskContext, summary_at: time) -> bool:
    """Handle one due reminder of unsent documents; False when none is left (EM-054)."""
    async with task.transaction() as conn:
        if (operation_id := await records.due_reminder(conn, "documents")) is None:
            return False
        operation = await records.get_operation(conn, operation_id)
        noted = await documents.get(conn, operation_id)
        if operation is None or operation.state != "open" or not noted.unsent:
            await records.drop_reminder(conn, operation_id, "documents")
            return True
        now = (await store.db_now(conn)).astimezone(ZoneInfo(task.timezone))
        sale = await sales_api.sale(conn, operation.quote_id)
        if sale is not None and sale.state != "cancelled":
            load_owner = await _load_owner(task, conn, operation)
            to = dict.fromkeys((load_owner, *sorted(await task.holders(conn, "admin"))))
            buttons = (button("open", task.texts["EM-178"], operation.id),)
            for person in to:
                await task.notify(conn, person, "EM-054", record=operation.number, buttons=buttons)
        tomorrow = datetime.combine(now.date() + timedelta(days=1), summary_at, now.tzinfo)
        await records.move_reminder(conn, operation_id, "documents", tomorrow)
    return True


async def _one_unapproved(task: TaskContext, settings: ExportsSettings) -> bool:
    """Handle one due BL reminder, every admin's; False when none is left (EM-059)."""
    async with task.transaction() as conn:
        if (operation_id := await records.due_reminder(conn, "bl")) is None:
            return False
        operation = await records.get_operation(conn, operation_id)
        draft = await _waiting_draft(conn, operation_id)
        if operation is None or operation.state != "open" or draft is None:
            await records.drop_reminder(conn, operation_id, "bl")
            return True
        now = (await store.db_now(conn)).astimezone(ZoneInfo(task.timezone))
        window = Window(time.fromisoformat(settings.bl_from), time.fromisoformat(settings.bl_until))
        sale = await sales_api.sale(conn, operation.quote_id)
        if window.holds(now) and sale is not None and sale.state != "cancelled":
            buttons = (
                button("blsee", task.texts["EM-177"], operation.id),
                button("blapproved", task.texts["EM-170"], bl.draft_arg(operation.id, draft)),
            )
            for person in sorted(await task.holders(conn, "admin")):
                await task.notify(conn, person, "EM-059", record=operation.number, buttons=buttons)
        due = next_due(now, now.date(), window, _BL_EVERY)
        await records.move_reminder(conn, operation_id, "bl", due)
    return True


async def _waiting_draft(conn: AsyncConnection[Any], operation_id: int) -> dict[str, Any] | None:
    """The compared draft; None once approved, sailed or the final BL is filed (R-E28)."""
    noted = await documents.get(conn, operation_id)
    filed = await records.files_of(conn, operation_id)
    final = any(file.kind == "bl_final" for file in filed)
    if noted.bl_approved_at is not None or noted.sailed_on is not None or final:
        return None
    return noted.bl_checks


async def _load_owner(task: TaskContext, conn: AsyncConnection[Any], operation: records.Operation) -> str:
    """The operation's load owner; the admin when none was named, or they lost the area."""
    person = operation.load_owner
    if person is None or person not in await task.holders(conn, ids.AREA):
        return task.owner
    return person


async def _one_due(task: TaskContext, settings: ExportsSettings) -> bool:
    """Handle one due guide reminder; False when none is left.

    The message and the move to the next time are one transaction, and the time always moves ahead.
    """
    async with task.transaction() as conn:
        if (operation_id := await records.due_reminder(conn, "guide")) is None:
            return False
        operation = await records.get_operation(conn, operation_id)
        unit = await records.get_unit(conn, operation_id)
        if (
            operation is None
            or operation.state != "open"
            or operation.load_mode != "branch"
            or operation.load_date is None
            or (unit is not None and unit.guide_done_at is not None)
        ):
            await records.drop_reminder(conn, operation_id, "guide")
            return True
        now = (await store.db_now(conn)).astimezone(ZoneInfo(task.timezone))
        window = Window(time.fromisoformat(settings.guide_from), time.fromisoformat(settings.guide_until))
        if window.holds(now):
            await _remind(task, conn, operation, unit)
        due = next_due(now, operation.load_date, window)
        await records.move_reminder(conn, operation_id, "guide", due)
    return True


async def _remind(
    task: TaskContext,
    conn: AsyncConnection[Any],
    operation: records.Operation,
    unit: records.Unit | None,
) -> None:
    """EM-027, or EM-028 while the unit is not confirmed, to the load owner; none for a cancelled sale, nor
    while a guide attempt waits for SUNAT (R-E46)."""
    sale = await sales_api.sale(conn, operation.quote_id)
    if sale is None or sale.state == "cancelled":
        return
    if await issues.unresolved(conn, operation.id, "guide") is not None:
        return
    person = await _load_owner(task, conn, operation)
    confirmed = unit is not None and unit.confirmed_at is not None
    do = ("guide", "EM-125") if confirmed else ("unit", "EM-120")
    buttons = (
        button(do[0], task.texts[do[1]], operation.id),
        button("sol", task.texts["EM-127"], operation.id),
        button("snooze", task.texts["EM-128"], operation.id),
    )
    text_id = "EM-027" if confirmed else "EM-028"
    await task.notify(conn, person, text_id, record=operation.number, buttons=buttons)
