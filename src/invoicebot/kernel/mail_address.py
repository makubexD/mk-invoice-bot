"""What counts as one mail address typed in a chat (R-A22): it later becomes a mail header."""

import re

_MAX_CHARS = 254
_ATOM = r"[A-Za-z0-9#$&'*+/^_`{|}~-]+"
_LABEL = r"[A-Za-z0-9-]+"
_ADDRESS = re.compile(rf"{_ATOM}(?:\.{_ATOM})*@(?:{_LABEL}\.)+{_LABEL}")


def is_mail_address(text: str) -> bool:
    """Whether ``text`` is one plain ASCII ``x@y.z``: nothing that separates, wraps, encodes or reroutes."""
    return len(text) <= _MAX_CHARS and _ADDRESS.fullmatch(text) is not None
