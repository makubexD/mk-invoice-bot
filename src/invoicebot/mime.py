"""Parse a mail someone else wrote, with a cap on its MIME parts."""

from __future__ import annotations

from email.message import EmailMessage, Message
from email.parser import BytesParser
from email.policy import EmailPolicy, Policy
from typing import Final

#: MIME parts read from one message. The parsing cost grows with them, not with the bytes.
MAX_MIME_PARTS: Final = 200
#: The bytes of one header the parser reads as structured text. Its cost grows with the square of that.
MAX_ONE_HEADER_BYTES: Final = 8 * 1024
#: The bytes of those headers over a whole message, so many parts cannot add up to minutes.
MAX_READ_HEADER_BYTES: Final = 32 * 1024
#: The headers the code reads as structured text (the rest is only read raw, so any length is fine).
_READ_HEADERS: Final = ("content-", "subject", "in-reply-to", "message-id")


class TooManyParts(ValueError):
    """A message has more than :data:`MAX_MIME_PARTS` parts, or headers too long to parse in a fair time."""


def bounded_message(raw: bytes, *, headers_only: bool = False) -> Message:
    """Parse the message, giving up at the first part past :data:`MAX_MIME_PARTS` or a header past the cap.

    ``headers_only`` leaves the body unparsed (the top-level headers are all that is read).

    Raises:
        TooManyParts: the message has more parts than that, or its Content-* headers are too long.
    """
    parts = 0
    spent = 0

    class BoundedPolicy(EmailPolicy):
        """The default policy, refusing headers too long to parse in a fair time."""

        def header_source_parse(self, sourcelines: list[str]) -> tuple[str, str]:
            nonlocal spent
            if sourcelines[0].lower().startswith(_READ_HEADERS):
                size = sum(map(len, sourcelines))
                spent += size
                if size > MAX_ONE_HEADER_BYTES or spent > MAX_READ_HEADER_BYTES:
                    raise TooManyParts("MIME headers are too long")
            return super().header_source_parse(sourcelines)

        def header_fetch_parse(self, name: str, value: str) -> str:
            """Refuse a header too long to parse when the code reads it with ``.get()``, whatever its name."""
            if len(value) > MAX_ONE_HEADER_BYTES:
                raise TooManyParts("MIME headers are too long")
            parsed: str = super().header_fetch_parse(name, value)
            return parsed

    def new_part(policy: Policy) -> EmailMessage:
        nonlocal parts
        parts += 1
        if parts > MAX_MIME_PARTS:
            raise TooManyParts("too many MIME parts")
        return EmailMessage(policy=policy)

    parser = BytesParser(policy=BoundedPolicy().clone(message_factory=new_part))
    return parser.parsebytes(raw, headersonly=headers_only)
