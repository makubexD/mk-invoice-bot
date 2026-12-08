"""Tests for the outbound WhatsApp payload builders (R-3.2)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest

from invoicebot.channels.base import Button, OutboundMessage
from invoicebot.channels.whatsapp.payloads import (
    BUTTONS_LABEL_MAX_CHARS,
    LIST_ROW_TITLE_MAX_CHARS,
    buttons_payload,
    document_payload,
    list_payload,
    template_payload,
    text_payload,
)
from invoicebot.channels.whatsapp.transport import _free_form_payload
from invoicebot.config.checks import BUTTON_TITLE_MAX

TO = "51999999999"


def _buttons(count: int, *, title: str = "Opción") -> list[Button]:
    return [Button(id=f"{index}:choose", title=title) for index in range(count)]


def test_text_payload_matches_meta_shape() -> None:
    """R-3.2: a text reply is a text message whose body sits under text.body."""
    assert text_payload(TO, "hola") == {
        "messaging_product": "whatsapp",
        "to": TO,
        "type": "text",
        "text": {"body": "hola"},
    }


def test_buttons_payload_builds_two_reply_buttons() -> None:
    """R-3.2: the unmatched-buyer menu is one interactive message with reply buttons."""
    buttons = [
        Button(id="1:personal_google", title="Mi empresa"),
        Button(id="2:work_microsoft", title="Trabajo"),
    ]
    assert buttons_payload(TO, "¿A qué flujo?", buttons) == {
        "messaging_product": "whatsapp",
        "to": TO,
        "type": "interactive",
        "interactive": {
            "type": "button",
            "body": {"text": "¿A qué flujo?"},
            "action": {
                "buttons": [
                    {
                        "type": "reply",
                        "reply": {"id": "1:personal_google", "title": "Mi empresa"},
                    },
                    {
                        "type": "reply",
                        "reply": {"id": "2:work_microsoft", "title": "Trabajo"},
                    },
                ]
            },
        },
    }


@pytest.mark.parametrize(
    ("buttons", "match"),
    [
        (_buttons(4), "1-3"),
        ([Button(id="1:choose", title="x" * 21)], "1-20"),
        (
            [
                Button(id="1:choose", title="Uno"),
                Button(id="1:choose", title="Dos"),
            ],
            "unique",
        ),
        ([], "1-3"),
    ],
    ids=["four-buttons", "title-too-long", "duplicate-ids", "no-buttons"],
)
def test_buttons_payload_rejects_broken_limits(buttons: list[Button], match: str) -> None:
    """R-3.2: a button menu outside Meta's limits is rejected before sending."""
    with pytest.raises(ValueError, match=match):
        buttons_payload(TO, "¿A qué flujo?", buttons)


def test_list_payload_builds_ten_rows() -> None:
    """R-3.2: a flow menu is one interactive list with a section of up to ten rows."""
    rows = _buttons(10)
    payload = list_payload(TO, "Elegí el flujo", "Ver opciones", rows)
    assert payload["messaging_product"] == "whatsapp"
    assert payload["to"] == TO
    assert payload["type"] == "interactive"
    assert payload["interactive"] == {
        "type": "list",
        "body": {"text": "Elegí el flujo"},
        "action": {
            "button": "Ver opciones",
            "sections": [{"rows": [{"id": row.id, "title": "Opción"} for row in rows]}],
        },
    }


@pytest.mark.parametrize(
    ("rows", "match"),
    [
        (_buttons(11), "1-10"),
        (_buttons(1, title="x" * 25), "1-24"),
    ],
    ids=["eleven-rows", "row-title-too-long"],
)
def test_list_payload_rejects_broken_limits(rows: list[Button], match: str) -> None:
    """R-3.2: a list menu outside Meta's limits is rejected before sending."""
    with pytest.raises(ValueError, match=match):
        list_payload(TO, "Elegí el flujo", "Ver opciones", rows)


def test_document_payload_matches_meta_shape() -> None:
    """D194: a document message references the uploaded media id with its filename and caption."""
    assert document_payload(TO, "m1", "factura.pdf", "Tu factura") == {
        "messaging_product": "whatsapp",
        "recipient_type": "individual",
        "to": TO,
        "type": "document",
        "document": {"id": "m1", "filename": "factura.pdf", "caption": "Tu factura"},
    }


def test_document_payload_rejects_a_caption_over_the_limit() -> None:
    """D194: a caption above 1024 characters is rejected before sending."""
    with pytest.raises(ValueError, match="1-1024"):
        document_payload(TO, "m1", "factura.pdf", "x" * 1025)


def test_template_payload_builds_body_component() -> None:
    """R-3.2: a completion template carries its body parameters as text parameters."""
    assert template_payload(TO, "invoice_done", "es_PE", ["hola"]) == {
        "messaging_product": "whatsapp",
        "to": TO,
        "type": "template",
        "template": {
            "name": "invoice_done",
            "language": {"code": "es_PE"},
            "components": [{"type": "body", "parameters": [{"type": "text", "text": "hola"}]}],
        },
    }


def test_template_payload_without_params_omits_components() -> None:
    """R-3.2: a template with no body parameters has no components key."""
    payload = template_payload(TO, "invoice_done", "es_PE", [])
    assert payload == {
        "messaging_product": "whatsapp",
        "to": TO,
        "type": "template",
        "template": {"name": "invoice_done", "language": {"code": "es_PE"}},
    }
    assert "components" not in payload["template"]


def test_configured_button_title_fits_whatsapp_limits() -> None:
    """R-1.7: a configured button title must fit the WhatsApp button and list-row caps."""
    assert BUTTON_TITLE_MAX <= BUTTONS_LABEL_MAX_CHARS
    assert BUTTON_TITLE_MAX <= LIST_ROW_TITLE_MAX_CHARS


def test_list_payload_rows_hold_a_description_only_when_set() -> None:
    """R-G3: a described row carries its description; a plain row stays id and title."""
    rows = [Button(id="a", title="G-1", description="Grifo Sur"), Button(id="b", title="G-2")]
    payload = list_payload(TO, "Elegí", "Ver", rows)

    assert payload["interactive"]["action"]["sections"][0]["rows"] == [
        {"id": "a", "title": "G-1", "description": "Grifo Sur"},
        {"id": "b", "title": "G-2"},
    ]


def test_free_form_payload_uses_a_list_for_described_buttons_and_reply_buttons_otherwise() -> None:
    """R-G3, D13: two described buttons go as a list; two plain ones stay reply buttons."""
    base = {"channel": "whatsapp", "recipient": TO, "profile_id": "p", "text": "Elegí"}
    described = OutboundMessage(
        **base,
        buttons=[Button(id="a", title="G-1", description="x"), Button(id="b", title="G-2", description="y")],
    )
    plain = OutboundMessage(**base, buttons=[Button(id="a", title="G-1"), Button(id="b", title="G-2")])

    assert _free_form_payload(TO, described)["interactive"]["type"] == "list"
    assert _free_form_payload(TO, plain)["interactive"]["type"] == "button"


USER_ID = "PE.A000000000000000001"


@pytest.mark.parametrize(
    "build",
    [
        lambda to: text_payload(to, "hola"),
        lambda to: buttons_payload(to, "hola", _buttons(1)),
        lambda to: list_payload(to, "hola", "Ver", _buttons(4)),
        lambda to: document_payload(to, "MEDIA1", "a.xlsx", "hola"),
        lambda to: template_payload(to, "invoice_done", "es", ["hola"]),
    ],
    ids=["text", "buttons", "list", "document", "template"],
)
def test_every_payload_addresses_a_user_id_with_recipient(build: Callable[[str], dict[str, Any]]) -> None:
    """E-D214: a user id goes in ``recipient`` and a phone number in ``to``, never both."""
    by_id, by_phone = build(USER_ID), build(TO)

    assert (by_id.get("recipient"), by_id.get("to")) == (USER_ID, None)
    assert (by_phone.get("to"), by_phone.get("recipient")) == (TO, None)
