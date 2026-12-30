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
from invoicebot.pipeline.portal_offer import RULE_PORTAL_OFFER, ask_portal
from invoicebot.pipeline.questions import RULE_DOCS_NEEDED
from invoicebot.pipeline.teach import RULE_ASK_PORTAL, RULE_PORTAL_CHECKING
from invoicebot.queue.outbox import last_text
from invoicebot.rules.messages_es import MESSAGES
from invoicebot.states import FETCHING_DOCS, MANUAL_REQUIRED
from invoicebot.store.flow_b import end_perunio_choice
from invoicebot.store.invoices import clear_editing, editing_field, load_reading, set_state


async def send_pdf(
    conn: AsyncConnection[Any],
    invoice_id: int,
    msg: InboundMessage,
    _press: ButtonPress,
    _laptop_flows: frozenset[str],
) -> tuple[Path, ...]:
    """Move the invoice to MANUAL_REQUIRED and ask the sender for the PDF (BR-F13, D189).

    The press keeps the pin until the guard passes, so a pinned field makes it stale; a plain
    [Editar] pin ends here (D90, D215).
    """
    if not await _still_asks_docs(conn, invoice_id, msg):
        return ()
    await clear_editing(conn, invoice_id)
    await set_state(conn, invoice_id, MANUAL_REQUIRED, rule_id=RULE_DOCS_NEEDED, expected=FETCHING_DOCS)
    await end_perunio_choice(conn, invoice_id)  # an unfinished chosen call keeps no press (R-S5)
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
    """Offer the issuer's portal as BR-F14, or ask for it as BR-F02 (BR-F13, BR-F14, BR-F02, D189).

    An invoice already asked about its portal answers BR-S02 instead, so a second press neither
    checks the portal again nor queues another job (D215).
    """
    if not await _still_asks_docs(conn, invoice_id, msg):
        return ()
    if await asked_portal(conn, invoice_id):
        await _stale(conn, invoice_id, msg)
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
    await _stale(conn, invoice_id, msg)
    return False


async def asked_portal(conn: AsyncConnection[Any], invoice_id: int) -> bool:
    """Return whether the invoice already got BR-F14_checking, BR-F14 or BR-F02 (BR-F14, BR-F02, D215)."""
    for rule_id in (RULE_PORTAL_CHECKING, RULE_PORTAL_OFFER, RULE_ASK_PORTAL):
        if await last_text(conn, invoice_id, rule_id) is not None:
            return True
    return False


async def _stale(conn: AsyncConnection[Any], invoice_id: int, msg: InboundMessage) -> None:
    """Answer BR-S02 for a BR-F13 button that no longer applies (BR-S02)."""
    await queue_stale(conn, Addressee(msg.channel, msg.profile_id), invoice_id, FETCHING_DOCS)
