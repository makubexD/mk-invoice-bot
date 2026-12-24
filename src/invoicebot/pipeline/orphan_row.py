"""The row filed before its PDF that no longer matches a live invoice (R-5.9, D251, BR-D30)."""

from collections.abc import Mapping
from typing import Any

from psycopg import AsyncConnection

from invoicebot.config.models import Flow, GoogleSheetsSink, Profile
from invoicebot.pipeline.outgoing import queue_admin_alert
from invoicebot.pipeline.steps import FILE_PENDING_STEP
from invoicebot.queue.jobs import enqueue
from invoicebot.rules.messages_es import MESSAGES
from invoicebot.store.invoices import live_key_holder, pending_row, set_pending_row

#: The admin notice for a row left behind (BR-D30).
RULE_ORPHAN_ROW = "BR-D30"


def same_sheet(flows: Mapping[str, Flow], first: str | None, second: str) -> bool:
    """Whether the two flows write rows to the same spreadsheet and tab (D251)."""
    return bool(_sheets(flows, first) & _sheets(flows, second))


def _sheets(flows: Mapping[str, Flow], name: str | None) -> set[tuple[str, str]]:
    flow = None if name is None else flows.get(name)
    if flow is None:
        return set()
    return {(sink.spreadsheet_id, sink.tab) for sink in flow.sinks if isinstance(sink, GoogleSheetsSink)}


async def release_orphan_row(
    conn: AsyncConnection[Any],
    profiles: Mapping[str, Profile],
    flows: Mapping[str, Flow],
    invoice_id: int,
    row: tuple[str, str],
    flow_label: str,
) -> None:
    """Let go of invoice_id's pending row (key, flow) and see that someone still covers it.

    A live invoice that holds the key in the same sheet takes the row over, so its own
    checks cover it. Otherwise the admins are told to remove it by hand; the sender is
    never told. Does not commit.
    """
    key, flow = row
    await set_pending_row(conn, invoice_id, None)
    holder = await live_key_holder(conn, key, excluding=invoice_id)
    if holder is not None and same_sheet(flows, holder[1], flow):
        held = await pending_row(conn, holder[0])
        if held is None:
            await set_pending_row(conn, holder[0], row)
            # Its own run may be over, so nothing else would look at the row it now holds.
            await queue_row_check(conn, holder[0])
            return
        if held[0] == key and same_sheet(flows, held[1], flow):
            return
    text = MESSAGES[RULE_ORPHAN_ROW].format(clave=key, flow_label=flow_label)
    await queue_admin_alert(conn, profiles, RULE_ORPHAN_ROW, text, invoice_id=invoice_id)


async def queue_row_check(conn: AsyncConnection[Any], invoice_id: int) -> None:
    """Queue the step that settles invoice_id's pending row, when it has one (R-5.9, D251).

    Called in the transaction that cancels the invoice or queues its next fetch. Does not commit.
    """
    if await pending_row(conn, invoice_id) is not None:
        await enqueue(conn, invoice_id, FILE_PENDING_STEP)


async def release_if_stale(
    conn: AsyncConnection[Any],
    profiles: Mapping[str, Profile],
    flows: Mapping[str, Flow],
    invoice_id: int,
    current: tuple[str | None, str | None] | None,
) -> None:
    """Release the pending row that no longer matches its invoice (BR-D30).

    ``current`` is the invoice's (key, flow name), or None once it is cancelled. The row stays
    while the key is the same and the flow writes to the same sheet. Does not commit.
    """
    row = await pending_row(conn, invoice_id)
    if row is None:
        return
    stored_key, stored_flow = row
    if current is not None and current[0] == stored_key and same_sheet(flows, current[1], stored_flow):
        return
    label = flows[stored_flow].label if stored_flow in flows else stored_flow
    await release_orphan_row(conn, profiles, flows, invoice_id, row, label)
