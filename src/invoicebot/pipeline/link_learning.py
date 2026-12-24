"""Count a learned link's proofs, tell the admins and take the owner's veto (BR-S12, D254)."""

from __future__ import annotations

import logging
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from psycopg import AsyncConnection

from invoicebot.channels.base import Button, InboundMessage
from invoicebot.config.models import Profile
from invoicebot.fetchers.link_template import FollowedLink
from invoicebot.pipeline.outgoing import Addressee, queue_admin_alert, queue_message
from invoicebot.rules.messages_es import BUTTON_REJECT, MESSAGES, UNKNOWN_ISSUER
from invoicebot.store import learned_links
from invoicebot.store.learned_links import Proof

logger = logging.getLogger(__name__)

#: The admins' notice that a receipt's own QR link was learned, and the rule of every text here (BR-S12).
RULE_LINK_LEARNED = "BR-S12"
#: The admins' notice when a second receipt approves the link (BR-S12).
MESSAGE_APPROVED = "BR-S12_approved"
#: The admins' notice when the link got the files and nothing was saved (BR-S12).
MESSAGE_FOUND = "BR-S12_found"
#: The owner's answer after [Rechazar] (BR-S12).
MESSAGE_REJECTED = "BR-S12_rejected"
#: The owner's answer when the issuer's links were already rejected (BR-S12).
MESSAGE_DECIDED = "BR-S12_decided"

#: The veto's button id starts with it; no other button id does.
BUTTON_ID_PREFIX = "q"
BUTTON_NO_SUFFIX = "no"
#: The whole id of the veto press: ``q<ruc>:no`` (D254).
_PRESS_PATTERN = rf"{BUTTON_ID_PREFIX}([0-9]{{11}}):{BUTTON_NO_SUFFIX}"

#: The notice each proof sends; a proof that is not here tells nothing.
_NOTICES: dict[Proof, str] = {
    Proof.LEARNED: RULE_LINK_LEARNED,
    Proof.APPROVED: MESSAGE_APPROVED,
    Proof.OTHER: MESSAGE_FOUND,
}


@dataclass(frozen=True)
class FoundByLink:
    """A receipt whose files came from its own QR link; ``receipt`` is its ``tipo-serie-numero``."""

    invoice_id: int
    ruc_emisor: int
    razon_social: str | None
    receipt: str
    link: FollowedLink


def is_link_press(button_id: str) -> bool:
    """Whether ``button_id`` is the veto of an issuer's QR links (BR-S12)."""
    return re.fullmatch(_PRESS_PATTERN, button_id) is not None


async def record_found(
    conn: AsyncConnection[Any], profiles: Mapping[str, Profile], found: FoundByLink
) -> None:
    """Count the receipt as a proof of its link's template and tell the admins (BR-S12, D254).

    A link with no template is only reported. A first proof, an approval, an
    approved template written another way and files from a link the saved
    template is not changed for each have their notice, with [Rechazar]; a
    receipt already counted, an approved template's own link and a veto tell
    nothing. The caller owns the transaction.
    """
    message = await _notice(conn, found)
    if message is None:
        return
    text = MESSAGES[message].format(
        razon_social=found.razon_social or UNKNOWN_ISSUER,
        ruc_emisor=found.ruc_emisor,
        id=found.invoice_id,
        host=found.link.host,
    )
    veto = Button(id=f"{BUTTON_ID_PREFIX}{found.ruc_emisor}:{BUTTON_NO_SUFFIX}", title=BUTTON_REJECT)
    await queue_admin_alert(
        conn, profiles, RULE_LINK_LEARNED, text, buttons=(veto,), invoice_id=found.invoice_id
    )


async def _notice(conn: AsyncConnection[Any], found: FoundByLink) -> str | None:
    """Record the proof, when the link has a template, and return the notice it sends, or None."""
    template = found.link.template
    if template is None:
        return MESSAGE_FOUND
    proof = await learned_links.record_proof(
        conn, found.ruc_emisor, template.model_dump_json(), found.receipt
    )
    return _NOTICES.get(proof)


async def handle_press(conn: AsyncConnection[Any], msg: InboundMessage, owner_profile: str | None) -> None:
    """Take the owner's [Rechazar] on an issuer's QR links (BR-S12, D254).

    Only the owner's press counts: a malformed id or any other profile is logged
    and changes nothing. The veto answers BR-S12_rejected, and BR-S12_decided
    when it was already set. The caller owns the transaction.
    """
    match = None if msg.button_id is None else re.fullmatch(_PRESS_PATTERN, msg.button_id)
    if match is None or msg.profile_id != owner_profile:
        logger.info("ignored BR-S12 press", extra={"profile_id": msg.profile_id})
        return
    ruc_emisor = int(match.group(1))
    message = MESSAGE_REJECTED if await learned_links.reject(conn, ruc_emisor) else MESSAGE_DECIDED
    await queue_message(
        conn,
        Addressee(msg.channel, msg.profile_id),
        MESSAGES[message].format(ruc_emisor=ruc_emisor),
        rule_id=RULE_LINK_LEARNED,
    )
