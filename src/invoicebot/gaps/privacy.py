"""What hides a natural person's RUC from anything sent to GitHub (R-11.12, D235, D236)."""

import re

from invoicebot.extract.validate import is_valid_ruc

#: Stands for a person wherever a gap issue would name one (D233, D235).
PERSON_MARKER = "persona"

#: A natural person's RUC: ``10``, the DNI and a check digit, with no digit before it (D235).
_PERSON_RUC = re.compile(r"(?<![0-9])10[0-9]{9}")
#: The same split around the DNI, or ending a longer run of digits. Hidden only when its check digit is
#: right, so that ordinary numbers stay readable (D236).
# shortcut: a RUC split elsewhere, or with more digits before and after, is not matched; matching those
# would hide ordinary numbers.
_LOOSE_PERSON_RUC = re.compile(r"10[-._ ]?[0-9]{8}[-._ ]?[0-9](?![0-9])")


def hide_person_rucs(text: str) -> str:
    """Return ``text`` with every natural person's RUC replaced by :data:`PERSON_MARKER` (D235)."""
    return _LOOSE_PERSON_RUC.sub(_hide_if_valid, _PERSON_RUC.sub(PERSON_MARKER, text))


def has_person_ruc(text: str) -> bool:
    """Return whether ``text`` holds a natural person's RUC (D235)."""
    return hide_person_rucs(text) != text


def _hide_if_valid(found: re.Match[str]) -> str:
    digits = re.sub(r"[^0-9]", "", found[0])
    return PERSON_MARKER if is_valid_ruc(digits) else found[0]
