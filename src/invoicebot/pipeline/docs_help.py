"""The actions behind BR-F13's buttons (D189).

Each answers once BR-F13 was sent for the invoice, unless a field is pinned by
BR-E09; a press for an invoice that was never asked BR-F13, or while a field is
asked, is stale (BR-S02). A summary reposted after BR-F13 no longer makes its
buttons stale (D215).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from psycopg import AsyncConnection

from invoicebot.channels.base import ButtonPress, InboundMessage
from invoicebot.pipeline.outgoing import Addressee, queue_message, queue_stale
from invoicebot.pipeline.portal_offer import ask_portal
from invoicebot.pipeline.questions import RULE_DOCS_NEEDED
from invoicebot.queue.outbox import last_text
from invoicebot.rules.messages_es import MESSAGES
from invoicebot.states import FETCHING_DOCS, MANUAL_REQUIRED
from invoicebot.store.invoices import editing_field, load_reading, set_state


async def send_pdf(
    conn: AsyncConnection[Any],
    invoice_id: int,
    msg: InboundMessage,
    _press: ButtonPress,
    _laptop_flows: frozenset[str],
) -> tuple[Path, ...]:
    """Move the invoice to MANUAL_REQUIRED and ask the sender for the PDF (BR-F13, D189)."""
    if not await _still_asks_docs(conn, invoice_id, msg):
        return ()
    await set_state(conn, invoice_id, MANUAL_REQUIRED, rule_id=RULE_DOCS_NEEDED, expected=FETCHING_DOCS)
    await queue_message(
        conn,
        Addressee(msg.channel, msg.profile_id),
        MESSAGES["BR-F13_upload"],
        invoice_id=invoice_id,
        rule_id=RULE_DOCS_NEEDED,
    )
    return ()


async def wait_mail(
    conn: AsyncConnection[Any],
    invoice_id: int,
    msg: InboundMessage,
    _press: ButtonPress,
    _laptop_flows: frozenset[str],
) -> tuple[Path, ...]:
    """Tell the sender the bot keeps waiting for the mail, changing no state (BR-F13, D189)."""
    if not await _still_asks_docs(conn, invoice_id, msg):
        return ()
    await queue_message(
        conn,
        Addressee(msg.channel, msg.profile_id),
        MESSAGES["BR-F13_wait"],
        invoice_id=invoice_id,
        rule_id=RULE_DOCS_NEEDED,
    )
    return ()


async def teach_portal(
    conn: AsyncConnection[Any],
    invoice_id: int,
    msg: InboundMessage,
    _press: ButtonPress,
    _laptop_flows: frozenset[str],
) -> tuple[Path, ...]:
    """Offer the issuer's portal as BR-F14, or ask for it as BR-F02 (BR-F13, BR-F14, BR-F02, D189)."""
    if not await _still_asks_docs(conn, invoice_id, msg):
        return ()
    reading = await load_reading(conn, invoice_id)
    if reading is None:
        raise RuntimeError(f"invoice {invoice_id} has no reading")
    await ask_portal(conn, Addressee(msg.channel, msg.profile_id), invoice_id, reading)
    return ()


async def _still_asks_docs(conn: AsyncConnection[Any], invoice_id: int, msg: InboundMessage) -> bool:
    """Return whether BR-F13 was sent and no field is asked, else answer BR-S02 (BR-S02, D189, D215)."""
    if (
        await last_text(conn, invoice_id, RULE_DOCS_NEEDED) is not None
        and await editing_field(conn, invoice_id) is None
    ):
        return True
    await queue_stale(conn, Addressee(msg.channel, msg.profile_id), invoice_id, FETCHING_DOCS)
    return False
