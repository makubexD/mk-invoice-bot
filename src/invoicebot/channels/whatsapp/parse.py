"""Parse Meta WhatsApp Cloud API webhooks into canonical messages (R-1.2, R-1.9).

The webhook body is untrusted: every entry, change and message is checked field
by field and a malformed one is skipped and counted rather than raised. Senders outside
the profile index are reported only through their keyed :func:`sender_hash` digest.

A sender is known by phone number (``from``) or, without one, by a business-scoped user
id (``from_user_id``) bound to a profile (E-D214). Names and usernames are never read.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Any

from invoicebot.channels.base import (
    INBOUND_TEXT_MAX_CHARS,
    Attachment,
    InboundMessage,
    JoinAsk,
    SharedCard,
    card_phone,
    clean_file_name,
    clean_name,
    shared_card,
    split_lines,
)
from invoicebot.channels.media_limits import document_kind, is_zip_document
from invoicebot.channels.profiles import ProfileIndex, sender_role
from invoicebot.channels.sender_hash import sender_hash
from invoicebot.channels.whatsapp.client import MEDIA_ID_PATTERN
from invoicebot.channels.whatsapp.payloads import BUTTON_ID_MAX_CHARS, USER_ID_PATTERN
from invoicebot.store.whatsapp_ids import Binding
from invoicebot.text import replace_unsafe_chars

_MAX_EPOCH_SECONDS = 253402300799  # 9999-12-31T23:59:59Z


@dataclass(frozen=True)
class CodeStart:
    """An unknown sender whose whole text is an invite or link code (E-D215)."""

    code: str = field(repr=False)
    user_id: str | None
    number: str | None
    external_id: str
    received_at: datetime
    digest: str


@dataclass(frozen=True)
class StalePress:
    """An unknown sender's button press: who pressed, and the message id that dedupes a redelivery."""

    address: str = field(repr=False)
    external_id: str


@dataclass(frozen=True)
class ParsedWebhook:
    """What one webhook call holds.

    ``unreadable`` has one entry per message that could not be read: the sender's digest,
    or None when it names no sender. ``learned`` are the bindings its messages teach.
    ``stale_presses`` are the unknown senders who pressed a button (R-K35).
    """

    messages: list[InboundMessage] = field(default_factory=list)
    unknown_senders: list[str] = field(default_factory=list)
    unreadable: list[str | None] = field(default_factory=list)
    learned: list[Binding] = field(default_factory=list)
    code_starts: list[CodeStart] = field(default_factory=list)
    join_asks: list[JoinAsk] = field(default_factory=list)
    stale_presses: list[StalePress] = field(default_factory=list, repr=False)


@dataclass(frozen=True)
class _Content:
    """The canonical fields one message type contributes."""

    text: str = ""
    attachments: list[Attachment] = field(default_factory=list)
    button_id: str | None = None
    refused_file: bool = False
    archive: Attachment | None = None
    shared_card: SharedCard | None = None


@dataclass(frozen=True)
class _Senders:
    """What identifies a sender and a role; ``bindings`` grows as the call teaches new ones."""

    index: ProfileIndex
    owner_profile: str
    admin_profiles: frozenset[str]
    sender_hash_key: str = field(repr=False)
    bindings: dict[str, Binding]
    #: Contact profile names by number and user id, read only for a request to join.
    names: Mapping[str, str]


#: Events about the chat, never answered.
_SERVICE_EVENTS = frozenset({"reaction", "system"})
#: Events that are no one writing to the bot.
_NOT_AN_ASK = _SERVICE_EVENTS | {"unsupported"}
#: Message types that are a press on a button the bot sent.
_PRESSES = frozenset({"interactive", "button"})
_PHONE = re.compile(r"[1-9][0-9]{7,14}")

type _Builder = Callable[[dict[str, Any]], _Content | None]


def parse_webhook(
    payload: dict[str, Any],
    index: ProfileIndex,
    *,
    owner_profile: str,
    admin_profiles: frozenset[str],
    sender_hash_key: str,
    bindings: Mapping[str, Binding] | None = None,
) -> ParsedWebhook:
    """Return the canonical messages of one webhook call, counting malformed items (R-1.2, R-1.9)."""
    senders = _Senders(
        index, owner_profile, admin_profiles, sender_hash_key, dict(bindings or {}), _profile_names(payload)
    )
    parsed = ParsedWebhook()
    for raw in _raw_messages(payload):
        if isinstance(raw, dict):
            _parse_message(raw, senders, parsed)
        else:
            parsed.unreadable.append(None)
    return parsed


def for_number(payload: dict[str, Any], phone_number_id: str) -> tuple[dict[str, Any], int]:
    """Return ``payload`` without the changes Meta addressed to another number of the app, and how many went.

    A change is kept unless it names a different ``phone_number_id``; one that names none is ours (R-1.2).
    """
    dropped = 0
    entries = []
    for entry in _items(payload, "entry"):
        changes = [c for c in _items(entry, "changes") if not _other_number(c, phone_number_id)]
        dropped += len(_items(entry, "changes")) - len(changes)
        entries.append({**entry, "changes": changes} if isinstance(entry, dict) else entry)
    return {**payload, "entry": entries}, dropped


def _other_number(change: Any, phone_number_id: str) -> bool:
    value = change.get("value") if isinstance(change, dict) else None
    metadata = value.get("metadata") if isinstance(value, dict) else None
    named = metadata.get("phone_number_id") if isinstance(metadata, dict) else None
    return isinstance(named, str) and named != phone_number_id


def names_a_user_id(payload: dict[str, Any]) -> bool:
    """Whether any message carries a user id: only then do the stored bindings matter (E-D214)."""
    return any(_str_field(raw, "from_user_id") for raw in _raw_messages(payload))


def _raw_messages(payload: dict[str, Any]) -> Iterator[Any]:
    for entry in _items(payload, "entry"):
        for change in _items(entry, "changes"):
            if _str_field(change, "field") != "messages":
                continue
            value = change.get("value") if isinstance(change, dict) else None
            yield from _items(value, "messages")


def _parse_message(raw: dict[str, Any], senders: _Senders, parsed: ParsedWebhook) -> None:
    """Add what one message holds to ``parsed``."""
    number = _str_field(raw, "from") or None
    user_id = _user_id(raw)
    sender_id = number or user_id
    digest = None if sender_id is None else sender_hash(senders.sender_hash_key, sender_id)
    external_id = _str_field(raw, "id")
    message_type = _str_field(raw, "type")
    received_at = _received_at(raw.get("timestamp"))
    if digest is None or external_id is None or message_type is None or received_at is None:
        parsed.unreadable.append(digest)
        return
    profile_id = _identify(number, user_id, senders, parsed)
    if profile_id is None:
        code = _code(raw, senders.index)
        if code is None:
            parsed.unknown_senders.append(digest)
            _unknown(message_type, (number, user_id), external_id, senders, parsed)
        else:
            start = CodeStart(code, user_id, number, external_id, received_at, digest)
            parsed.code_starts.append(start)
        return
    if message_type in _SERVICE_EVENTS:
        return
    content = _content(message_type, raw)
    if content is None or len(content.text) > INBOUND_TEXT_MAX_CHARS:
        parsed.unreadable.append(digest)
        return
    # A known sender can send a code meant for someone else; it is never stored (Telegram also answers it).
    if _code(raw, senders.index) is not None:
        content = replace(content, text="/start")
    parsed.messages.append(
        InboundMessage(
            channel="whatsapp",
            external_id=external_id,
            profile_id=profile_id,
            sender_role=sender_role(profile_id, senders.owner_profile, senders.admin_profiles),
            text=replace_unsafe_chars(content.text),
            text_lines=split_lines(content.text),
            attachments=content.attachments,
            refused_file=content.refused_file,
            archive=content.archive,
            shared_card=content.shared_card,
            reply_to_external_id=_reply_to(raw),
            button_id=content.button_id,
            received_at=received_at,
        )
    )


def _unknown(
    message_type: str,
    sender: tuple[str | None, str | None],
    external_id: str,
    senders: _Senders,
    parsed: ParsedWebhook,
) -> None:
    """Note what an unknown ``(number, user id)`` calls for: a press never asks to join (R-K30, R-K35)."""
    number, user_id = sender
    if senders.index.invite_pattern is None or message_type in _NOT_AN_ASK:
        return
    if message_type not in _PRESSES:
        parsed.join_asks.append(_join_ask(number, user_id, senders.names))
    elif address := number or user_id:
        parsed.stale_presses.append(StalePress(address, external_id))


def _join_ask(number: str | None, user_id: str | None, names: Mapping[str, str]) -> JoinAsk:
    """Return who an unknown sender is (R-K30)."""
    if number is not None and _PHONE.fullmatch(number) is None:
        number = None
    return JoinAsk(
        "whatsapp",
        whatsapp=number,
        user_id=user_id,
        name=clean_name(names.get(number or "") or names.get(user_id or "") or ""),
        contact="" if number is None else f"+{number}",
    )


def _profile_names(payload: dict[str, Any]) -> dict[str, str]:
    """Return each contact's profile name by its number and by its user id."""
    names: dict[str, str] = {}
    for entry in _items(payload, "entry"):
        for change in _items(entry, "changes"):
            value = change.get("value") if isinstance(change, dict) else None
            for contact in _items(value, "contacts"):
                name = _str_field(contact.get("profile") if isinstance(contact, dict) else None, "name")
                for key in (_str_field(contact, "wa_id"), _str_field(contact, "user_id")):
                    if name and key:
                        names[key] = name
    return names


def _user_id(raw: dict[str, Any]) -> str | None:
    user_id = _str_field(raw, "from_user_id")
    if user_id is None or re.fullmatch(USER_ID_PATTERN, user_id) is None:
        return None
    return user_id


def _identify(
    number: str | None, user_id: str | None, senders: _Senders, parsed: ParsedWebhook
) -> str | None:
    """Return the sender's profile: the phone first, else a binding that still holds (E-D214)."""
    if number is not None:
        profile_id = senders.index.resolve("whatsapp", number)
        if profile_id is not None:
            if user_id is not None:
                _learn(Binding(user_id, profile_id, number), senders, parsed)
            return profile_id
    binding = None if user_id is None else senders.bindings.get(user_id)
    if binding is None or not senders.index.holds(binding.profile_id, binding.number):
        return None
    return binding.profile_id


def _learn(binding: Binding, senders: _Senders, parsed: ParsedWebhook) -> None:
    if senders.bindings.get(binding.user_id) != binding:
        senders.bindings[binding.user_id] = binding
        parsed.learned.append(binding)


def _code(raw: dict[str, Any], index: ProfileIndex) -> str | None:
    """Return the invite code the message's whole text is, or ``None`` (E-D215)."""
    if index.invite_pattern is None:
        return None
    match = index.invite_pattern.fullmatch((_str_field(raw.get("text"), "body") or "").strip())
    return None if match is None else match.group(1).upper()


def _content(message_type: str, message: dict[str, Any]) -> _Content | None:
    """Return the message's content, ``None`` when its type-specific fields are malformed."""
    builder = _BUILDERS.get(message_type)
    if builder is None:
        return _Content()
    return builder(message)


def _text_content(message: dict[str, Any]) -> _Content | None:
    body = _str_field(message.get("text"), "body")
    if body is None:
        return None
    return _Content(text=body)


def _refused_content(_message: dict[str, Any]) -> _Content:
    """Refuse audio, video and stickers; their fields are never read (BR-E07)."""
    return _Content(refused_file=True)


def _image_content(message: dict[str, Any]) -> _Content | None:
    image = message.get("image")
    fields = _media_fields(image)
    if fields is None:
        return None
    media_ref, mime = fields
    attachment = Attachment(kind="photo", media_ref=media_ref, mime=mime, size=0)
    return _Content(text=_str_field(image, "caption") or "", attachments=[attachment])


def _document_content(message: dict[str, Any]) -> _Content | None:
    fields = _media_fields(message.get("document"))
    if fields is None:
        return None
    media_ref, mime = fields
    kind = document_kind(mime)
    file_name = _str_field(message.get("document"), "filename")
    name = clean_file_name(file_name)
    if kind is None:
        archive = _zip_archive(mime, file_name, media_ref, name)
        return _Content(refused_file=True, archive=archive)
    attachment = Attachment(kind=kind, media_ref=media_ref, mime=mime, size=0, name=name)
    return _Content(attachments=[attachment])


def _zip_archive(mime: str, file_name: str | None, media_ref: str, name: str | None) -> Attachment | None:
    """Return the refused .zip kept for a step that takes one (R-G55), or ``None``."""
    if not is_zip_document(mime, file_name):
        return None
    return Attachment(kind="zip", media_ref=media_ref, mime="application/zip", size=0, name=name)


def _interactive_content(message: dict[str, Any]) -> _Content | None:
    interactive = message.get("interactive")
    for key in ("button_reply", "list_reply"):
        button_id = _reply_id(interactive, key)
        if button_id is not None:
            return _Content(button_id=button_id)
    return None


def _template_button_content(message: dict[str, Any]) -> _Content:
    """A template's quick reply: its payload is the button id; one without it stays empty text (R-Q8)."""
    payload = _str_field(message.get("button"), "payload")
    if payload is None or not 0 < len(payload) <= BUTTON_ID_MAX_CHARS:
        return _Content()
    return _Content(button_id=payload)


def _media_fields(media: object) -> tuple[str, str] | None:
    media_ref = _str_field(media, "id")
    mime = _str_field(media, "mime_type")
    if media_ref is None or mime is None or re.fullmatch(MEDIA_ID_PATTERN, media_ref) is None:
        return None
    return media_ref, mime


def _reply_id(interactive: object, key: str) -> str | None:
    if not isinstance(interactive, dict):
        return None
    reply_id = _str_field(interactive.get(key), "id")
    return reply_id if reply_id is not None and 0 < len(reply_id) <= BUTTON_ID_MAX_CHARS else None


def _reply_to(raw: dict[str, Any]) -> str | None:
    return _str_field(raw.get("context"), "id")


def _received_at(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        seconds = int(value)
    except ValueError:
        return None
    if not 0 <= seconds <= _MAX_EPOCH_SECONDS:
        return None
    return datetime.fromtimestamp(seconds, tz=UTC)


def _items(container: object, key: str) -> list[Any]:
    if not isinstance(container, dict):
        return []
    value = container.get(key)
    return value if isinstance(value, list) else []


def _str_field(data: object, key: str) -> str | None:
    if not isinstance(data, dict):
        return None
    value = data.get(key)
    return value if isinstance(value, str) else None


def _contacts_content(message: dict[str, Any]) -> _Content | None:
    """Keep only the numbers of a shared card; several cards give none (R-K38)."""
    cards = message.get("contacts")
    if not isinstance(cards, list) or not cards:
        return None
    if len(cards) > 1:
        return _Content(shared_card=SharedCard(cards=len(cards)))
    numbers = (
        card_phone(phone.get("phone"), phone.get("wa_id"))
        for phone in _items(cards[0], "phones")
        if isinstance(phone, dict)
    )
    return _Content(shared_card=shared_card(numbers))


_BUILDERS: dict[str, _Builder] = {
    "audio": _refused_content,
    "video": _refused_content,
    "sticker": _refused_content,
    "contacts": _contacts_content,
    "text": _text_content,
    "image": _image_content,
    "document": _document_content,
    "interactive": _interactive_content,
    "button": _template_button_content,
}
