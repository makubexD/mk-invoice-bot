"""Tests for parsing Telegram Bot API updates into canonical messages (R-1.7, R-1.8)."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest

from invoicebot.channels.base import INBOUND_TEXT_MAX_CHARS, Attachment, InboundMessage, SharedCard
from invoicebot.channels.profiles import ProfileIndex
from invoicebot.channels.sender_hash import sender_hash
from invoicebot.channels.telegram.client import GETFILE_MAX_BYTES, TelegramClient
from invoicebot.channels.telegram.media import TelegramMediaSource
from invoicebot.channels.telegram.parse import InviteStart, ParsedUpdate, SettledKeyboard, parse_update
from invoicebot.config.loader import load_config
from invoicebot.config.models import Config, MediaLimits, MediaMaxBytes
from invoicebot.kernel.files import ChannelMedia
from invoicebot.kernel.people import INVITE_PATTERN

EXAMPLE = Path(__file__).resolve().parents[2] / "config" / "example.yaml"
OWNER_USER_ID = 100000001
UNKNOWN_USER_ID = 100000999
CHAT_ID = OWNER_USER_ID
HASH_KEY = "synthetic-hash-key"
EPOCH = 1700000000
RECEIVED_AT = datetime(2023, 11, 14, 22, 13, 20, tzinfo=UTC)
NOW = datetime(2026, 11, 23, 12, 0, tzinfo=UTC)
EMPTY = ParsedUpdate(messages=[], unknown_senders=[], callback_query_ids=[], settled=[])


@pytest.fixture(scope="module")
def cfg() -> Config:
    return load_config(EXAMPLE)


@pytest.fixture(scope="module")
def index(cfg: Config) -> ProfileIndex:
    return ProfileIndex.from_config(cfg)


def _message(
    *,
    sender: int = OWNER_USER_ID,
    chat_id: int = CHAT_ID,
    chat_type: str = "private",
    message_id: int = 1,
    date: object = EPOCH,
    **fields: Any,
) -> dict[str, Any]:
    return {
        "message_id": message_id,
        "from": {"id": sender},
        "chat": {"id": chat_id, "type": chat_type},
        "date": date,
        **fields,
    }


def _callback(
    *,
    sender: int = OWNER_USER_ID,
    chat_id: int = CHAT_ID,
    chat_type: str = "private",
    query_id: str = "cbq1",
    data: str = "12:confirm",
    message_id: int = 1,
) -> dict[str, Any]:
    return {
        "id": query_id,
        "from": {"id": sender},
        "data": data,
        "message": {
            "message_id": message_id,
            "chat": {"id": chat_id, "type": chat_type},
        },
    }


def _update(message: dict[str, Any]) -> dict[str, Any]:
    return {"update_id": 1, "message": message}


def _callback_update(**kwargs: Any) -> dict[str, Any]:
    return {"update_id": 2, "callback_query": _callback(**kwargs)}


def _parse(
    update: dict[str, Any],
    index: ProfileIndex,
    *,
    owner_profile: str = "yo",
    admin_profiles: frozenset[str] = frozenset(),
) -> ParsedUpdate:
    return parse_update(
        update,
        index,
        owner_profile=owner_profile,
        admin_profiles=admin_profiles,
        sender_hash_key=HASH_KEY,
        now=NOW,
    )


def _only(parsed: ParsedUpdate) -> InboundMessage:
    assert len(parsed.messages) == 1
    return parsed.messages[0]


def test_text_message_becomes_canonical_message(index: ProfileIndex) -> None:
    """R-1.7: a private text message becomes one canonical InboundMessage with a UTC timestamp."""
    parsed = _parse(_update(_message(text="hola")), index)

    assert parsed == ParsedUpdate(
        messages=[
            InboundMessage(
                channel="telegram",
                external_id=f"{CHAT_ID}:1",
                profile_id="yo",
                sender_role="owner",
                text="hola",
                received_at=RECEIVED_AT,
            )
        ],
        unknown_senders=[],
        callback_query_ids=[],
        settled=[],
    )


def test_command_at_bot_name_is_stripped(index: ProfileIndex) -> None:
    """R-1.7: a leading /cmd@bot name becomes /cmd."""
    message = _only(_parse(_update(_message(text="/estado@mk_facturas_bot")), index))

    assert message.text == "/estado"


def test_photo_keeps_the_largest_size_within_the_cap(index: ProfileIndex) -> None:
    """D181: the attachment is the largest photo size whose file_size fits getFile's 20 MB."""
    photo = [
        {"file_id": "small", "file_size": 1024},
        {"file_id": "middle", "file_size": 5 * 1024 * 1024},
        {"file_id": "large", "file_size": GETFILE_MAX_BYTES + 1},
    ]
    message = _only(_parse(_update(_message(photo=photo)), index))

    assert message.attachments == [
        Attachment(kind="photo", media_ref="middle", mime="image/jpeg", size=5 * 1024 * 1024)
    ]


def test_photo_sizes_without_file_size_rank_by_area(index: ProfileIndex) -> None:
    """D181: with no file_size on any size, the largest area wins."""
    photo = [
        {"file_id": "small", "width": 90, "height": 90},
        {"file_id": "middle", "width": 320, "height": 320},
        {"file_id": "large", "width": 1280, "height": 1280},
    ]
    message = _only(_parse(_update(_message(photo=photo)), index))

    assert message.attachments == [Attachment(kind="photo", media_ref="large", mime="image/jpeg", size=0)]


def test_photo_with_only_the_largest_missing_file_size_keeps_the_largest(index: ProfileIndex) -> None:
    """D181: a missing file_size qualifies, so the largest area is kept even with no size."""
    photo = [
        {"file_id": "middle", "width": 320, "height": 320, "file_size": 1024},
        {"file_id": "large", "width": 1280, "height": 1280},
    ]
    message = _only(_parse(_update(_message(photo=photo)), index))

    assert message.attachments == [Attachment(kind="photo", media_ref="large", mime="image/jpeg", size=0)]


def test_document_kind_follows_mime(index: ProfileIndex) -> None:
    """R-1.7: a PDF document maps to the pdf attachment kind."""
    document = {"file_id": "document1", "mime_type": "application/pdf", "file_size": 2048}
    message = _only(_parse(_update(_message(document=document)), index))

    assert message.attachments == [
        Attachment(kind="pdf", media_ref="document1", mime="application/pdf", size=2048)
    ]


def test_document_with_unsupported_mime_has_no_attachment(index: ProfileIndex) -> None:
    """BR-E07: a document with an unknown mime type keeps no attachment and is marked refused."""
    document = {"file_id": "document2", "mime_type": "application/zip", "file_size": 2048}
    message = _only(_parse(_update(_message(document=document)), index))

    assert message.attachments == []
    assert message.text == ""
    assert message.refused_file


def test_zip_document_is_refused_and_kept_as_archive(index: ProfileIndex) -> None:
    """R-G55: a .zip document is refused and keeps its cleaned name as an archive."""
    document = {
        "file_id": "document4",
        "mime_type": "application/zip",
        "file_size": 2048,
        "file_name": "../estados.ZIP",
    }
    message = _only(_parse(_update(_message(document=document)), index))

    assert message.refused_file
    assert message.attachments == []
    assert message.archive == Attachment(
        kind="zip", media_ref="document4", mime="application/zip", size=2048, name="estados.ZIP"
    )


def test_docx_document_is_refused_without_archive(index: ProfileIndex) -> None:
    """R-G55: a document that is not a .zip keeps no archive."""
    document = {
        "file_id": "document5",
        "mime_type": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    }
    message = _only(_parse(_update(_message(document=document)), index))

    assert message.refused_file
    assert message.archive is None


def test_octet_stream_zip_name_is_kept_as_archive(index: ProfileIndex) -> None:
    """R-G55: an octet-stream document named .zip is kept as an archive."""
    document = {"file_id": "document6", "mime_type": "application/octet-stream", "file_name": "estados.zip"}
    message = _only(_parse(_update(_message(document=document)), index))

    assert message.refused_file
    assert message.archive == Attachment(
        kind="zip", media_ref="document6", mime="application/zip", size=0, name="estados.zip"
    )


@pytest.mark.parametrize("field", ["voice", "audio", "video", "video_note", "sticker"])
def test_audio_video_and_stickers_are_refused(index: ProfileIndex, field: str) -> None:
    """BR-E07: audio, video and stickers are marked refused."""
    update = _update({**_message(), field: {"file_id": "media1"}})
    message = _only(_parse(update, index))

    assert message.attachments == []
    assert message.refused_file


def test_a_service_message_is_not_refused(index: ProfileIndex) -> None:
    """BR-E07: a pinned-message event is not a refused file."""
    update = _update({**_message(), "pinned_message": {"message_id": 1}})

    assert not _only(_parse(update, index)).refused_file


def _document_attachments(index: ProfileIndex, **document: Any) -> list[Attachment]:
    """Return the attachments of a captioned message carrying a document with the given fields."""
    body = {"file_id": "document3", "file_size": 2048, **document}
    return _only(_parse(_update(_message(document=body, caption="hola")), index)).attachments


def test_octet_stream_xml_name_is_kept_as_xml(index: ProfileIndex) -> None:
    """R-1.4, D227: an octet-stream document named .XML becomes an xml attachment."""
    attachments = _document_attachments(index, mime_type="application/octet-stream", file_name="factura.XML")

    assert attachments == [
        Attachment(kind="xml", media_ref="document3", mime="application/xml", size=2048, name="factura.XML")
    ]


def test_octet_stream_other_name_has_no_attachment(index: ProfileIndex) -> None:
    """R-1.4, D227: an octet-stream .jpg is not kept and the text stays."""
    document = {"file_id": "document3", "mime_type": "application/octet-stream", "file_name": "foto.jpg"}
    message = _only(_parse(_update(_message(document=document, caption="hola")), index))

    assert message.attachments == []
    assert message.text == "hola"


def test_octet_stream_without_name_has_no_attachment(index: ProfileIndex) -> None:
    """R-1.4, D227: an octet-stream document with no file name is not kept."""
    assert _document_attachments(index, mime_type="application/octet-stream") == []


def test_text_xml_mime_decides_over_the_name(index: ProfileIndex) -> None:
    """R-1.4, D227: text/xml stays xml whatever the file name says."""
    attachments = _document_attachments(index, mime_type="text/xml", file_name="factura.txt")

    assert [(a.kind, a.mime) for a in attachments] == [("xml", "text/xml")]


def test_pdf_mime_decides_over_an_xml_name(index: ProfileIndex) -> None:
    """R-1.4, D227: application/pdf named .xml stays pdf."""
    attachments = _document_attachments(index, mime_type="application/pdf", file_name="factura.xml")

    assert [a.kind for a in attachments] == ["pdf"]


def test_photo_caption_is_the_text(index: ProfileIndex) -> None:
    """R-1.7: a photo's caption becomes the message text."""
    photo = [{"file_id": "photo1", "file_size": 1024}]
    message = _only(_parse(_update(_message(photo=photo, caption="mi boleta")), index))

    assert message.text == "mi boleta"


def test_quoted_message_sets_reply_to_external_id(index: ProfileIndex) -> None:
    """D178: a reply carries the replied message id as <chat>:<message id>."""
    message = _only(_parse(_update(_message(text="respondo", reply_to_message={"message_id": 7})), index))

    assert message.reply_to_external_id == f"{CHAT_ID}:7"


def test_callback_query_becomes_a_button_press(index: ProfileIndex) -> None:
    """D177, D178: a callback query is a dedupable button press queued for acknowledgement."""
    parsed = _parse(_callback_update(), index)

    assert parsed.callback_query_ids == ["cbq1"]
    message = _only(parsed)
    assert message.external_id == "cbq1"
    assert message.button_id == "12:confirm"
    assert message.reply_to_external_id == f"{CHAT_ID}:1"
    assert message.received_at == NOW


@pytest.mark.parametrize(
    ("chat_id", "chat_type"),
    [(UNKNOWN_USER_ID, "group"), (UNKNOWN_USER_ID + 1, "private")],
)
def test_non_private_or_foreign_chat_is_dropped_without_a_hash(
    index: ProfileIndex, chat_id: int, chat_type: str
) -> None:
    """D175: a group chat or a chat whose id is not the sender's is dropped without a hash."""
    update = _update(_message(sender=UNKNOWN_USER_ID, chat_id=chat_id, chat_type=chat_type, text="hola"))

    assert _parse(update, index) == EMPTY


def test_unknown_sender_is_skipped_and_only_hashed(index: ProfileIndex) -> None:
    """R-1.7: a non-allowlisted Telegram id yields no message and is kept only as a hash."""
    parsed = _parse(
        _update(_message(sender=UNKNOWN_USER_ID, chat_id=UNKNOWN_USER_ID, text="hola")),
        index,
    )

    assert parsed.messages == []
    assert parsed.unknown_senders == [sender_hash(HASH_KEY, str(UNKNOWN_USER_ID))]
    assert str(UNKNOWN_USER_ID) not in repr(parsed)


def test_media_with_invalid_file_id_is_dropped(index: ProfileIndex) -> None:
    """D181, R-1.2: a file_id outside [A-Za-z0-9_-] drops the update, to be logged by digest."""
    photo = [{"file_id": "bad/id", "file_size": 1024}]

    parsed = _parse(_update(_message(photo=photo)), index)

    assert parsed == replace(EMPTY, unreadable=[sender_hash(HASH_KEY, str(OWNER_USER_ID))])


def test_string_date_is_dropped(index: ProfileIndex) -> None:
    """R-1.8, R-1.2: a message whose date is not an integer is dropped, to be logged."""
    parsed = _parse(_update(_message(date="1700000000", text="hola")), index)

    assert parsed == replace(EMPTY, unreadable=[""])


def test_malformed_update_shape_is_empty(index: ProfileIndex) -> None:
    """R-1.7: an update whose message is not an object yields nothing and does not raise."""
    assert _parse({"update_id": 1, "message": []}, index) == EMPTY


def _pressed(index: ProfileIndex, markup: object = None, *, sender: int = OWNER_USER_ID) -> ParsedUpdate:
    update = _callback_update(sender=sender, chat_id=sender)
    if markup is not None:
        update["callback_query"]["message"]["reply_markup"] = markup
    return _parse(update, index)


def _keyboard(*rows: list[dict[str, str]]) -> dict[str, Any]:
    return {"inline_keyboard": list(rows)}


OPEN_FOLDER = {"text": "\U0001f4c2 Abrir carpeta", "url": "https://example.com/f"}


def test_press_keeps_only_the_url_buttons(index: ProfileIndex) -> None:
    """D195: a press settles its message and keeps the URL buttons."""
    markup = _keyboard(
        [{"text": "Enviar", "callback_data": "x"}, {"text": "Cancelar", "callback_data": "y"}],
        [OPEN_FOLDER],
    )
    parsed = _pressed(index, markup)
    assert parsed.settled == [SettledKeyboard(CHAT_ID, 1, [[OPEN_FOLDER]])]


def test_press_on_callback_only_keyboard_keeps_no_rows(index: ProfileIndex) -> None:
    """D195: a keyboard of callback buttons leaves no URL rows."""
    parsed = _pressed(index, _keyboard([{"text": "Enviar", "callback_data": "x"}]))
    assert parsed.settled == [SettledKeyboard(CHAT_ID, 1, [])]


def test_press_without_reply_markup_settles_nothing(index: ProfileIndex) -> None:
    """D195, D228: a pressed message without a keyboard has nothing to settle."""
    assert _pressed(index).settled == []


def test_press_with_empty_keyboard_settles_nothing(index: ProfileIndex) -> None:
    """D195, D228: a pressed message whose keyboard has no rows has nothing to settle."""
    assert _pressed(index, {"inline_keyboard": []}).settled == []


def test_press_drops_a_non_https_url_button(index: ProfileIndex) -> None:
    """D195: a URL button the outbox would refuse (http) is dropped."""
    markup = _keyboard([{"text": "Abrir", "url": "http://example.com"}])
    assert _pressed(index, markup).settled == [SettledKeyboard(CHAT_ID, 1, [])]


@pytest.mark.parametrize("markup", ["nope", {"inline_keyboard": "x"}])
def test_press_with_malformed_reply_markup_settles_nothing(index: ProfileIndex, markup: object) -> None:
    """D195, D228: a reply markup with no keyboard list never raises and settles nothing."""
    assert _pressed(index, markup).settled == []


def test_press_with_malformed_rows_keeps_no_rows(index: ProfileIndex) -> None:
    """D195: a keyboard whose rows are not lists never raises and yields no URL rows."""
    assert _pressed(index, {"inline_keyboard": ["x"]}).settled == [SettledKeyboard(CHAT_ID, 1, [])]


def test_unknown_sender_press_settles_nothing(index: ProfileIndex) -> None:
    """D195: a press from an unknown sender settles nothing."""
    assert _pressed(index, sender=UNKNOWN_USER_ID).settled == []


def test_text_message_settles_nothing(index: ProfileIndex) -> None:
    """D195: a text message settles nothing."""
    assert _parse(_update(_message(text="hola")), index).settled == []


def test_text_at_the_cap_is_kept(index: ProfileIndex) -> None:
    """R-1.9, D220: a private text message of 4096 characters gives one message."""
    body = "a" * INBOUND_TEXT_MAX_CHARS

    message = _only(_parse(_update(_message(text=body)), index))

    assert message.text == body


def test_text_over_the_cap_is_dropped(index: ProfileIndex) -> None:
    """R-1.9, D220, R-1.2: a text of 4097 characters gives no message, only the entry to log."""
    parsed = _parse(_update(_message(text="a" * (INBOUND_TEXT_MAX_CHARS + 1))), index)

    assert parsed == replace(EMPTY, unreadable=[sender_hash(HASH_KEY, str(OWNER_USER_ID))])


def test_photo_caption_over_the_cap_is_dropped(index: ProfileIndex) -> None:
    """R-1.9, D220: a photo with a 4097-character caption gives no message."""
    photo = [{"file_id": "p", "file_size": 1000}]

    parsed = _parse(_update(_message(photo=photo, caption="a" * (INBOUND_TEXT_MAX_CHARS + 1))), index)

    assert parsed.messages == []


INVITE_TEXT = "/start inv-ABCDEFGH"


@pytest.fixture(scope="module")
def invite_index(cfg: Config) -> ProfileIndex:
    return ProfileIndex.from_config(cfg, invite_pattern=INVITE_PATTERN)


def _unknown_text(text: str) -> dict[str, Any]:
    return _update(_message(sender=UNKNOWN_USER_ID, chat_id=UNKNOWN_USER_ID, message_id=7, text=text))


@pytest.mark.parametrize("text", [INVITE_TEXT, "/start@invoice_bot inv-ABCDEFGH"])
def test_unknown_sender_invite_start_is_reported_alone(invite_index: ProfileIndex, text: str) -> None:
    """E-D011: an unknown sender's ``/start inv-<code>`` yields one InviteStart and no digest or message."""
    parsed = _parse(_unknown_text(text), invite_index)

    assert parsed.invite_starts == [
        InviteStart(f"{UNKNOWN_USER_ID}:7", UNKNOWN_USER_ID, "ABCDEFGH", RECEIVED_AT)
    ]
    assert parsed.messages == []
    assert parsed.unknown_senders == []
    assert "ABCDEFGH" not in repr(parsed)
    assert str(UNKNOWN_USER_ID) not in repr(parsed)


def test_unknown_sender_invite_start_without_a_pattern_is_an_unknown_sender(index: ProfileIndex) -> None:
    """E-D011: with no invite pattern the start is dropped like any unknown sender."""
    parsed = _parse(_unknown_text(INVITE_TEXT), index)

    assert parsed.invite_starts == []
    assert parsed.unknown_senders == [sender_hash(HASH_KEY, str(UNKNOWN_USER_ID))]


@pytest.mark.parametrize("text", ["/start inv-abc", "/start", "hola", INVITE_TEXT + " extra"])
def test_unknown_sender_other_text_is_an_unknown_sender(invite_index: ProfileIndex, text: str) -> None:
    """E-D011: only the exact invite start passes; anything else from an unknown sender is a digest."""
    parsed = _parse(_unknown_text(text), invite_index)

    assert parsed.invite_starts == []
    assert parsed.messages == []
    assert parsed.unknown_senders == [sender_hash(HASH_KEY, str(UNKNOWN_USER_ID))]


def test_known_sender_invite_start_is_a_normal_message(invite_index: ProfileIndex) -> None:
    """E-D011, E-D700: a known sender's ``/start inv-<code>`` is a message without the code, and a start."""
    parsed = _parse(_update(_message(text=INVITE_TEXT)), invite_index)

    assert _only(parsed).text == "/start"
    assert [start.code for start in parsed.invite_starts] == [INVITE_TEXT.removeprefix("/start inv-")]


def test_unknown_sender_press_is_reported_as_stale_and_asks_nothing(index: ProfileIndex) -> None:
    """R-K35: the press id is kept for the alert; no request to join."""
    parsed = _pressed(index, sender=UNKNOWN_USER_ID)

    assert len(parsed.stale_presses) == 1
    assert parsed.join_asks == []
    assert parsed.messages == []
    assert parsed.callback_query_ids == []


_FAKE_API_VALUE = "not-a-real-one"


async def test_a_documents_own_name_reaches_the_media_file(index: ProfileIndex, tmp_path: Path) -> None:
    """D10: ``document.file_name`` comes through the parser and the fetcher, without its path."""
    body = b"%PDF-1.7\n" + bytes(20)
    document = {"file_id": "BQfake-doc", "mime_type": "application/pdf", "file_name": "../F001-123.pdf"}
    msg = _only(_parse(_update(_message(document=document)), index))

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.startswith("/file/"):
            return httpx.Response(200, content=body)
        return httpx.Response(200, json={"ok": True, "result": {"file_path": "documents/file_1.pdf"}})

    caps = MediaMaxBytes(image=1000, pdf=1000, xml=1000, zip=1000)
    limits = MediaLimits(max_megapixels=1, max_bytes=caps, zip_max_entries=1, zip_max_ratio=1)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        source = TelegramMediaSource(TelegramClient(http, token=_FAKE_API_VALUE))
        media = ChannelMedia({"telegram": source}, tmp_path / "work", limits)
        file = await media.read("telegram", msg.attachments[0])

    assert (file.name, file.data) == ("F001-123.pdf", body)


@pytest.mark.parametrize(
    ("written", "phone"),
    [("+51 987 654 321", "+51987654321"), ("987654321", "987654321")],
)
def test_a_telegram_contact_gives_only_its_number(written: str, phone: str, index: ProfileIndex) -> None:
    """R-K38, E-D682: the card's name, vcard and ``user_id`` are dropped at the adapter."""
    contact = {"phone_number": written, "first_name": "Persona", "user_id": 42, "vcard": "BEGIN:VCARD"}

    (message,) = _parse(_update(_message(contact=contact)), index).messages

    assert message.shared_card == SharedCard((phone,))
    assert message.text == ""
    assert "Persona" not in repr(message)
