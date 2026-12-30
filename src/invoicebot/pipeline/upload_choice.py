"""The press of a BR-D14 button (D263, R-1.5).

An upload that no quote placed is left unlinked (or linked to the copy D262 cancelled). A tap
links it to the receipt chosen, or starts a new receipt from its PDF.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any, Final

from psycopg import AsyncConnection

from invoicebot.channels.base import InboundMessage
from invoicebot.pipeline.bare_pdf import RULE_AMBIGUOUS_UPLOAD, hand_pdf_to_fetching
from invoicebot.pipeline.fetch_key import take_key_upload
from invoicebot.pipeline.outgoing import Addressee, queue_message
from invoicebot.pipeline.steps import ATTACH_STEP
from invoicebot.pipeline.upload_choice_buttons import OTHER_RECEIPT, PRESS, can_start_receipt
from invoicebot.queue.jobs import enqueue
from invoicebot.rules.messages_es import MESSAGES
from invoicebot.store.messages import link_message_to_invoice, list_fetching_invoices, list_open_invoices

#: Rule that answers a tap whose upload is no longer waiting (D263).
RULE_UPLOAD_GONE: Final = "BR-D32"
_UPLOAD_KINDS: Final = ("pdf", "xml")

type StartReceipt = Callable[[AsyncConnection[Any], InboundMessage], Awaitable[object]]


async def _pending_upload(conn: AsyncConnection[Any], profile_id: str) -> InboundMessage | None:
    """Return the profile's newest upload if it still waits for a choice, else None (D263).

    Only the newest upload counts: an older one was never asked about, or was placed since.
    It waits when it is unlinked, or linked to the copy D262 cancelled with BR-D14.
    """
    cur = await conn.execute(
        """
        SELECT m.payload_json,
               m.invoice_id IS NULL OR EXISTS (SELECT 1 FROM invoices AS i
                   WHERE i.id = m.invoice_id AND i.state = 'CANCELLED' AND i.rule_id = %s)
        FROM messages AS m
        WHERE m.profile_id = %s AND m.kind = ANY(%s)
        ORDER BY m.received_at DESC, m.external_id DESC LIMIT 1
        """,
        (RULE_AMBIGUOUS_UPLOAD, profile_id, list(_UPLOAD_KINDS)),
    )
    row = await cur.fetchone()
    return InboundMessage.model_validate(row[0]) if row is not None and row[1] else None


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
    if target == OTHER_RECEIPT:
        if not can_start_receipt(pending.attachments):
            await _say_gone(conn, msg)
            return
        await start_receipt(conn, pending)
        return
    if target in {invoice[0] for invoice in await list_fetching_invoices(conn, msg.profile_id)}:
        if not await hand_pdf_to_fetching(conn, pending, target):
            await _say_gone(conn, msg)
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
