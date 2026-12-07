"""The admin's Perunio notices and what their buttons do (R-S13, BR-F24..BR-F28).

Each notice goes to the admins once per event, never to the sender of an invoice. A button press
lifts the skip flag and sends the newest key invoice that stopped on the block back to the fetch.
"""

from __future__ import annotations

import logging
from collections.abc import Collection, Mapping
from typing import Any, Final

from psycopg import AsyncConnection

from invoicebot.channels.base import Button, InboundMessage
from invoicebot.config.models import Profile
from invoicebot.pipeline.fetch_key import retry_key_fetch
from invoicebot.pipeline.key_data import KEY_DATA
from invoicebot.pipeline.outgoing import Addressee, queue_admin_alert, queue_message
from invoicebot.rules.messages_es import BUTTON_PROBE, BUTTON_RECHARGED, MESSAGES
from invoicebot.states import MANUAL_REQUIRED
from invoicebot.sunat.perunio_state import PerunioEvent, unskip

logger = logging.getLogger(__name__)

#: The prefix of the admin buttons' ids, ``s:<action>``.
PERUNIO_BUTTON_PREFIX: Final = "s:"
ACTION_RECHARGED: Final = "recharged"
ACTION_PROBE: Final = "probe"
_ACTIONS: Final = frozenset({ACTION_RECHARGED, ACTION_PROBE})
RULE_LOW_CREDITS: Final = "BR-F24"
RULE_QUOTA: Final = "BR-F25"
RULE_AUTH: Final = "BR-F26"
RULE_CHANGED: Final = "BR-F27"
RULE_RETRYING: Final = "BR-F28"
RULE_RETRYING_NONE: Final = "BR-F28_none"
_SOURCE: Final = "Perunio"
_RULE_OF_KIND: Final = {
    "low_credits": RULE_LOW_CREDITS,
    "quota": RULE_QUOTA,
    "auth": RULE_AUTH,
    "changed": RULE_CHANGED,
}
_BUTTON_OF_KIND: Final = {
    "quota": (ACTION_RECHARGED, BUTTON_RECHARGED),
    "auth": (ACTION_PROBE, BUTTON_PROBE),
    "changed": (ACTION_PROBE, BUTTON_PROBE),
}


def perunio_button_id(action: str) -> str:
    """Return the id of an admin Perunio button: ``s:<action>``."""
    return f"{PERUNIO_BUTTON_PREFIX}{action}"


def is_perunio_button(button_id: str) -> bool:
    """Return whether ``button_id`` is an admin Perunio button."""
    return button_id.startswith(PERUNIO_BUTTON_PREFIX)


async def queue_perunio_notice(
    conn: AsyncConnection[Any], event: PerunioEvent, *, profiles: Mapping[str, Profile]
) -> None:
    """Queue one Perunio event's notice to every admin (BR-F24..BR-F27); the caller owns the transaction."""
    rule_id = _RULE_OF_KIND[event.kind]
    text = MESSAGES[rule_id].format(credits=event.credits, threshold=event.threshold, source=_SOURCE)
    button = _BUTTON_OF_KIND.get(event.kind)
    buttons = [] if button is None else [Button(id=perunio_button_id(button[0]), title=button[1])]
    await queue_admin_alert(conn, profiles, rule_id, text, buttons=buttons)


async def _newest_blocked_key_invoice(conn: AsyncConnection[Any]) -> int | None:
    """Return the newest key invoice waiting in ``MANUAL_REQUIRED`` because of a block, or None."""
    cur = await conn.execute(
        """
        SELECT id FROM invoices
        WHERE state = %s AND flow_data_json->%s->>'blocked' IS NOT NULL
        ORDER BY id DESC LIMIT 1
        """,
        (MANUAL_REQUIRED, KEY_DATA),
    )
    row = await cur.fetchone()
    return None if row is None else int(row[0])


async def handle_perunio_press(
    conn: AsyncConnection[Any], msg: InboundMessage, button_id: str, admins: Collection[str]
) -> bool:
    """Run an ``s:<action>`` press: allow Perunio again and test it on a blocked key invoice (BR-F28).

    Only an admin's press counts; any other, or an unknown action, is logged and changes nothing.
    Returns whether the press ran. The caller owns the transaction.
    """
    action = button_id.removeprefix(PERUNIO_BUTTON_PREFIX)
    if msg.profile_id not in admins or action not in _ACTIONS:
        logger.info("ignored perunio button", extra={"profile_id": msg.profile_id})
        return False
    await unskip(conn)
    addressee = Addressee(msg.channel, msg.profile_id)
    invoice_id = await _newest_blocked_key_invoice(conn)
    if invoice_id is not None and await retry_key_fetch(conn, invoice_id, MANUAL_REQUIRED):
        text = MESSAGES[RULE_RETRYING].format(id=invoice_id)
        await queue_message(conn, addressee, text, invoice_id=invoice_id, rule_id=RULE_RETRYING)
    else:
        await queue_message(conn, addressee, MESSAGES[RULE_RETRYING_NONE], rule_id=RULE_RETRYING_NONE)
    return True
