"""[🔗 Enseñar el portal] on the portal gap alert: teach a store with no receipt question open (D276).

The alert of a PORTAL_MISSING gap carries the button. A press by an admin whose store has no
approved link asks for the link and remembers the store; the admin's next typed link goes through
:func:`teach.teach`, the same check and the same owner approval as ``/portal`` and BR-F02. A press
for a store that already has an approved link answers ``BR-S06_known``. The caller owns the
transaction in every function.
"""

from __future__ import annotations

import logging
import re
from typing import Any

from psycopg import AsyncConnection

from invoicebot.channels.base import InboundMessage
from invoicebot.net.taught_url import TaughtUrlError, https_form, looks_like_url
from invoicebot.pipeline.gap_teach_button import BUTTON_PREFIX
from invoicebot.pipeline.outgoing import Addressee, queue_message
from invoicebot.pipeline.teach import RULE_KNOWN, RULE_TEACH, STATE_APPROVED, TeachContext, TeachSetup, teach
from invoicebot.rules.messages_es import MESSAGES, UNKNOWN_ISSUER
from invoicebot.store import learned_links, padron, portal_teach_asks, taught_links

logger = logging.getLogger(__name__)

_PRESS_PATTERN = rf"{BUTTON_PREFIX}([0-9]{{11}})"
#: The rule of the ask and its retry; no invoice is attached, so no invoice question hides behind it (D276).
RULE_ASK = "BR-F15"
MESSAGE_ASK = "BR-F15_gap"
MESSAGE_RETRY = "BR-F15_gap_retry"


async def handle_press(conn: AsyncConnection[Any], msg: InboundMessage, setup: TeachSetup) -> None:
    """Ask the pressing admin for the store's link, or say it is known already (D276).

    A malformed id, or a press by a profile that is no admin, is logged and changes nothing.
    """
    match = None if msg.button_id is None else re.fullmatch(_PRESS_PATTERN, msg.button_id)
    profile = setup.profiles.get(msg.profile_id)
    if match is None or profile is None or not profile.admin:
        logger.info("ignored gap teach press", extra={"profile_id": msg.profile_id})
        return
    ruc = int(match.group(1))
    addressee = Addressee(msg.channel, msg.profile_id)
    existing = await taught_links.get(conn, ruc)
    learned = await learned_links.get(conn, ruc)
    if (existing is not None and existing.state == STATE_APPROVED) or (
        learned is not None and learned.state == learned_links.APPROVED
    ):
        await queue_message(conn, addressee, MESSAGES[RULE_KNOWN], rule_id=RULE_TEACH)
        return
    await portal_teach_asks.save(conn, msg.profile_id, ruc)
    name = (await padron.names(conn, [str(ruc)])).get(str(ruc)) or UNKNOWN_ISSUER
    await queue_message(
        conn, addressee, MESSAGES[MESSAGE_ASK].format(razon_social=name, ruc_emisor=ruc), rule_id=RULE_ASK
    )


async def answer(conn: AsyncConnection[Any], setup: TeachSetup, msg: InboundMessage) -> bool:
    """Take the admin's typed link for the store of their press, and return True when it did (D276).

    Only a link typed within an hour of the press counts. A link the guard refuses repeats the
    ask and keeps it; an accepted one goes through :func:`teach.teach` and ends the ask.
    """
    profile = setup.profiles.get(msg.profile_id)
    if profile is None or not profile.admin or not looks_like_url(msg.text):
        return False
    ruc = await portal_teach_asks.get(conn, msg.profile_id)
    if ruc is None:
        return False
    addressee = Addressee(msg.channel, msg.profile_id)
    name = (await padron.names(conn, [str(ruc)])).get(str(ruc))
    ctx = TeachContext(setup.profiles, setup.owner_profile, addressee, setup.resolver)
    try:
        await teach(conn, ctx, ruc, name, https_form(msg.text))
    except TaughtUrlError:
        await queue_message(conn, addressee, MESSAGES[MESSAGE_RETRY], rule_id=RULE_ASK)
        return True
    await portal_teach_asks.delete(conn, msg.profile_id)
    return True
