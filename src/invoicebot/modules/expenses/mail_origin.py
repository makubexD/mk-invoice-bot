"""What GA-020 shows of the mail behind a candidate, so a stranger's mail is seen before the pick (E-D191).

The sender and the subject are the sender's own words: they are cut, kept on one line and stripped of what a
chat would render. The address is not proof of who sent it.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence

from invoicebot.kernel import shown
from invoicebot.modules.expenses.candidates import Candidate
from invoicebot.modules.expenses.texts_es import PIECES

#: With these, the lines of one page and the longest GA-020 an admin may write fit WhatsApp's 1024.
_ADDRESS_MAX = 40
_ADDRESS_HEAD = 12
_SUBJECT_MAX = 28
#: A longer From header is not read.
_HEADER_MAX = 512
#: ``name@domain`` in plain ASCII: no quoted part and no letter that only looks like another.
_PLAIN_ADDRESS = re.compile(r"[A-Za-z0-9._%+=-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+")
_QUOTED = re.compile(r'"(?:\\.|[^"\\])*"')
_ANGLE = re.compile(r"<([^<>]*)>\s*$")
#: Out of a subject: formatting, the quotes that close it, and what makes a link, a mention or a command.
#: The dot becomes one that looks the same and links nothing.
_SUBJECT_CHARS = str.maketrans({**dict.fromkeys("*~`_«»:/@+", " "), ".": "․"})


def block(page: Sequence[Candidate], texts: Mapping[str, str]) -> str:
    """Return GA-020's ``{mail}``: one line per mailed candidate of ``page``, or nothing."""
    lines = [
        texts[PIECES["mail_line"]].format(
            doc=c.doc,
            sender=_address(c.sender) or texts[PIECES["unknown_sender"]],
            subject=_subject(c.subject) or texts[PIECES["no_subject"]],
        )
        for c in page
        if c.mailed
    ]
    return "".join(f"\n{line}" for line in (["", texts[PIECES["mail_heading"]], *lines] if lines else []))


def _address(header: str) -> str:
    """Return the one plain address of a From header, never the display name, or nothing.

    A long address keeps its end, where the domain is. The header is read with no recursive parser: a
    stranger writes it.
    """
    unquoted = _QUOTED.sub("", header[:_HEADER_MAX])
    angle = _ANGLE.search(unquoted)
    address = (angle[1] if angle else header).strip()
    if len(header) > _HEADER_MAX or unquoted.count("<") > 1 or not _PLAIN_ADDRESS.fullmatch(address):
        return ""
    if len(address) > _ADDRESS_MAX:
        address = f"{address[:_ADDRESS_HEAD]}…{address[_ADDRESS_HEAD + 1 - _ADDRESS_MAX :]}"
    # The dots become look-alikes so a chat links nothing of a stranger's domain.
    return shown.address(address)


def _subject(text: str) -> str:
    # Line breaks, controls and direction overrides are not printable; an emoji may count double.
    printable = "".join(char if char.isprintable() and char <= "\uffff" else " " for char in text)
    shown = " ".join(printable.translate(_SUBJECT_CHARS).split())
    return shown if len(shown) <= _SUBJECT_MAX else f"{shown[: _SUBJECT_MAX - 1].rstrip()}…"
