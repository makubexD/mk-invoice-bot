"""Build Meta WhatsApp Cloud API outbound payloads (R-3.2).

Pure functions only: each builder returns the JSON body for ``/messages`` and
rejects a value outside Meta's documented limits before the caller sends it.
Reply ids come from the shared codec in ``invoicebot.channels.buttons``.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Any

from invoicebot.channels.base import BUTTONS_LABEL_MAX_CHARS as BUTTONS_LABEL_MAX_CHARS
from invoicebot.channels.base import INTERACTIVE_BODY_MAX_CHARS as INTERACTIVE_BODY_MAX_CHARS
from invoicebot.channels.base import TEXT_MAX_CHARS as TEXT_MAX_CHARS
from invoicebot.channels.base import Button
from invoicebot.channels.buttons import ACTION_MAX_CHARS as ACTION_MAX_CHARS
from invoicebot.channels.buttons import button_id as button_id
from invoicebot.channels.buttons import parse_button_id as parse_button_id

PRODUCT = "whatsapp"
BUTTONS_MAX_COUNT = 3
BUTTON_ID_MAX_CHARS = 256
LIST_ROWS_MAX_COUNT = 10
LIST_ROW_TITLE_MAX_CHARS = 24
DOCUMENT_CAPTION_MAX_CHARS = 1024

_MIN_LENGTH = 1


#: A business-scoped user id: country code, a period, up to 128 alphanumerics (E-D214).
USER_ID_PATTERN = r"[A-Z]{2}\.[A-Za-z0-9]{1,128}"


def _address(to: str) -> dict[str, str]:
    """Address a user id with ``recipient`` and a phone number with ``to``, never both (E-D214)."""
    return {"recipient" if re.fullmatch(USER_ID_PATTERN, to) else "to": to}


def _check_chars(value: str, *, maximum: int, field: str) -> None:
    """Raise ValueError when a text field is empty or above its character limit."""
    if not _MIN_LENGTH <= len(value) <= maximum:
        raise ValueError(f"{field} must be 1-{maximum} characters, got {len(value)}")


def _check_count(count: int, *, maximum: int, field: str) -> None:
    """Raise ValueError when a list is empty or above its item limit."""
    if not _MIN_LENGTH <= count <= maximum:
        raise ValueError(f"{field} count must be 1-{maximum}, got {count}")


def _check_unique_ids(buttons: Sequence[Button], *, field: str) -> None:
    """Raise ValueError when two buttons or rows share an id, which Meta rejects."""
    if len({button.id for button in buttons}) != len(buttons):
        raise ValueError(f"{field} ids must be unique")


def text_payload(to: str, body: str) -> dict[str, Any]:
    """Build a plain text message with a body of 1-4096 characters."""
    _check_chars(body, maximum=TEXT_MAX_CHARS, field="body")
    return {
        "messaging_product": PRODUCT,
        **_address(to),
        "type": "text",
        "text": {"body": body},
    }


def buttons_payload(to: str, body: str, buttons: Sequence[Button]) -> dict[str, Any]:
    """Build an interactive message with 1-3 unique reply buttons."""
    _check_chars(body, maximum=INTERACTIVE_BODY_MAX_CHARS, field="body")
    _check_count(len(buttons), maximum=BUTTONS_MAX_COUNT, field="buttons")
    for button in buttons:
        _check_chars(button.id, maximum=BUTTON_ID_MAX_CHARS, field="button id")
        _check_chars(button.title, maximum=BUTTONS_LABEL_MAX_CHARS, field="button title")
    _check_unique_ids(buttons, field="button")
    return {
        "messaging_product": PRODUCT,
        **_address(to),
        "type": "interactive",
        "interactive": {
            "type": "button",
            "body": {"text": body},
            "action": {
                "buttons": [
                    {"type": "reply", "reply": {"id": button.id, "title": button.title}} for button in buttons
                ]
            },
        },
    }


def _row(row: Button) -> dict[str, str]:
    """Build one list row, with its description only when it has one (R-G3)."""
    built = {"id": row.id, "title": row.title}
    if row.description is not None:
        built["description"] = row.description
    return built


def list_payload(to: str, body: str, button_label: str, rows: Sequence[Button]) -> dict[str, Any]:
    """Build an interactive list message with one section of 1-10 rows."""
    _check_chars(body, maximum=INTERACTIVE_BODY_MAX_CHARS, field="list body")
    _check_chars(button_label, maximum=BUTTONS_LABEL_MAX_CHARS, field="list button label")
    _check_count(len(rows), maximum=LIST_ROWS_MAX_COUNT, field="list rows")
    for row in rows:
        _check_chars(row.id, maximum=BUTTON_ID_MAX_CHARS, field="row id")
        _check_chars(row.title, maximum=LIST_ROW_TITLE_MAX_CHARS, field="row title")
    _check_unique_ids(rows, field="row")
    return {
        "messaging_product": PRODUCT,
        **_address(to),
        "type": "interactive",
        "interactive": {
            "type": "list",
            "body": {"text": body},
            "action": {
                "button": button_label,
                "sections": [{"rows": [_row(row) for row in rows]}],
            },
        },
    }


def document_payload(to: str, media_id: str, filename: str, caption: str) -> dict[str, Any]:
    """Build a document message that references an already uploaded media id (D194)."""
    _check_chars(caption, maximum=DOCUMENT_CAPTION_MAX_CHARS, field="caption")
    return {
        "messaging_product": PRODUCT,
        "recipient_type": "individual",
        **_address(to),
        "type": "document",
        "document": {"id": media_id, "filename": filename, "caption": caption},
    }


def template_payload(
    to: str, name: str, language: str, body_params: Sequence[str], *, quick_reply: str | None = None
) -> dict[str, Any]:
    """Build a template message, omitting the components key when it has none.

    ``quick_reply`` is the payload Meta sends back when the template's first button is pressed (R-Q8).
    """
    template: dict[str, Any] = {"name": name, "language": {"code": language}}
    components: list[dict[str, Any]] = []
    if body_params:
        components.append(
            {
                "type": "body",
                "parameters": [{"type": "text", "text": param} for param in body_params],
            }
        )
    if quick_reply is not None:
        components.append(
            {
                "type": "button",
                "sub_type": "quick_reply",
                "index": "0",
                "parameters": [{"type": "payload", "payload": quick_reply}],
            }
        )
    if components:
        template["components"] = components
    return {
        "messaging_product": PRODUCT,
        **_address(to),
        "type": "template",
        "template": template,
    }
