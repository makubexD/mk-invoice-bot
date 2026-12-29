"""BR-D14's buttons: one per waiting receipt, and "Es otro comprobante" (D263, R-1.5)."""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Final

from invoicebot.channels.base import Attachment, Button
from invoicebot.config.checks import BUTTON_TITLE_MAX
from invoicebot.rules.messages_es import BUTTON_OTHER_RECEIPT

#: The prefix of this flow's button ids, ``w<invoice id>``; ``w0`` is "Es otro comprobante".
UPLOAD_CHOICE_PREFIX: Final = "w"
#: The button id's target for "Es otro comprobante".
OTHER_RECEIPT: Final = 0
#: Most buttons one message carries: a WhatsApp list has ten rows.
MAX_CHOICES: Final = 10
PRESS: Final = re.compile(rf"{UPLOAD_CHOICE_PREFIX}([0-9]{{1,9}})")


def invoice_label(invoice_id: int, serie: str | None, numero: str | None) -> str:
    """Return ``#{id} {serie}-{numero}``, or ``#{id}`` when either field is missing (BR-D14)."""
    if serie is None or numero is None:
        return f"#{invoice_id}"
    return f"#{invoice_id} {serie}-{numero}"


def can_start_receipt(attachments: Sequence[Attachment]) -> bool:
    """Return whether a message's files can start a receipt: a PDF with no XML (R-1.5)."""
    kinds = {attachment.kind for attachment in attachments}
    return "pdf" in kinds and "xml" not in kinds


def upload_choice_button_id(target: int) -> str:
    """Return the id of a BR-D14 button: ``w<invoice id>``, or ``w0`` for another receipt."""
    return f"{UPLOAD_CHOICE_PREFIX}{target}"


def is_upload_choice_button(button_id: str) -> bool:
    """Return whether ``button_id`` is a BR-D14 button."""
    return PRESS.fullmatch(button_id) is not None


def upload_choice_buttons(
    open_invoices: Sequence[tuple[int, str | None, str | None]], *, can_start_new: bool
) -> list[Button]:
    """Return one button per waiting receipt, newest first, then "Es otro comprobante" when allowed.

    ``can_start_new`` is true for a PDF: an XML cannot start a receipt (R-1.5).
    """
    room = MAX_CHOICES - 1 if can_start_new else MAX_CHOICES
    newest_first = sorted(open_invoices, key=lambda invoice: invoice[0], reverse=True)[:room]
    buttons = [
        Button(id=upload_choice_button_id(invoice[0]), title=invoice_label(*invoice)[:BUTTON_TITLE_MAX])
        for invoice in newest_first
    ]
    if can_start_new:
        buttons.append(Button(id=upload_choice_button_id(OTHER_RECEIPT), title=BUTTON_OTHER_RECEIPT))
    return buttons
