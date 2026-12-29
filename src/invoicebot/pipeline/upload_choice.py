"""The press of a BR-D14 button (D263, R-1.5).

An upload that no quote placed is left unlinked (or linked to the copy D262 cancelled). A tap
links it to the receipt chosen, or starts a new receipt from its PDF.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any, Final

from psycopg import AsyncConnection

from invoicebot.channels.base import InboundMessage
from invoicebot.pipeline.fetch_key import take_key_upload
from invoicebot.pipeline.outgoing import Addressee, queue_message
from invoicebot.pipeline.steps import ATTACH_STEP
from invoicebot.pipeline.upload_choice_buttons import OTHER_RECEIPT, PRESS
from invoicebot.queue.jobs import enqueue
from invoicebot.rules.messages_es import MESSAGES
from invoicebot.store.messages import link_message_to_invoice, list_open_invoices

#: Rule that answers a tap whose upload is no longer waiting (D263).
RULE_UPLOAD_GONE: Final = "BR-D32"
_UPLOAD_KINDS: Final = ("pdf", "xml")
#: A rule of a copy D262 cancelled while it asked which receipt a PDF belongs to.
_ASKED_RULE: Final = "BR-D14"

type StartReceipt = Callable[[AsyncConnection[Any], InboundMessage], Awaitable[object]]


async def _pending_upload(conn: AsyncConnection[Any], profile_id: str) -> InboundMessage | None:
    """Return the profile's newest upload that waits for a choice, or None (D263).

    It is unlinked, or linked to the copy D262 cancelled with BR-D14.
    shortcut: the newest such upload is taken, not the one the pressed message asked about.
    """
    cur = await conn.execute(
        """
        SELECT payload_json FROM messages AS m
        WHERE profile_id = %s AND kind = ANY(%s)
          AND (m.invoice_id IS NULL
               OR EXISTS (SELECT 1 FROM invoices AS i
                          WHERE i.id = m.invoice_id AND i.state = 'CANCELLED' AND i.rule_id = %s))
        ORDER BY received_at DESC LIMIT 1
        """,
        (profile_id, list(_UPLOAD_KINDS), _ASKED_RULE),
    )
    row = await cur.fetchone()
    return None if row is None else InboundMessage.model_validate(row[0])


async def handle_upload_choice_press(
    conn: AsyncConnection[Any], msg: InboundMessage, button_id: str, start_receipt: StartReceipt
) -> None:
    """Run a BR-D14 button: give the upload to the receipt chosen, or start a new receipt (D263).

    ``start_receipt`` creates the receipt from a PDF message, as intake does for a dropped PDF.
    A tap with no upload waiting, a receipt no longer open, or "Es otro comprobante" for a
    message without a PDF, is answered with BR-D32 and changes nothing. The caller owns the
    transaction.
    """
    match = PRESS.fullmatch(button_id)
    pending = None if match is None else await _pending_upload(conn, msg.profile_id)
    if match is None or pending is None:
        await _say_gone(conn, msg)
        return
    target = int(match.group(1))
    kinds = {attachment.kind for attachment in pending.attachments}
    if target == OTHER_RECEIPT:
        if "pdf" not in kinds or "xml" in kinds:
            await _say_gone(conn, msg)
            return
        await start_receipt(conn, pending)
        return
    if target not in {invoice[0] for invoice in await list_open_invoices(conn, msg.profile_id)}:
        await _say_gone(conn, msg)
        return
    if await take_key_upload(conn, pending, target):
        return
    await link_message_to_invoice(conn, pending.channel, pending.external_id, target)
    await enqueue(conn, target, ATTACH_STEP)


async def _say_gone(conn: AsyncConnection[Any], msg: InboundMessage) -> None:
    """Tell the sender the file is no longer waiting for a choice (BR-D32)."""
    await queue_message(
        conn, Addressee(msg.channel, msg.profile_id), MESSAGES[RULE_UPLOAD_GONE], rule_id=RULE_UPLOAD_GONE
    )
