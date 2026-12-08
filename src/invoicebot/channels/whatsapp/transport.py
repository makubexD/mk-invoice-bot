"""Deliver WhatsApp outbox rows, paying for nothing unless the admin allows it (R-1.10, E-D220).

Free-form messages and documents are only allowed inside the customer service window. Outside it, or
when Meta answers that it has just closed (PT-4), an approved template goes out only while paid
templates are switched on and one covers the message. Otherwise the row raises ``OutsideWindow``, so
the outbox moves it to another channel or holds it (BR-S04). A failure that no retry can fix (no
number for the recipient, a missing or oversized document, a permanent Meta error code) raises
``PermanentSendError``, so the outbox kills the row at once. The window is read on its own pooled
connection, never inside a transaction held across the HTTP call. With a ``Holder``, a module message that
finds the window closed is kept and announced instead (R-Q8).
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from enum import Enum, auto
from pathlib import Path
from typing import Any, Protocol

from invoicebot.channels.base import Document, OutboundMessage
from invoicebot.channels.documents import read_document
from invoicebot.channels.whatsapp.client import WhatsAppClient, WhatsAppError, WindowExpired
from invoicebot.channels.whatsapp.payloads import (
    BUTTONS_MAX_COUNT,
    buttons_payload,
    document_payload,
    list_payload,
    template_payload,
    text_payload,
)
from invoicebot.config.models import ChannelTemplates, WhatsAppChannel
from invoicebot.queue.outbox import (
    OutboxRow,
    OutsideWindow,
    PermanentSendError,
    SendLater,
    Transport,
)
from invoicebot.queue.retry import RULE_TOKEN_REJECTED, TOKEN_RETRY_DELAY
from invoicebot.rules.messages_es import LIST_BUTTON
from invoicebot.store.db import Pool
from invoicebot.store.invoices import window_open
from invoicebot.store.whatsapp_ids import unnumbered_user_id

logger = logging.getLogger(__name__)

#: Meta error codes no retry can fix: invalid parameter, parameter value invalid,
#: message undeliverable, unsupported message type, message type that takes no user id.
PERMANENT_META_CODES = frozenset({100, 131009, 131026, 131051, 131062})

#: Rules whose out-of-window message has an approved template, used when paid (R-1.10, BR-S04).
TEMPLATE_SLOT_BY_RULE: dict[str, str] = {
    "BR-F07": "manual_required",
    "BR-F12": "resume_notice",
    "BR-D16": "completion",
    "BR-D17": "completion",
    "BR-D18": "completion",
    "BR-S08": "pending_user_reminder",
    "BR-S04": "admin_alert",
    "BR-O01": "admin_alert",
    "BR-D01_admin": "admin_alert",
    "BR-D03_admin": "admin_alert",
    "BR-E08_admin": "admin_alert",
    "BR-S03_admin": "admin_alert",
    "BR-V02_admin": "admin_alert",
    "BR-V06_admin": "admin_alert",
    "GAP_admin": "admin_alert",
    "GAP_DIGEST_admin": "admin_alert",
    "BR-O02": "admin_alert",
    "BR-O03": "admin_alert",
    "BR-O04": "admin_alert",
    "BR-O05": "admin_alert",
    "BR-D05": "admin_alert",
}

#: Meta caps one template body parameter at 1024 characters.
TEMPLATE_PARAM_MAX_CHARS = 1024

#: A rejected channel token: Meta's status and error code for an expired or invalid token (BR-O03).
TOKEN_REJECTED_STATUS = 401
TOKEN_REJECTED_CODE = 190

#: A template answer worth another try; any other refusal means Meta will not take it.
RATE_LIMITED_STATUS = 429
SERVER_ERROR_STATUS = 500

#: Meta's document cap in bytes (D194).
DOCUMENT_MAX_BYTES = 100 * 1024 * 1024


@dataclass(frozen=True)
class PaidTemplates:
    """The channel's approved templates and whether the admin allows paying for them now (E-D220)."""

    channel: WhatsAppChannel
    enabled: Callable[[], bool]


@dataclass(frozen=True)
class Window:
    """A recipient's 24-hour window: whether it is open, and when they last wrote."""

    is_open: bool
    last_inbound_at: datetime | None


class Held(Enum):
    """What is left to do for a row that was kept instead of sent."""

    ANNOUNCE = auto()
    DONE = auto()


class Holder(Protocol):
    """Keeps the messages that wait for the recipient to write again (R-Q8).

    A kept message is never sent by the transport: the holder queues it anew when the person writes.
    """

    button_id: str
    template_name: str
    template_language: str

    def covers(self, message: OutboundMessage) -> bool:
        """Whether this message waits when the window is closed."""
        ...

    async def window(self, recipient: str) -> Window:
        """Return the recipient's window as it is now."""
        ...

    async def lookup(self, outbox_id: int) -> Held | None:
        """Return what a kept row still needs, or None when the row was never kept."""
        ...

    async def hold(
        self, outbox_id: int, recipient: str, message: OutboundMessage, seen: datetime | None
    ) -> bool:
        """Keep the message once per row; return False, keeping nothing, if they wrote after ``seen``."""
        ...

    async def announced(self, recipient: str) -> None:
        """Remember that the recipient has been told, until they write."""
        ...


def template_slot(msg: OutboundMessage) -> str | None:
    """Return the configured slot for ``msg``: its own template, else its rule's."""
    if msg.template is not None:
        return msg.template
    if msg.rule_id is None:
        return None
    return TEMPLATE_SLOT_BY_RULE.get(msg.rule_id)


#: Where to write to a profile now: a phone number, a user id, or None.
AddressOf = Callable[[str], Awaitable[str | None]]


def address_book(pool: Pool, numbers: Mapping[str, str], exists: Callable[[str], bool]) -> AddressOf:
    """Return the profile's number, else the user id linked to a profile that ``exists`` (E-D214).

    It is read at every attempt, so a retry follows a link made after the message was queued.
    """

    async def address_of(profile_id: str) -> str | None:
        number = numbers.get(profile_id)
        if number is not None or not exists(profile_id):
            return number
        async with pool.connection() as conn:
            return await unnumbered_user_id(conn, profile_id)

    return address_of


def make_transport(
    client: WhatsAppClient,
    pool: Pool,
    *,
    address_of: AddressOf,
    data_dir: Path,
    paid: PaidTemplates,
    on_token_rejected: Callable[[], Awaitable[None]],
) -> Transport:
    """Build the outbox transport that delivers one WhatsApp message per row (R-1.10, PT-4).

    The returned id is Meta's message id, or None when Meta's answer carried
    none, which the outbox stores as the row's ``channel_message_id`` (D102).
    A rejected token awaits ``on_token_rejected`` so the owner is alerted, then
    reschedules the row instead of failing it (BR-O03). ``paid`` is asked at each
    send; a document is read from under ``data_dir`` (D194).
    """

    async def transport(row: OutboxRow) -> str | None:
        msg = OutboundMessage.model_validate(row.payload)
        to = await address_of(row.to)
        if to is None:
            raise PermanentSendError(f"no WhatsApp address for {row.to}")
        document = msg.document
        if await _recipient_window_open(pool, msg, row.to):
            try:
                if document is not None:
                    message_id = await _document_message_id(
                        client, msg, document, to, data_dir, on_token_rejected
                    )
                else:
                    message_id = await _send(client, _free_form_payload(to, msg), on_token_rejected)
                return _channel_message_id(row, message_id)
            except WindowExpired:
                pass
        # A template carries no document.
        payload = _paid_payload(paid, msg, to) if document is None else None
        if payload is None:
            raise OutsideWindow
        try:
            return _channel_message_id(row, await _send(client, payload, on_token_rejected))
        except WhatsAppError as exc:
            if exc.status >= SERVER_ERROR_STATUS or exc.status == RATE_LIMITED_STATUS:
                raise
            logger.warning("outbox row %d: Meta refused the template, code %s", row.id, exc.code)
            raise OutsideWindow from exc
        except PermanentSendError as exc:
            logger.warning("outbox row %d: Meta refused the template: %s", row.id, exc)
            raise OutsideWindow from exc

    return transport


def holding_transport(
    inner: Transport,
    client: WhatsAppClient,
    holder: Holder,
    *,
    address_of: AddressOf,
    on_token_rejected: Callable[[], Awaitable[None]],
) -> Transport:
    """Wrap ``inner`` so a message the holder covers waits for the window instead of failing (R-Q8).

    Documents, uncovered messages and unknown recipients go to ``inner`` unchanged.
    """

    async def transport(row: OutboxRow) -> str | None:
        msg = OutboundMessage.model_validate(row.payload)
        to = await address_of(row.to)
        if to is None or msg.document is not None or not holder.covers(msg):
            return await inner(row)
        if await holder.lookup(row.id) is None:

            async def free_form() -> str | None:
                message_id = await _send(client, _free_form_payload(to, msg), on_token_rejected)
                return _channel_message_id(row, message_id)

            message_id = await _send_or_keep(holder, row, msg, free_form)
            if message_id is not None:
                return message_id
        if await holder.lookup(row.id) is Held.ANNOUNCE:
            notice = template_payload(
                to, holder.template_name, holder.template_language, [], quick_reply=holder.button_id
            )
            await _send(client, notice, on_token_rejected)
            await holder.announced(row.to)
        return None

    return transport


async def _send_or_keep(
    holder: Holder,
    row: OutboxRow,
    msg: OutboundMessage,
    free_form: Callable[[], Awaitable[str | None]],
) -> str | None:
    """Send inside the window; otherwise keep the message and return None (R-Q8).

    If the person writes while this decides, the message is sent: their release has already run.
    """
    window = await holder.window(row.to)
    if window.is_open:
        try:
            return await free_form()
        except WindowExpired:
            pass
    kept = msg.model_copy(update={"text": _caption(msg), "links": []})
    if await holder.hold(row.id, row.to, kept, window.last_inbound_at):
        return None
    return await free_form()


async def _document_message_id(
    client: WhatsAppClient,
    msg: OutboundMessage,
    document: Document,
    to: str,
    data_dir: Path,
    on_token_rejected: Callable[[], Awaitable[None]],
) -> str | None:
    """Upload ``document`` and send it with the message text as its caption (D194)."""
    data = await read_document(document, data_dir, DOCUMENT_MAX_BYTES)
    media_id = await _deliver(
        lambda: client.upload_media(data, document.filename, document.mime), on_token_rejected
    )
    return await _send(
        client,
        document_payload(to, media_id, document.filename, _caption(msg)),
        on_token_rejected,
    )


async def _send(
    client: WhatsAppClient,
    payload: dict[str, Any],
    on_token_rejected: Callable[[], Awaitable[None]],
) -> str | None:
    """Send one payload and return Meta's message id (R-11.5, BR-O03).

    A permanent Meta code fails at once; a rejected token alerts and waits for
    the token to be renewed instead.
    """
    return await _deliver(lambda: client.send(payload), on_token_rejected)


async def _deliver[T](
    call: Callable[[], Awaitable[T]],
    on_token_rejected: Callable[[], Awaitable[None]],
) -> T:
    """Run one Graph call and map its failure to a reschedule or a permanent error (BR-O03, R-11.5).

    Both the upload and the send go through here, so a rejected token alerts and
    waits in exactly the same way for either call.
    """
    try:
        return await call()
    except WhatsAppError as exc:
        if exc.status == TOKEN_REJECTED_STATUS or exc.code == TOKEN_REJECTED_CODE:
            await on_token_rejected()
            raise SendLater(TOKEN_RETRY_DELAY, RULE_TOKEN_REJECTED) from exc
        if exc.code in PERMANENT_META_CODES:
            raise PermanentSendError(f"WhatsApp API error {exc.status}: code {exc.code}") from None
        raise


def _channel_message_id(row: OutboxRow, message_id: str | None) -> str | None:
    """Return the delivered row's message id, warning with the row id only when there is none."""
    if message_id is None:
        logger.warning("outbox row %d was delivered without a channel message id", row.id)
    return message_id


async def _recipient_window_open(pool: Pool, msg: OutboundMessage, recipient: str) -> bool:
    """Read the recipient's 24-hour window without holding a transaction (R-1.10).

    The window belongs to whoever receives the row, not to the profile the
    message is about: an admin alert goes to the admin's window.
    """
    async with pool.connection() as conn:
        return await window_open(conn, msg.channel, recipient)


def _free_form_payload(to: str, msg: OutboundMessage) -> dict[str, Any]:
    """Build the in-window payload: a list (many or described buttons), buttons, else text."""
    text = _caption(msg)
    if len(msg.buttons) > BUTTONS_MAX_COUNT or any(button.description for button in msg.buttons):
        return list_payload(to, text, LIST_BUTTON, msg.buttons)
    if msg.buttons:
        return buttons_payload(to, text, msg.buttons)
    return text_payload(to, text)


def _caption(msg: OutboundMessage) -> str:
    """Return the text, then one line per link, for a text body or a document caption (D194)."""
    links = _link_lines(msg)
    return f"{msg.text}\n{links}" if links else msg.text


def _link_lines(msg: OutboundMessage) -> str:
    """Return one ``title: url`` line per link, or an empty string when there are none (D194)."""
    return "\n".join(f"{link.title}: {link.url}" for link in msg.links)


def _paid_payload(paid: PaidTemplates, msg: OutboundMessage, to: str) -> dict[str, Any] | None:
    """Return the template to pay for, or None when paying is off or no template covers ``msg``."""
    if not paid.enabled():
        return None
    name = _template_name(paid.channel.templates, msg)
    if not name:
        return None
    return template_payload(to, name, paid.channel.template_language, [_template_parameter(msg)])


def _template_name(templates: ChannelTemplates, msg: OutboundMessage) -> str:
    """Return the configured template name of ``msg``, or an empty string."""
    slot = template_slot(msg)
    return str(getattr(templates, slot, "")) if slot is not None else ""


def _template_parameter(msg: OutboundMessage) -> str:
    """Fit the message text and its link lines into one template body parameter (D194).

    Meta rejects newlines, tabs and runs of more than four spaces, so every
    whitespace run is collapsed to one space. The link lines are kept whole and
    only the text is truncated, to the room the links leave.
    """
    links = " ".join(_link_lines(msg).split())
    if not links:
        return " ".join(msg.text[:TEMPLATE_PARAM_MAX_CHARS].split())
    room = max(TEMPLATE_PARAM_MAX_CHARS - len(links) - 1, 0)
    text = " ".join(msg.text[:room].split())
    return f"{text} {links}" if text else links
