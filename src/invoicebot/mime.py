"""Parse a mail someone else wrote, with a cap on its MIME parts."""

from __future__ import annotations

from email import message_from_bytes
from email.message import EmailMessage, Message
from email.policy import Policy, default
from typing import Final

#: MIME parts read from one message. The parsing cost grows with them, not with the bytes.
MAX_MIME_PARTS: Final = 200


class TooManyParts(ValueError):
    """A message has more than :data:`MAX_MIME_PARTS` parts."""


def bounded_message(raw: bytes) -> Message:
    """Parse the message, giving up at the first part past :data:`MAX_MIME_PARTS`.

    Raises:
        TooManyParts: the message has more parts than that.
    """
    parts = 0

    def new_part(policy: Policy) -> EmailMessage:
        nonlocal parts
        parts += 1
        if parts > MAX_MIME_PARTS:
            raise TooManyParts("too many MIME parts")
        return EmailMessage(policy=policy)

    return message_from_bytes(raw, policy=default.clone(message_factory=new_part))
