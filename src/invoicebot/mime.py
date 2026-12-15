"""Parse a mail someone else wrote, with a cap on its MIME parts."""

from __future__ import annotations

from email import message_from_bytes
from email.message import EmailMessage, Message
from email.policy import EmailPolicy, Policy
from typing import Final

#: MIME parts read from one message. The parsing cost grows with them, not with the bytes.
MAX_MIME_PARTS: Final = 200


#: The bytes of one header. Parsing a header of encoded words costs time that grows with its square.
MAX_HEADER_BYTES: Final = 16 * 1024


class TooManyParts(ValueError):
    """A message has more than :data:`MAX_MIME_PARTS` parts, or a header over :data:`MAX_HEADER_BYTES`."""


class _BoundedPolicy(EmailPolicy):
    """The default policy, refusing a header too long to parse in a fair time."""

    def header_source_parse(self, sourcelines: list[str]) -> tuple[str, str]:
        if sum(map(len, sourcelines)) > MAX_HEADER_BYTES:
            raise TooManyParts("a MIME header is too long")
        return super().header_source_parse(sourcelines)


_POLICY: Final = _BoundedPolicy()


def bounded_message(raw: bytes) -> Message:
    """Parse the message, giving up at the first part past :data:`MAX_MIME_PARTS` or a header past the cap.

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

    return message_from_bytes(raw, policy=_POLICY.clone(message_factory=new_part))
