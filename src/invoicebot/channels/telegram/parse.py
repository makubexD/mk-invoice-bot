"""Parse Telegram Bot API updates into canonical messages (R-1.7, R-1.8).

The update body is untrusted: every field is checked and a malformed update
yields an empty result rather than raising. Senders outside the profile index
are reported only through their keyed :func:`sender_hash` digest, except an
exact ``/start inv-<code>``, reported as an :class:`InviteStart` (E-D011). A button
press is reported so the ingress can acknowledge it (D177). An accepted press
also reports the message it pressed and that message's URL buttons, so the
ingress can settle the keyboard (D195); a rejected or malformed one reports none.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Any

from pydantic import ValidationError

from invoicebot.channels.base import (
    INBOUND_TEXT_MAX_CHARS,
    Attachment,
    InboundMessage,
    JoinAsk,
    Link,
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
from invoicebot.channels.telegram.client import GETFILE_MAX_BYTES, int_value
from invoicebot.text import replace_unsafe_chars

_MAX_EPOCH_SECONDS = 253402300799  # 9999-12-31T23:59:59Z
_FILE_ID_PATTERN = re.compile(r"[A-Za-z0-9_-]{1,255}")
_COMMAND_AT_BOT_PATTERN = re.compile(r"^/([A-Za-z0-9_]+)@[A-Za-z0-9_]+")
_OCTET_STREAM_MIME = "application/octet-stream"
_XML_MIME = "application/xml"
_XML_SUFFIX = ".xml"
#: Message fields of a medium the bot does not keep, refused with BR-E07.
_REFUSED_MEDIA = ("voice", "audio", "video", "video_note", "sticker")


@dataclass(frozen=True)
class SettledKeyboard:
    """The pressed message and the URL buttons to keep on it (D195)."""

    chat_id: int
    message_id: int
    url_rows: list[list[dict[str, str]]]


@dataclass(frozen=True)
class InviteStart:
    """An unknown sender's ``/start inv-<code>``; nothing else of the message is kept (E-D011).

    The code and the sender id (also inside ``external_id``) stay out of ``repr`` so a stray
    log line never holds them.
    """

    external_id: str = field(repr=False)
    telegram_user_id: int = field(repr=False)
    code: str = field(repr=False)
    received_at: datetime


@dataclass(frozen=True)
class ParsedUpdate:
    """Messages accepted from one update, rejected senders' digests, presses to ack and to settle (D195).

    ``invite_starts`` holds the invite links unknown senders opened (E-D011), and
    ``stale_presses`` the ids of the buttons unknown senders pressed (R-K35).
    ``unreadable`` holds one entry per private message that could not be read, to be logged
    (R-1.2): the known sender's digest, or "" when the message names none.
    """

    messages: list[InboundMessage]
    unknown_senders: list[str]
    callback_query_ids: list[str]
    settled: list[SettledKeyboard]
    invite_starts: list[InviteStart] = field(default_factory=list)
    join_asks: list[JoinAsk] = field(default_factory=list)
    stale_presses: list[str] = field(default_factory=list)
    unreadable: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class _Content:
    """The canonical fields one message contributes."""

    text: str = ""
    attachments: list[Attachment] = field(default_factory=list)
    refused_file: bool = False
    archive: Attachment | None = None
    shared_card: SharedCard | None = None


def parse_update(
    payload: dict[str, Any],
    index: ProfileIndex,
    *,
    owner_profile: str,
    admin_profiles: frozenset[str],
    sender_hash_key: str,
    now: datetime,
) -> ParsedUpdate:
    """Return the canonical result of one Telegram update, ignoring a malformed one (R-1.7, R-1.8)."""
    message = payload.get("message")
    if isinstance(message, dict):
        return _parse_message(
            message,
            index,
            owner_profile=owner_profile,
            admin_profiles=admin_profiles,
            sender_hash_key=sender_hash_key,
        )
    callback = payload.get("callback_query")
    if isinstance(callback, dict):
        return _parse_callback(
            callback,
            index,
            owner_profile=owner_profile,
            admin_profiles=admin_profiles,
            sender_hash_key=sender_hash_key,
            now=now,
        )
    return _empty()


def _parse_message(
    message: dict[str, Any],
    index: ProfileIndex,
    *,
    owner_profile: str,
    admin_profiles: frozenset[str],
    sender_hash_key: str,
) -> ParsedUpdate:
    """Return a private message canonicalised, an unknown sender's digest, or nothing (R-1.7)."""
    chat = message.get("chat")
    message_id = _int_field(message, "message_id")
    sender_id = _int_field(message.get("from"), "id")
    chat_id = _int_field(chat, "id")
    received_at = _received_at(message.get("date"))
    foreign = chat_id is not None and sender_id is not None and chat_id != sender_id
    if foreign or _str_field(chat, "type") != "private":
        return _empty()
    if message_id is None or sender_id is None or chat_id is None or received_at is None:
        return _unreadable("")
    profile_id = index.resolve("telegram", sender_id)
    if profile_id is None:
        invite = _invite_start(message, index, f"{chat_id}:{message_id}", sender_id, received_at)
        if invite is not None:
            return ParsedUpdate(
                messages=[], unknown_senders=[], callback_query_ids=[], settled=[], invite_starts=[invite]
            )
        unknown = _unknown_sender(sender_hash_key, sender_id)
        ask = _join_ask(message, index, sender_id)
        return unknown if ask is None else replace(unknown, join_asks=[ask])
    content = _content(message)
    text = "" if content is None else _command_text(replace_unsafe_chars(content.text))
    if content is None or len(text) > INBOUND_TEXT_MAX_CHARS:
        return _unreadable(sender_hash(sender_hash_key, str(sender_id)))
    # A known sender can open a link code meant for someone else (AD-755); the code is never stored.
    invite = _invite_start(message, index, f"{chat_id}:{message_id}", sender_id, received_at)
    if invite is not None:
        text = "/start"
    return ParsedUpdate(
        messages=[
            InboundMessage(
                channel="telegram",
                external_id=f"{chat_id}:{message_id}",
                profile_id=profile_id,
                sender_role=sender_role(profile_id, owner_profile, admin_profiles),
                text=text,
                text_lines=split_lines(content.text),
                attachments=content.attachments,
                refused_file=content.refused_file,
                archive=content.archive,
                shared_card=content.shared_card,
                reply_to_external_id=_reply_to(message, chat_id),
                received_at=received_at,
            )
        ],
        unknown_senders=[],
        callback_query_ids=[],
        settled=[],
        invite_starts=[] if invite is None else [invite],
    )


def _parse_callback(
    callback: dict[str, Any],
    index: ProfileIndex,
    *,
    owner_profile: str,
    admin_profiles: frozenset[str],
    sender_hash_key: str,
    now: datetime,
) -> ParsedUpdate:
    """Return one button press canonicalised, an unknown sender's digest, or nothing (D177, D178)."""
    query_id = _str_field(callback, "id")
    button_id = _str_field(callback, "data")
    sender_id = _int_field(callback.get("from"), "id")
    message = callback.get("message")
    chat = message.get("chat") if isinstance(message, dict) else None
    chat_id = _int_field(chat, "id")
    message_id = _int_field(message, "message_id")
    if (
        query_id is None
        or button_id is None
        or sender_id is None
        or chat_id is None
        or message_id is None
        or chat_id != sender_id
        or _str_field(chat, "type") != "private"
    ):
        return _empty()
    profile_id = index.resolve("telegram", sender_id)
    if profile_id is None:
        return replace(_unknown_sender(sender_hash_key, sender_id), stale_presses=[query_id])
    return ParsedUpdate(
        messages=[
            InboundMessage(
                channel="telegram",
                external_id=query_id,
                profile_id=profile_id,
                sender_role=sender_role(profile_id, owner_profile, admin_profiles),
                button_id=button_id,
                reply_to_external_id=f"{chat_id}:{message_id}",
                received_at=now,
            )
        ],
        unknown_senders=[],
        callback_query_ids=[query_id],
        settled=[SettledKeyboard(chat_id, message_id, _url_rows(message))] if _has_keyboard(message) else [],
    )


def _has_keyboard(message: object) -> bool:
    """Tell whether a pressed message still shows buttons, so settling it changes something (D228)."""
    markup = message.get("reply_markup") if isinstance(message, dict) else None
    rows = markup.get("inline_keyboard") if isinstance(markup, dict) else None
    return isinstance(rows, list) and bool(rows)


def _url_rows(message: object) -> list[list[dict[str, str]]]:
    """Return the URL buttons of a pressed message's keyboard, row by row, never raising (D195)."""
    markup = message.get("reply_markup") if isinstance(message, dict) else None
    rows = markup.get("inline_keyboard") if isinstance(markup, dict) else None
    if not isinstance(rows, list):
        return []
    kept = [_url_buttons(row) for row in rows if isinstance(row, list)]
    return [row for row in kept if row]


def _url_buttons(row: list[Any]) -> list[dict[str, str]]:
    """Return the buttons of one row that are links the outbox would accept (D194, D195)."""
    buttons: list[dict[str, str]] = []
    for button in row:
        text = _str_field(button, "text")
        url = _str_field(button, "url")
        if text is not None and url is not None and _is_link(text, url):
            buttons.append({"text": text, "url": url})
    return buttons


def _is_link(title: str, url: str) -> bool:
    """Return True when ``Link`` accepts the title and url."""
    try:
        Link(title=title, url=url)
    except ValidationError:
        return False
    return True


def _content(message: dict[str, Any]) -> _Content | None:
    """Return the text and attachment a message carries, or ``None`` when its media is malformed."""
    text = _text(message)
    contact = message.get("contact")
    if isinstance(contact, dict):
        # The number only: the name, the vcard and ``user_id`` never leave this function (R-K38).
        return _Content(shared_card=shared_card([card_phone(contact.get("phone_number"))]))
    photo = message.get("photo")
    if photo is not None:
        attachment = _photo_attachment(photo)
        if attachment is None:
            return None
        return _Content(text=text, attachments=[attachment])
    document = message.get("document")
    if document is not None:
        return _document_content(document, text)
    return _Content(text=text, refused_file=any(key in message for key in _REFUSED_MEDIA))


def _text(message: dict[str, Any]) -> str:
    """Return the message text, falling back to the caption a photo or document carries."""
    text = _str_field(message, "text")
    if text is None:
        text = _str_field(message, "caption")
    return text or ""


def _command_text(text: str) -> str:
    """Drop the bot name from a leading ``/cmd@name`` so the command reads as ``/cmd``."""
    return _COMMAND_AT_BOT_PATTERN.sub(r"/\1", text)


def _photo_attachment(photo: object) -> Attachment | None:
    """Return the photo size D181 keeps, or ``None`` when the photo is malformed."""
    if not isinstance(photo, list):
        return None
    sizes = [entry for entry in photo if isinstance(entry, dict)]
    chosen = _chosen_size(sizes)
    if chosen is None:
        return None
    file_id = _str_field(chosen, "file_id")
    if file_id is None or not _is_file_id(file_id):
        return None
    return Attachment(kind="photo", media_ref=file_id, mime="image/jpeg", size=_file_size(chosen))


def _chosen_size(sizes: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Return the largest size within the getFile cap, else the largest of all (D181).

    Telegram lists the sizes smallest first and ``file_size`` is optional, so
    sizes rank by area, with the list position breaking a tie.
    """
    if not sizes:
        return None
    ranked = list(enumerate(sizes))
    fitting = [item for item in ranked if _file_size(item[1]) <= GETFILE_MAX_BYTES]
    return max(fitting or ranked, key=_size_rank)[1]


def _size_rank(item: tuple[int, dict[str, Any]]) -> tuple[int, int]:
    """Rank a photo size by area, then by list position, since ``file_size`` is optional (D181)."""
    position, entry = item
    width = _int_field(entry, "width")
    height = _int_field(entry, "height")
    area = width * height if width is not None and height is not None else 0
    return area, position


def _document_content(document: object, text: str) -> _Content | None:
    """Return the document's attachment or a refused file, ``None`` when it is malformed (R-1.7, BR-E07).

    Telegram clients often send a ``.xml`` file as ``application/octet-stream``; with
    that mime and an ``.xml`` file name the document is kept as XML (R-1.4, D227).
    """
    file_id = _str_field(document, "file_id")
    mime = _str_field(document, "mime_type")
    if file_id is None or mime is None or not _is_file_id(file_id):
        return None
    kind = document_kind(mime)
    file_name = _str_field(document, "file_name")
    if kind is None and mime == _OCTET_STREAM_MIME and _is_xml_name(file_name):
        kind, mime = "xml", _XML_MIME
    if kind is None:
        archive = _zip_archive(mime, file_name, file_id, _file_size(document))
        return _Content(text=text, refused_file=True, archive=archive)
    attachment = Attachment(
        kind=kind,
        media_ref=file_id,
        mime=mime,
        size=_file_size(document),
        name=clean_file_name(file_name),
    )
    return _Content(text=text, attachments=[attachment])


def _zip_archive(mime: str, file_name: str | None, file_id: str, size: int) -> Attachment | None:
    """Return the refused .zip kept for a step that takes one (R-G55), or ``None``."""
    if not is_zip_document(mime, file_name):
        return None
    return Attachment(
        kind="zip", media_ref=file_id, mime="application/zip", size=size, name=clean_file_name(file_name)
    )


def _is_xml_name(file_name: str | None) -> bool:
    """Whether the file name ends with ``.xml`` in any case (D227)."""
    return file_name is not None and file_name.lower().endswith(_XML_SUFFIX)


def _reply_to(message: dict[str, Any], chat_id: int) -> str | None:
    """Return ``"<chat>:<message id>"`` when the message replies to another (D178)."""
    replied_id = _int_field(message.get("reply_to_message"), "message_id")
    if replied_id is None:
        return None
    return f"{chat_id}:{replied_id}"


def _received_at(value: object) -> datetime | None:
    """Return the update date as a UTC datetime, or ``None`` when it is out of range."""
    seconds = int_value(value)
    if seconds is None or not 0 <= seconds <= _MAX_EPOCH_SECONDS:
        return None
    return datetime.fromtimestamp(seconds, tz=UTC)


def _invite_start(
    message: dict[str, Any], index: ProfileIndex, external_id: str, sender_id: int, received_at: datetime
) -> InviteStart | None:
    """Return the invite start an unknown sender's whole text is, or ``None`` (E-D011, E-D012)."""
    if index.invite_pattern is None:
        return None
    match = index.invite_pattern.fullmatch(_command_text(_str_field(message, "text") or ""))
    if match is None:
        return None
    return InviteStart(external_id, sender_id, match.group(1), received_at)


_USERNAME = re.compile(r"[A-Za-z0-9_]{4,32}")


def _join_ask(message: dict[str, Any], index: ProfileIndex, sender_id: int) -> JoinAsk | None:
    """Return who an unknown person is, when this bot takes join requests (R-K30)."""
    sender = message.get("from")
    if index.invite_pattern is None or not isinstance(sender, dict) or sender.get("is_bot") is True:
        return None
    names = (_str_field(sender, "first_name"), _str_field(sender, "last_name"))
    username = _str_field(sender, "username") or ""
    return JoinAsk(
        "telegram",
        telegram_user_id=sender_id,
        name=clean_name(" ".join(part for part in names if part)),
        contact=f"@{username}" if _USERNAME.fullmatch(username) else "",
    )


def _unknown_sender(sender_hash_key: str, sender_id: int) -> ParsedUpdate:
    """Report an allowlist miss only through its keyed digest (R-1.2)."""
    digest = sender_hash(sender_hash_key, str(sender_id))
    return ParsedUpdate(messages=[], unknown_senders=[digest], callback_query_ids=[], settled=[])


def _unreadable(sender: str) -> ParsedUpdate:
    """Report a private message that could not be read (R-1.2)."""
    return replace(_empty(), unreadable=[sender])


def _empty() -> ParsedUpdate:
    """Return the result for an update that carries nothing canonical."""
    return ParsedUpdate(messages=[], unknown_senders=[], callback_query_ids=[], settled=[])


def _file_size(data: object) -> int:
    """Return a non-negative ``file_size``, or 0 when it is absent or malformed."""
    value = _int_field(data, "file_size")
    return value if value is not None and value >= 0 else 0


def _is_file_id(value: str) -> bool:
    """Return True when ``value`` is a Bot API file id (the media-id check the roadmap carried)."""
    return _FILE_ID_PATTERN.fullmatch(value) is not None


def _int_field(data: object, key: str) -> int | None:
    """Return ``data[key]`` when ``data`` is a dict and the value is an int that is not a bool."""
    if not isinstance(data, dict):
        return None
    return int_value(data.get(key))


def _str_field(data: object, key: str) -> str | None:
    """Return ``data[key]`` when ``data`` is a dict and the value is a string."""
    if not isinstance(data, dict):
        return None
    value = data.get(key)
    return value if isinstance(value, str) else None
