"""Canonical inbound/outbound messages and the channel port (PT-1, R-1.9).

Every channel adapter speaks this one contract, so the core never depends on
WhatsApp or Telegram specifics. Attachments travel by reference (R-1.4), not as
bytes, and the sender role lets the pipeline apply admin/owner permissions. An
outbound message may also carry https links and one document (D194).
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Any, Literal, NamedTuple, Protocol
from urllib.parse import urlparse

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SerializerFunctionWrapHandler,
    field_validator,
    model_serializer,
)

from invoicebot.config.models import MediaLimits
from invoicebot.text import replace_unsafe_chars

type ChannelName = Literal["whatsapp", "telegram", "console"]
type SenderRole = Literal["owner", "admin", "sender"]
type AttachmentKind = Literal["photo", "pdf", "xml", "xlsx", "captcha", "zip"]

MENU_MAX = 9999
#: D220: the most text one channel message carries; WhatsApp and Telegram allow 4096.
INBOUND_TEXT_MAX_CHARS = 4096
#: The longest URL, the longest button title and the https port a link may carry (D194).
LINK_URL_MAX = 2048
LINK_TITLE_MAX = 64
#: R-G3: the longest list row description WhatsApp accepts.
BUTTON_DESCRIPTION_MAX = 72
#: The strictest channel's limits on a message, a message with buttons and a button title (R-3.2).
TEXT_MAX_CHARS = 4096
INTERACTIVE_BODY_MAX_CHARS = 1024
BUTTONS_LABEL_MAX_CHARS = 20
HTTPS_PORT = 443
#: A document's MIME type: a type and a subtype of plain token characters (D194).
_MIME = re.compile(r"[\w.+-]+/[\w.+-]+", re.ASCII)
#: The longest name kept for a received file, and the longest extension kept whole when it is cut.
FILE_NAME_MAX = 100
_SUFFIX_MAX = 10

#: Where "Ver PDF" samples are written, under the data folder; housekeeping and a reset clear it.
SAMPLES_DIRECTORY = "samples"


def clean_file_name(raw: str | None) -> str | None:
    """Return a sender's file name made safe to show and store (D10), or ``None`` when nothing is left.

    Path parts (either separator), unsafe characters and leading dots go, and a long name is cut
    keeping its extension. It names a document for a person; it is never a path on this host.
    """
    if raw is None:
        return None
    name = replace_unsafe_chars(re.split(r"[/\\]", raw)[-1]).lstrip(". ")
    if len(name) > FILE_NAME_MAX:
        suffix = PurePosixPath(name).suffix
        suffix = suffix if len(suffix) <= _SUFFIX_MAX else ""
        name = name[: FILE_NAME_MAX - len(suffix)] + suffix
    return name or None


def _has_control(text: str, *, space: bool) -> bool:
    """Return whether ``text`` has a control character, a space too when ``space`` is set (D194)."""
    limit = 0x20 if space else 0x1F
    return any(ord(char) <= limit or ord(char) == 0x7F for char in text)


class Attachment(BaseModel):
    """A media item referenced by the channel, not embedded in the message."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: AttachmentKind
    media_ref: str
    mime: str
    size: int
    #: The name the sender's file had, through ``clean_file_name``; a compressed photo has none.
    name: str | None = Field(default=None, max_length=FILE_NAME_MAX)

    @model_serializer(mode="wrap")
    def _drop_empty_name(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        """Leave out a ``None`` name, so a message without one is stored as before (R-9.13)."""
        data: dict[str, Any] = handler(self)
        if data.get("name") is None:
            data.pop("name", None)
        return data


#: Numbers kept from one shared card (E-D682).
CARD_PHONES_MAX = 4
#: The most digits a phone number has (E.164), and the longest text read for one.
_PHONE_MAX_DIGITS = 15
_PHONE_TEXT_MAX_CHARS = 40
_PHONE_TEXT = re.compile(r"\+?[0-9 ().\-]+")


@dataclass(frozen=True)
class SharedCard:
    """What a shared contact gives the bot: phone numbers and how many cards came, nothing else (R-K38).

    A number is ``+<digits>`` when the channel says the country code, else the bare digits as saved.
    """

    phones: tuple[str, ...] = field(default=(), repr=False)
    cards: int = 1


def card_phone(raw: object, wa_id: object = None) -> str | None:
    """Return one card number as ``+<digits>`` or bare digits, or None when it is not a number.

    ``wa_id`` is the channel's own id for the number and wins over the text the sharer saved.
    """
    if isinstance(wa_id, str) and wa_id.isascii() and wa_id.isdigit():
        raw = f"+{wa_id}"
    if not isinstance(raw, str) or len(raw) > _PHONE_TEXT_MAX_CHARS:
        return None
    text = raw.strip()
    if _PHONE_TEXT.fullmatch(text) is None:
        return None
    digits = "".join(c for c in text if c.isdigit())
    if not 0 < len(digits) <= _PHONE_MAX_DIGITS:
        return None
    return f"+{digits}" if text.startswith("+") else digits


def shared_card(numbers: Iterable[str | None], cards: int = 1) -> SharedCard:
    """Return a card from ``card_phone`` results: the first few distinct numbers."""
    distinct = dict.fromkeys(number for number in numbers if number is not None)
    return SharedCard(tuple(distinct)[:CARD_PHONES_MAX], cards)


class InboundMessage(BaseModel):
    """One message as received from a channel, in canonical form."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    channel: ChannelName
    external_id: str
    profile_id: str
    sender_role: SenderRole
    text: str = Field(default="", max_length=INBOUND_TEXT_MAX_CHARS)
    #: The lines of a typed message that has several (E-D273); ``text`` holds them joined by spaces.
    #: Never stored, so a stored message reads the same in the previous release.
    text_lines: tuple[str, ...] = Field(default=(), exclude=True)
    attachments: list[Attachment] = Field(default_factory=list)
    #: A file of a type the bot does not keep came with the message (BR-E07).
    #: Never stored, like ``text_lines``.
    refused_file: bool = Field(default=False, exclude=True)
    #: a refused .zip, kept for a step that takes one (R-G55). Never stored, like ``refused_file``.
    archive: Attachment | None = Field(default=None, exclude=True)
    #: A shared contact card. Never stored: a phone number is someone else's personal data.
    shared_card: SharedCard | None = Field(default=None, exclude=True, repr=False)
    reply_to_external_id: str | None = None
    button_id: str | None = None
    received_at: datetime


class Button(BaseModel):
    """A reply button or list row: the id the channel echoes back, its label and a description (R-G3)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str
    title: str
    description: str | None = Field(default=None, max_length=BUTTON_DESCRIPTION_MAX)

    @model_serializer(mode="wrap")
    def _drop_empty_description(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        """Leave out a ``None`` description so stored payloads and golden files stay unchanged (R-K16)."""
        data: dict[str, Any] = handler(self)
        if data.get("description") is None:
            data.pop("description", None)
        return data


class ButtonPress(NamedTuple):
    """The invoice, action, optional choice and its menu number a reply id carries."""

    invoice_id: int
    action: str
    choice: int | None
    menu: int | None


class Link(BaseModel):
    """A titled https link an outbound message carries (D194)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    title: str = Field(min_length=1, max_length=LINK_TITLE_MAX)
    url: str = Field(max_length=LINK_URL_MAX)

    @field_validator("title")
    @classmethod
    def _plain_title(cls, title: str) -> str:
        """Refuse a title with a control character."""
        if _has_control(title, space=False):
            raise ValueError("a link title must not contain a control character")
        return title

    @field_validator("url")
    @classmethod
    def _https_with_host(cls, url: str) -> str:
        """Refuse a URL that is not a plain https URL with a host and no credentials."""
        if _has_control(url, space=True):
            raise ValueError("a link must not contain a control character or a space")
        parsed = urlparse(url)
        if parsed.scheme != "https" or not parsed.netloc or not parsed.hostname:
            raise ValueError("a link must be an https URL with a host")
        if parsed.username is not None or parsed.password is not None:
            raise ValueError("a link must not carry credentials")
        if parsed.port not in (None, HTTPS_PORT):
            raise ValueError("a link must use the https port")
        return url


class Document(BaseModel):
    """A file under the data directory that an outbound message sends (D194)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    path: str
    filename: str = Field(min_length=1, max_length=255)
    mime: str = Field(min_length=1)
    size: int = Field(ge=0)

    @field_validator("path")
    @classmethod
    def _absolute(cls, path: str) -> str:
        """Refuse a path that is not absolute."""
        if not Path(path).is_absolute():
            raise ValueError("a document path must be absolute")
        return path

    @field_validator("filename")
    @classmethod
    def _plain_name(cls, filename: str) -> str:
        """Refuse a file name that names another directory or carries a control character."""
        if "/" in filename or "\\" in filename:
            raise ValueError("a document filename must not contain a separator")
        if filename in {".", ".."} or _has_control(filename, space=False):
            raise ValueError("a document filename must be a plain name")
        return filename

    @field_validator("mime")
    @classmethod
    def _mime_type(cls, mime: str) -> str:
        """Refuse a MIME type that is not ``type/subtype`` of token characters."""
        if _MIME.fullmatch(mime) is None:
            raise ValueError("a document mime must look like type/subtype")
        return mime


class OutboundMessage(BaseModel):
    """One message to send through a channel, in canonical form."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    channel: ChannelName
    recipient: str
    profile_id: str
    rule_id: str | None = None
    text: str
    buttons: list[Button] = Field(default_factory=list)
    template: str | None = None
    links: list[Link] = Field(default_factory=list)
    document: Document | None = None


class Channel(Protocol):
    """The port every channel adapter implements (R-1.9)."""

    name: ChannelName

    async def send(self, msg: OutboundMessage) -> str:
        """Send a message and return the channel's external id for it."""
        ...

    async def fetch_media(self, media_ref: str) -> Path:
        """Download media by reference and return the local path."""
        ...


@dataclass(frozen=True)
class DownloadedMedia:
    """A downloaded media file and the bytes that were written (R-1.4)."""

    path: Path
    sha256: str
    size: int
    mime: str


class MediaTransient(Exception):
    """A media download failed in a way a retry may fix (R-1.11)."""


class MediaUnusable(Exception):
    """This media can never be kept, so a retry will not help (R-1.11)."""


class MediaSource(Protocol):
    """The port a channel implements to download one upload's media (R-1.5).

    Implementations write the file under ``out_dir`` and return the stored file with the
    hash and size they wrote. They fail with ``MediaTransient`` when a retry may fix it,
    ``MediaUnusable`` when this media can never be kept, or one of the ``media_limits``
    rejections they raise today, and leave no partial file behind.
    """

    async def download(
        self, media_ref: str, kind: AttachmentKind, out_dir: Path, limits: MediaLimits
    ) -> DownloadedMedia:
        """Download ``media_ref`` into ``out_dir`` and return the file, its hash and size (R-1.4)."""
        ...


#: The most of a channel profile name that is kept (R-K31).
JOIN_NAME_MAX_CHARS = 40


#: An ``@``, a ``://``, or a dot, slash or colon between two characters: what a name needs to read as a link.
_LINK_MARKS = re.compile(r"@|://|(?<=\S)[./:\u3002](?=\S)")


@dataclass(frozen=True)
class JoinAsk:
    """An unknown sender who wrote to the bot: who they are, never what they wrote (R-K31).

    ``contact`` is what the owner can check them by: ``+<number>`` or ``@username``, or empty.
    """

    channel: ChannelName
    telegram_user_id: int | None = field(default=None, repr=False)
    whatsapp: str | None = field(default=None, repr=False)
    user_id: str | None = field(default=None, repr=False)
    name: str = field(default="", repr=False)
    contact: str = field(default="", repr=False)


def split_lines(raw: str) -> tuple[str, ...]:
    """The safe, non-empty lines of a typed text; empty unless there are at least two (E-D273)."""
    lines = tuple(line for part in raw.split("\n") if (line := replace_unsafe_chars(part)))
    return lines if len(lines) > 1 else ()


def clean_name(raw: str) -> str:
    """One safe line of a sender's chosen name, cut to what is kept (E-D225).

    A chat app turns a domain or an ``@username`` into a link, so those are broken up.
    """
    # NFKC first: full-width marks become the ASCII ones, and a letter and its accent become one.
    plain = _LINK_MARKS.sub(" ", unicodedata.normalize("NFKC", replace_unsafe_chars(raw)))
    return " ".join(plain.split())[:JOIN_NAME_MAX_CHARS]
