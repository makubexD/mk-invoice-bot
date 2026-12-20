"""Tests for parsing Meta WhatsApp webhooks into canonical messages (R-1.2, R-1.9)."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest

from invoicebot.channels.base import (
    INBOUND_TEXT_MAX_CHARS,
    Attachment,
    AttachmentKind,
    InboundMessage,
    SharedCard,
)
from invoicebot.channels.profiles import ProfileIndex
from invoicebot.channels.sender_hash import sender_hash
from invoicebot.channels.whatsapp.client import WhatsAppClient
from invoicebot.channels.whatsapp.media import WhatsAppMediaSource
from invoicebot.channels.whatsapp.parse import ParsedWebhook, for_number, parse_webhook
from invoicebot.channels.whatsapp.payloads import BUTTON_ID_MAX_CHARS
from invoicebot.config.loader import load_config
from invoicebot.config.models import Config, MediaLimits, MediaMaxBytes
from invoicebot.kernel.files import ChannelMedia
from invoicebot.kernel.people import WHATSAPP_CODE_PATTERN
from invoicebot.store.whatsapp_ids import Binding

EXAMPLE = Path(__file__).resolve().parents[2] / "config" / "example.yaml"
OWNER_NUMBER = "51999999999"
SECOND_NUMBER = "51988888888"
UNKNOWN_NUMBER = "51900000000"
HASH_KEY = "synthetic-hash-key"
EPOCH = "1700000000"
RECEIVED_AT = datetime(2023, 11, 14, 22, 13, 20, tzinfo=UTC)


@pytest.fixture(scope="module")
def cfg() -> Config:
    return load_config(EXAMPLE)


@pytest.fixture(scope="module")
def index(cfg: Config) -> ProfileIndex:
    return ProfileIndex.from_config(cfg)


def _message(
    *,
    sender: str = OWNER_NUMBER,
    message_id: str = "wamid.1",
    message_type: str = "text",
    timestamp: str = EPOCH,
    **fields: Any,
) -> dict[str, Any]:
    return {
        "from": sender,
        "id": message_id,
        "timestamp": timestamp,
        "type": message_type,
        **fields,
    }


def _payload(*messages: Any) -> dict[str, Any]:
    return {
        "object": "whatsapp_business_account",
        "entry": [
            {
                "id": "WABA_ID",
                "changes": [
                    {
                        "field": "messages",
                        "value": {
                            "messaging_product": "whatsapp",
                            "messages": list(messages),
                        },
                    }
                ],
            }
        ],
    }


def _parse(
    payload: dict[str, Any],
    index: ProfileIndex,
    *,
    owner_profile: str = "yo",
    admin_profiles: frozenset[str] = frozenset(),
    bindings: dict[str, Binding] | None = None,
) -> ParsedWebhook:
    return parse_webhook(
        payload,
        index,
        owner_profile=owner_profile,
        admin_profiles=admin_profiles,
        sender_hash_key=HASH_KEY,
        bindings=bindings,
    )


def _only(parsed: ParsedWebhook) -> InboundMessage:
    assert len(parsed.messages) == 1
    return parsed.messages[0]


def test_text_message_becomes_canonical_message(index: ProfileIndex) -> None:
    """R-1.9: a text message becomes one canonical InboundMessage with a UTC timestamp."""
    parsed = _parse(_payload(_message(text={"body": "hola"})), index)

    assert parsed == ParsedWebhook(
        messages=[
            InboundMessage(
                channel="whatsapp",
                external_id="wamid.1",
                profile_id="yo",
                sender_role="owner",
                text="hola",
                received_at=RECEIVED_AT,
            )
        ],
        unknown_senders=[],
    )


def test_image_with_caption_is_a_photo(index: ProfileIndex) -> None:
    """R-1.9: an image maps to a photo attachment referenced by media id, caption as text."""
    image = {"id": "MEDIA1", "mime_type": "image/jpeg", "caption": "mi boleta"}
    message = _only(_parse(_payload(_message(message_type="image", image=image)), index))

    assert message.attachments == [Attachment(kind="photo", media_ref="MEDIA1", mime="image/jpeg", size=0)]
    assert message.text == "mi boleta"


@pytest.mark.parametrize(
    ("mime", "kind"),
    [
        ("application/pdf", "pdf"),
        ("text/xml", "xml"),
        ("application/xml", "xml"),
    ],
)
def test_document_kind_follows_mime(index: ProfileIndex, mime: str, kind: AttachmentKind) -> None:
    """R-1.9: a PDF or XML document maps to its attachment kind."""
    document = {"id": "MEDIA2", "mime_type": mime}
    message = _only(_parse(_payload(_message(message_type="document", document=document)), index))

    assert message.attachments == [Attachment(kind=kind, media_ref="MEDIA2", mime=mime, size=0)]


def test_image_document_is_a_photo(index: ProfileIndex) -> None:
    """R-1.9: an image sent as a document still maps to the photo kind."""
    document = {"id": "MEDIA3", "mime_type": "image/png"}
    message = _only(_parse(_payload(_message(message_type="document", document=document)), index))

    assert message.attachments == [Attachment(kind="photo", media_ref="MEDIA3", mime="image/png", size=0)]


@pytest.mark.parametrize(
    ("interactive", "button_id"),
    [
        ({"button_reply": {"id": "12:confirm", "title": "Sí"}}, "12:confirm"),
        ({"list_reply": {"id": "12:cancel", "title": "No"}}, "12:cancel"),
    ],
)
def test_interactive_reply_sets_button_id(
    index: ProfileIndex, interactive: dict[str, Any], button_id: str
) -> None:
    """R-1.9: a pressed button or list row sets button_id and carries no attachment."""
    message = _only(_parse(_payload(_message(message_type="interactive", interactive=interactive)), index))

    assert message.button_id == button_id
    assert message.attachments == []
    assert message.text == ""


def test_interactive_reply_id_over_the_button_cap_sets_no_button(index: ProfileIndex) -> None:
    """R-1.9: a reply id longer than a button id can be is not taken as a button press."""
    interactive = {"button_reply": {"id": "x" * (BUTTON_ID_MAX_CHARS + 1), "title": "Sí"}}
    parsed = _parse(_payload(_message(message_type="interactive", interactive=interactive)), index)

    assert parsed.messages == []
    assert len(parsed.unreadable) == 1


def test_quoted_message_sets_reply_to_external_id(index: ProfileIndex) -> None:
    """R-1.9: context.id from a quoted message becomes reply_to_external_id."""
    message = _only(_parse(_payload(_message(context={"id": "wamid.0"}, text={"body": "respondo"})), index))

    assert message.reply_to_external_id == "wamid.0"


def test_unknown_sender_is_skipped_and_only_hashed(index: ProfileIndex) -> None:
    """R-1.2: a non-allowlisted sender yields no message and is kept only as a hash."""
    parsed = _parse(
        _payload(_message(sender=UNKNOWN_NUMBER, text={"body": "hola"})),
        index,
    )

    assert parsed.messages == []
    assert parsed.unknown_senders == [sender_hash(HASH_KEY, UNKNOWN_NUMBER)]
    assert UNKNOWN_NUMBER not in repr(parsed)


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {
            "entry": [
                {
                    "changes": [
                        {
                            "field": "messages",
                            "value": {
                                "statuses": [{"id": "wamid.X", "status": "delivered"}],
                            },
                        }
                    ]
                }
            ]
        },
        {
            "entry": [
                {
                    "changes": [
                        {
                            "field": "message_template_status_update",
                            "value": {"messages": [_message(text={"body": "hola"})]},
                        }
                    ]
                }
            ]
        },
    ],
)
def test_payload_without_messages_is_empty(index: ProfileIndex, payload: dict[str, Any]) -> None:
    """R-1.9: a status-only, empty or non-message change yields nothing and does not raise."""
    assert _parse(payload, index) == ParsedWebhook(messages=[], unknown_senders=[])


@pytest.mark.parametrize(
    ("sender", "owner_profile", "admin_profiles", "role"),
    [
        (OWNER_NUMBER, "yo", frozenset(), "owner"),
        (SECOND_NUMBER, "yo", frozenset({"asistente"}), "admin"),
        (SECOND_NUMBER, "yo", frozenset(), "sender"),
    ],
)
def test_sender_role_follows_the_profile(
    index: ProfileIndex,
    sender: str,
    owner_profile: str,
    admin_profiles: frozenset[str],
    role: str,
) -> None:
    """R-1.2: the sender role comes from the owner and admin profile sets."""
    parsed = _parse(
        _payload(_message(sender=sender, text={"body": "hola"})),
        index,
        owner_profile=owner_profile,
        admin_profiles=admin_profiles,
    )

    assert _only(parsed).sender_role == role


def test_two_messages_keep_payload_order(index: ProfileIndex) -> None:
    """R-1.9: several messages in one payload are returned in payload order."""
    payload = _payload(
        _message(message_id="wamid.1", text={"body": "uno"}),
        _message(message_id="wamid.2", text={"body": "dos"}),
    )
    parsed = _parse(payload, index)

    assert [message.external_id for message in parsed.messages] == ["wamid.1", "wamid.2"]
    assert [message.text for message in parsed.messages] == ["uno", "dos"]


def test_unsupported_message_type_is_empty_but_kept(index: ProfileIndex) -> None:
    """R-1.9: an unsupported message type stays a message with no attachment and empty text."""
    message = _only(_parse(_payload(_message(message_type="location", location={})), index))

    assert message.attachments == []
    assert message.text == ""
    assert not message.refused_file


@pytest.mark.parametrize("message_type", ["audio", "video", "sticker"])
def test_audio_video_and_stickers_are_refused(index: ProfileIndex, message_type: str) -> None:
    """BR-E07: audio, video and stickers are marked refused."""
    payload = _payload(_message(message_type=message_type, **{message_type: {"id": "MEDIA1"}}))
    message = _only(_parse(payload, index))

    assert message.attachments == []
    assert message.refused_file


@pytest.mark.parametrize("message_type", ["reaction", "system"])
def test_service_events_from_a_known_sender_are_dropped(index: ProfileIndex, message_type: str) -> None:
    """BR-E07: a reaction or system event makes no message, so nothing answers it."""
    parsed = _parse(_payload(_message(message_type=message_type)), index)

    assert parsed.messages == []
    assert parsed.unreadable == []


def test_document_with_unsupported_mime_has_no_attachment(index: ProfileIndex) -> None:
    """BR-E07: a document with an unknown mime type keeps no attachment and is marked refused."""
    document = {"id": "MEDIA4", "mime_type": "application/zip"}
    message = _only(_parse(_payload(_message(message_type="document", document=document)), index))

    assert message.attachments == []
    assert message.text == ""
    assert message.refused_file


def test_zip_document_is_refused_and_kept_as_archive(index: ProfileIndex) -> None:
    """R-G55: a .zip document is refused and keeps its cleaned name as an archive."""
    document = {"id": "MEDIA5", "mime_type": "application/zip", "filename": "../estados.ZIP"}
    message = _only(_parse(_payload(_message(message_type="document", document=document)), index))

    assert message.refused_file
    assert message.attachments == []
    assert message.archive == Attachment(
        kind="zip", media_ref="MEDIA5", mime="application/zip", size=0, name="estados.ZIP"
    )


def test_docx_document_is_refused_without_archive(index: ProfileIndex) -> None:
    """R-G55: a document that is not a .zip keeps no archive."""
    document = {
        "id": "MEDIA6",
        "mime_type": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "filename": "carta.docx",
    }
    message = _only(_parse(_payload(_message(message_type="document", document=document)), index))

    assert message.refused_file
    assert message.archive is None


def test_text_nul_is_replaced_with_a_space(index: ProfileIndex) -> None:
    """R-12.8: a NUL in the text body becomes a space so the text can be stored."""
    message = _only(_parse(_payload(_message(text={"body": "ho\x00la"})), index))

    assert message.text == "ho la"


def test_image_caption_drops_bidi_override(index: ProfileIndex) -> None:
    """R-12.8: a bidi override in an image caption becomes a space."""
    image = {"id": "MEDIA1", "mime_type": "image/jpeg", "caption": "hola\u202emundo"}
    message = _only(_parse(_payload(_message(message_type="image", image=image)), index))

    assert message.text == "hola mundo"
    assert "\u202e" not in message.text


def test_plain_text_is_unchanged(index: ProfileIndex) -> None:
    """R-12.8: text without unsafe characters is kept as sent."""
    message = _only(_parse(_payload(_message(text={"body": "hola"})), index))

    assert message.text == "hola"


def test_malformed_messages_are_skipped(index: ProfileIndex) -> None:
    """R-1.9: a non-numeric timestamp and a non-dict message are skipped without raising."""
    payload = _payload(
        _message(timestamp="yesterday", text={"body": "hola"}),
        "not a message",
    )

    unreadable = [sender_hash(HASH_KEY, OWNER_NUMBER), None]
    assert _parse(payload, index) == ParsedWebhook(unreadable=unreadable)


def test_text_at_the_cap_is_kept(index: ProfileIndex) -> None:
    """R-1.9, D220: a text body of exactly 4096 characters parses to one message with that text."""
    body = "a" * INBOUND_TEXT_MAX_CHARS

    message = _only(_parse(_payload(_message(text={"body": body})), index))

    assert message.text == body


def test_text_over_the_cap_is_dropped(index: ProfileIndex) -> None:
    """R-1.9, D220: a text body of 4097 characters parses to no message and no unknown sender."""
    parsed = _parse(_payload(_message(text={"body": "a" * (INBOUND_TEXT_MAX_CHARS + 1)})), index)

    assert parsed == ParsedWebhook(unreadable=[sender_hash(HASH_KEY, OWNER_NUMBER)])


def test_image_caption_over_the_cap_is_dropped(index: ProfileIndex) -> None:
    """R-1.9, D220: an image whose caption is 4097 characters parses to no message."""
    image = {"id": "MEDIA1", "mime_type": "image/jpeg", "caption": "a" * (INBOUND_TEXT_MAX_CHARS + 1)}

    parsed = _parse(_payload(_message(message_type="image", image=image)), index)

    assert parsed.messages == []


@pytest.mark.parametrize(
    ("message_type", "media_ref", "mime"),
    [
        ("image", "../x", "image/jpeg"),
        ("document", "a" * 129, "application/pdf"),
    ],
)
def test_bad_media_id_parses_like_a_missing_id(
    index: ProfileIndex, message_type: str, media_ref: str, mime: str
) -> None:
    """D228: a media id that is not a Graph id is dropped at parse, the same way a missing id is."""
    bad = _parse(
        _payload(_message(message_type=message_type, **{message_type: {"id": media_ref, "mime_type": mime}})),
        index,
    )
    missing = _parse(
        _payload(_message(message_type=message_type, **{message_type: {"mime_type": mime}})), index
    )

    assert bad == missing


def test_media_id_at_the_length_cap_is_kept(index: ProfileIndex) -> None:
    """D228: a valid 128-character media id still parses as an attachment."""
    document = {"id": "a" * 128, "mime_type": "application/pdf"}
    message = _only(_parse(_payload(_message(message_type="document", document=document)), index))

    assert message.attachments == [
        Attachment(kind="pdf", media_ref="a" * 128, mime="application/pdf", size=0)
    ]


@pytest.mark.parametrize(
    ("button", "button_id"),
    [
        ({"payload": "k_avisos", "text": "Ver avisos"}, "k_avisos"),
        ({"text": "Ver avisos"}, None),
        ({"payload": ""}, None),
        ({"payload": "x" * 257}, None),
    ],
    ids=["payload", "no payload", "empty", "too long"],
)
def test_template_quick_reply_sets_button_id(
    index: ProfileIndex, button: dict[str, str], button_id: str | None
) -> None:
    """R-Q8: the payload of a template's button is its id; without a usable one the message is empty."""
    message = _only(_parse(_payload(_message(message_type="button", button=button)), index))

    assert message.button_id == button_id
    assert message.text == ""


USER_ID = "PE.A000000000000000001"
CODE_PATTERN = re.compile(r"inv-([A-Z0-9]{8})", re.IGNORECASE)


def _username_message(**fields: Any) -> dict[str, Any]:
    """A message of a user with a username: no ``from``, only the business-scoped id."""
    message = _message(from_user_id=USER_ID, **{"text": {"body": "hola"}, **fields})
    del message["from"]
    return message


def _bound(profile_id: str, number: str | None = None) -> dict[str, Binding]:
    return {USER_ID: Binding(USER_ID, profile_id, number)}


@pytest.mark.parametrize("number", [None, OWNER_NUMBER])
def test_a_bound_user_id_without_a_phone_is_its_profile(index: ProfileIndex, number: str | None) -> None:
    """R-1.9: a message with only a user id reaches the profile it is bound to."""
    parsed = _parse(_payload(_username_message()), index, bindings=_bound("yo", number))

    assert _only(parsed).profile_id == "yo"
    assert parsed.learned == []


@pytest.mark.parametrize(
    "bindings",
    [{}, _bound("gone"), _bound("yo", UNKNOWN_NUMBER)],
    ids=["unbound", "removed-profile", "number-no-longer-theirs"],
)
def test_a_user_id_that_names_nobody_is_ignored_by_digest(
    index: ProfileIndex, bindings: dict[str, Binding]
) -> None:
    """R-1.2: an unbound or stale user id is reported only through its digest."""
    parsed = _parse(_payload(_username_message()), index, bindings=bindings)

    assert parsed == ParsedWebhook(unknown_senders=[sender_hash(HASH_KEY, USER_ID)])


def test_the_phone_wins_and_teaches_the_binding(index: ProfileIndex) -> None:
    """R-1.9: with both present the phone identifies the person, and the id is bound to them."""
    payload = _payload(_message(from_user_id=USER_ID, text={"body": "a"}), _username_message(id="wamid.2"))

    parsed = _parse(payload, index, bindings=_bound("someone-else"))

    assert [message.profile_id for message in parsed.messages] == ["yo", "yo"]
    assert parsed.learned == [Binding(USER_ID, "yo", OWNER_NUMBER)]


@pytest.mark.parametrize("user_id", ["maria_perez", "PE." + "9" * 129, "pe.A1", 7])
def test_a_message_without_a_readable_sender_is_counted(index: ProfileIndex, user_id: object) -> None:
    """R-1.2: a message that names no sender is never dropped in silence."""
    message = _username_message()
    message["from_user_id"] = user_id

    assert _parse(_payload(message), index) == ParsedWebhook(unreadable=[None])


def test_a_malformed_message_of_a_known_sender_is_counted(index: ProfileIndex) -> None:
    """R-1.2: an unreadable message keeps the sender's digest."""
    parsed = _parse(_payload(_message(text={})), index)

    assert parsed == ParsedWebhook(unreadable=[sender_hash(HASH_KEY, OWNER_NUMBER)])


def test_a_code_from_an_unknown_sender_is_a_code_start(cfg: Config) -> None:
    """R-K26: an unknown sender's whole text may be a code; its repr never shows it."""
    index = ProfileIndex.from_config(cfg, invite_pattern=CODE_PATTERN)

    parsed = _parse(_payload(_username_message(text={"body": " Inv-abcd2345 "})), index)

    [start] = parsed.code_starts
    assert (start.code, start.user_id, start.number) == ("ABCD2345", USER_ID, None)
    assert "ABCD2345" not in repr(start)
    assert parsed.unknown_senders == []


def test_a_code_from_a_numbered_sender_without_a_user_id_is_a_code_start(cfg: Config) -> None:
    """E-D221: a wa.me link opened from an ordinary account may carry only the number."""
    index = ProfileIndex.from_config(cfg, invite_pattern=CODE_PATTERN)
    message = _message(**{"from": "51900000000", "text": {"body": "inv-ABCD2345"}})

    parsed = _parse(_payload(message), index)

    [start] = parsed.code_starts
    assert (start.code, start.user_id, start.number) == ("ABCD2345", None, "51900000000")


@pytest.mark.parametrize(
    ("message_type", "stale", "asks"),
    [("interactive", 1, 0), ("button", 1, 0), ("text", 0, 1), ("reaction", 0, 0)],
)
def test_unknown_sender_press_never_asks_to_join(
    cfg: Config, message_type: str, stale: int, asks: int
) -> None:
    """R-K30, R-K35: a press is reported to be answered, a message asks to join."""
    erp_index = ProfileIndex.from_config(cfg, invite_pattern=WHATSAPP_CODE_PATTERN)
    message = _message(sender=UNKNOWN_NUMBER, message_type=message_type, text={"body": "hola"})

    parsed = _parse(_payload(message), erp_index)

    assert (len(parsed.stale_presses), len(parsed.join_asks)) == (stale, asks)


_FAKE_API_VALUE = "not-a-real-one"


async def test_a_documents_own_name_reaches_the_media_file(index: ProfileIndex, tmp_path: Path) -> None:
    """D10: ``document.filename`` comes through the parser and the fetcher, without its path."""
    body = b"%PDF-1.7\n" + bytes(20)
    document = {"id": "1234567890", "mime_type": "application/pdf", "filename": "a\\F001-123.pdf"}
    msg = _only(_parse(_payload(_message(message_type="document", document=document)), index))

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "graph.facebook.com":
            info = {"url": "https://mmg.whatsapp.net/v/media", "mime_type": "application/pdf"}
            return httpx.Response(200, json=info | {"file_size": len(body)})
        return httpx.Response(200, content=body)

    caps = MediaMaxBytes(image=1000, pdf=1000, xml=1000, zip=1000)
    limits = MediaLimits(max_megapixels=1, max_bytes=caps, zip_max_entries=1, zip_max_ratio=1)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        client = WhatsAppClient(http, phone_number_id="1", graph_api_version="v23.0", token=_FAKE_API_VALUE)
        media = ChannelMedia({"whatsapp": WhatsAppMediaSource(client)}, tmp_path / "work", limits)
        file = await media.read("whatsapp", msg.attachments[0])

    assert (file.name, file.data) == ("F001-123.pdf", body)


def _card(*phones: dict[str, str]) -> dict[str, Any]:
    name = {"formatted_name": "Persona De Ejemplo"}
    return {"name": name, "emails": [{"email": "a@example.com"}], "phones": list(phones)}


@pytest.mark.parametrize(
    ("cards", "phones"),
    [
        ([_card({"phone": "987 654 321"})], ("987654321",)),
        ([_card({"phone": "+34 612 345 678"})], ("+34612345678",)),
        ([_card({"phone": "987 654 321", "wa_id": "51987654321"})], ("+51987654321",)),
        ([_card({"phone": "+51 987 654 321"}, {"phone": "+51987654321"})], ("+51987654321",)),
        ([_card({"phone": "call me"}, {"phone": "1" * 16})], ()),
        ([_card(*({"phone": f"+3461234567{n}"} for n in range(6)))], 4),
    ],
)
def test_a_contact_card_gives_only_its_phone_numbers(
    cards: list[dict[str, Any]], phones: tuple[str, ...] | int, index: ProfileIndex
) -> None:
    """R-K38, E-D682: numbers only, at most four; the name and e-mail are dropped at the adapter."""
    message = _only(_parse(_payload(_message(message_type="contacts", contacts=cards)), index))

    card = message.shared_card
    assert card is not None
    assert (len(card.phones) if isinstance(phones, int) else card.phones) == phones
    assert (card.cards, message.text) == (1, "")
    assert "Ejemplo" not in repr(message)
    assert "shared_card" not in message.model_dump()


def test_two_cards_give_no_number(index: ProfileIndex) -> None:
    """R-K38: more than one card is only counted."""
    cards = [_card({"phone": "+51987654321"}), _card({"phone": "+51912345678"})]

    message = _only(_parse(_payload(_message(message_type="contacts", contacts=cards)), index))

    assert message.shared_card == SharedCard(cards=2)


def _addressed_to(payload: dict[str, Any], number_id: str | None) -> dict[str, Any]:
    if number_id is not None:
        payload["entry"][0]["changes"][0]["value"]["metadata"] = {"phone_number_id": number_id}
    return payload


@pytest.mark.parametrize(
    ("addressed", "kept"),
    [("111", 1), ("999", 0), (None, 1)],
    ids=["our number", "another number of the app", "no metadata"],
)
def test_message_for_another_number_of_the_app_is_ignored(
    index: ProfileIndex, addressed: str | None, kept: int
) -> None:
    """R-1.2: only messages addressed to the configured phone_number_id are handled."""
    payload = _addressed_to(_payload(_message(text={"body": "hola"})), addressed)

    kept_payload, dropped = for_number(payload, "111")
    parsed = _parse(kept_payload, index)

    assert len(parsed.messages) == kept
    assert dropped == 1 - kept
    assert parsed.unknown_senders == []


def test_for_number_keeps_the_other_changes_and_odd_shapes(index: ProfileIndex) -> None:
    """R-1.2: only the other number's change goes; malformed entries pass to the parser as before."""
    ours = _payload(_message(text={"body": "hola"}))["entry"][0]["changes"][0]
    theirs = _addressed_to(_payload(_message(message_id="wamid.2", text={"body": "x"})), "999")["entry"][0][
        "changes"
    ][0]
    payload = {"entry": [{"changes": [ours, theirs, "junk"]}, "junk"]}

    kept, dropped = for_number(payload, "111")

    assert kept["entry"] == [{"changes": [ours, "junk"]}, "junk"]
    assert dropped == 1


def test_a_code_from_a_known_sender_is_never_stored(cfg: Config) -> None:
    """R-K26: a known sender may send a code meant for another; the stored text is "/start", not the code."""
    index = ProfileIndex.from_config(cfg, invite_pattern=CODE_PATTERN)

    message = _only(_parse(_payload(_message(text={"body": "inv-ABCD2345"})), index))

    assert message.text == "/start"
    assert "ABCD2345" not in repr(message)
