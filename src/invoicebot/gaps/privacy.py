"""What hides a natural person's RUC from anything sent to GitHub (R-11.12, D235)."""

import re

#: Stands for a person wherever a gap issue would name one (D233, D235).
PERSON_MARKER = "persona"

#: A natural person's RUC: ``10``, the DNI and a check digit, with no digit before it (D235).
# shortcut: a RUC split by separators or preceded by digits is not matched, though a taught URL could
# carry one; matching those would also hide parts of company RUCs and other numbers.
_PERSON_RUC = re.compile(r"(?<![0-9])10[0-9]{9}")


def hide_person_rucs(text: str) -> str:
    """Return ``text`` with every natural person's RUC replaced by :data:`PERSON_MARKER` (D235)."""
    return _PERSON_RUC.sub(PERSON_MARKER, text)


def has_person_ruc(text: str) -> bool:
    """Return whether ``text`` holds a natural person's RUC (D235)."""
    return _PERSON_RUC.search(text) is not None
