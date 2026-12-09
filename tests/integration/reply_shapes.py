"""The shape limits of a reply, checked as the WhatsApp transport builds it (R-G3)."""

from typing import Any

from invoicebot.channels.base import OutboundMessage
from invoicebot.channels.whatsapp.transport import _free_form_payload


def refusal(to: str, payload: dict[str, Any]) -> str | None:
    """Why WhatsApp would refuse the queued ``payload``, naming its text id and module; None when it fits.

    The transport's own builder holds the limits: 3 buttons, or a list of at most 10 rows when there are
    more or one has a description; button titles within ``BUTTONS_LABEL_MAX_CHARS``, row titles within
    ``LIST_ROW_TITLE_MAX_CHARS``; unique ids.
    """
    if not payload.get("buttons"):
        return None
    message = OutboundMessage.model_validate(payload)
    try:
        _free_form_payload(to, message)
    except ValueError as err:
        text_id = message.rule_id or "no text id"
        return f"{text_id} (module {text_id.split('-')[0]}): {err}"
    return None
