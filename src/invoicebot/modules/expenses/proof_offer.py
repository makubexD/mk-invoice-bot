"""A file sent right after GA-664, without its button, may be the payment proof (R-G69, R-G54)."""

from __future__ import annotations

import re
from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import Any, Final

from psycopg import AsyncConnection

from invoicebot.channels.base import InboundMessage
from invoicebot.kernel.registry import FileOffer, ModuleContext, TaskContext
from invoicebot.modules.expenses import capture_proof, changes, expenses, screens_attach
from invoicebot.modules.expenses.records import Expense
from invoicebot.modules.expenses.screens import PREFIX, Seams

Conn = AsyncConnection[Any]

OFFER: Final = capture_proof.OFFER
_PROOF_KIND: Final = capture_proof.PROOF_KIND
_BUTTON: Final = re.compile(rf"{re.escape(PREFIX)}capproof_([0-9]{{1,18}})")

#: The newest row to a person, or their newest GA-664 row.
_NEWEST_SQL: Final = """
    SELECT payload_json, created_at
    FROM outbox
    WHERE "to" = %(person)s
      AND (
        NOT %(only_offer)s
        OR (payload_json->>'rule_id' = %(rule)s
            AND created_at <= %(before)s::timestamptz + interval '1 second')
      )
    ORDER BY id DESC
    LIMIT 1
"""


async def _expense_of(
    conn: Conn, person: str, *, last: bool, before: datetime | None = None
) -> tuple[Expense, Any] | None:
    """The expense of the person's newest row when it is GA-664 (or their newest GA-664 row), and its time."""
    cur = await conn.execute(
        _NEWEST_SQL, {"person": person, "only_offer": not last, "rule": OFFER, "before": before}
    )
    row = await cur.fetchone()
    if row is None or not isinstance(row[0], dict) or row[0].get("rule_id") != OFFER:
        return None
    for found in row[0].get("buttons") or ():
        match = _BUTTON.fullmatch(str(found.get("id", ""))) if isinstance(found, dict) else None
        if match is not None:
            expense = await expenses.get(conn, int(match.group(1)))
            return None if expense is None else (expense, row[1])
    return None


async def _expects_proof(conn: Conn, expense: Expense) -> bool:
    """Whether the expense is open and still expects an unfiled payment proof."""
    if expense.state == "cancelled":
        return False
    expected = changes.waiting(await expenses.documents(conn, expense.id))
    return any(document.kind == _PROOF_KIND for document in expected)


async def eligible(conn: Conn, msg: InboundMessage, window: timedelta) -> bool:
    """GA-664 is the last thing told to the sender, within ``window``, and its proof is still expected."""
    found = await _expense_of(conn, msg.profile_id, last=True)
    if found is None:
        return False
    expense, queued_at = found
    if msg.received_at - queued_at > window:
        return False
    return await _expects_proof(conn, expense)


async def recognise(task: TaskContext, msg: InboundMessage) -> Mapping[str, object] | None:
    """The values of the question: the expense number; None releases the file to capture."""
    async with task.transaction() as conn:
        found = await _expense_of(conn, msg.profile_id, last=False, before=msg.received_at)
        if found is None or not await _expects_proof(conn, found[0]):
            return None
        return {"number": found[0].number}


def build(seams: Seams) -> FileOffer:
    """The offer of the expenses module: a photo or PDF that may be the proof GA-664 asked for."""

    async def take(ctx: ModuleContext, msg: InboundMessage) -> None:
        found = await _expense_of(ctx.conn, ctx.person, last=False, before=msg.received_at)
        if found is None or not await _expects_proof(ctx.conn, found[0]) or not msg.attachments:
            await ctx.capture_file(msg)  # filed or dropped since the question: a receipt, as before
            return
        state = {
            **screens_attach.proof_state(found[0]),
            "file": {"channel": msg.channel, "attachment": msg.attachments[0].model_dump(mode="json")},
        }
        await screens_attach.take(ctx, seams, state)

    return FileOffer(
        recognise=recognise,
        take=take,
        question="GA-726",
        yes="GA-727",
        released="GA-729",
        record="",
        kinds=frozenset({"photo"}),
        capture_button="GA-728",
        eligible=eligible,
    )
