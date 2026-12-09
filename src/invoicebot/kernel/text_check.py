"""Check a text the admin typed against the default it replaces (admin spec R-A5, R-A6)."""

import re
from collections import Counter
from collections.abc import Collection
from dataclasses import dataclass
from enum import StrEnum

from invoicebot.channels.base import BUTTON_DESCRIPTION_MAX, BUTTONS_LABEL_MAX_CHARS

#: The only way a text may use braces: ``{name}``.
_PLACEHOLDER = re.compile(r"\{([A-Za-z_]\w*)\}")


@dataclass(frozen=True, slots=True, eq=False)
class TextKind:
    """The limits of one kind of text."""

    max_chars: int
    one_line: bool


# One object per kind, equal only to itself: two kinds may share their limits.
MESSAGE = TextKind(600, False)
LABEL = TextKind(BUTTONS_LABEL_MAX_CHARS, True)
LIST_TITLE = TextKind(BUTTONS_LABEL_MAX_CHARS, True)
ROW_DESCRIPTION = TextKind(BUTTON_DESCRIPTION_MAX, True)
MENU_DESCRIPTION = TextKind(BUTTON_DESCRIPTION_MAX, True)
VALUE_WORD = TextKind(40, True)
SUMMARY_LINE = TextKind(200, True)
EMAIL_SUBJECT = TextKind(120, True)
EMAIL_BODY = TextKind(2000, False)
#: A role's how-to card (R-K41): several short paragraphs.
GUIDE = TextKind(1500, False)
SIGNATURE = TextKind(300, False)
SHEET_ROW = TextKind(120, True)


class ProblemKind(StrEnum):
    """Why an edited text is refused."""

    EMPTY = "empty"
    BRACES = "braces"
    UNKNOWN = "unknown"
    MISSING = "missing"
    REPEAT = "repeat"
    LENGTH = "length"
    LINES = "lines"
    TAKEN = "taken"


@dataclass(frozen=True, slots=True)
class Problem:
    """One refusal; ``names`` are the placeholders at fault, ``limit`` and ``length`` are for ``LENGTH``."""

    kind: ProblemKind
    names: tuple[str, ...] = ()
    limit: int = 0
    length: int = 0


def fields(text: str) -> frozenset[str]:
    """Return the placeholder names ``text`` uses."""
    return frozenset(_PLACEHOLDER.findall(text))


def _placeholder_problem(default: str, new: str) -> Problem | None:
    if set("{}") & set(_PLACEHOLDER.sub("", new)):
        return Problem(ProblemKind.BRACES)
    wanted = Counter(_PLACEHOLDER.findall(default))
    used = Counter(_PLACEHOLDER.findall(new))
    for kind, names in (
        (ProblemKind.UNKNOWN, used.keys() - wanted.keys()),
        (ProblemKind.MISSING, wanted.keys() - used.keys()),
        (ProblemKind.REPEAT, {name for name in used if used[name] > wanted[name]}),
    ):
        if names:
            return Problem(kind, tuple(sorted(names)))
    return None


def check_edit(default: str, new: str, kind: TextKind, taken: Collection[str] = ()) -> Problem | None:
    """Return why ``new``, already trimmed, cannot replace ``default``, or None when it can.

    ``taken`` holds the other labels of the catalog: WhatsApp refuses two equal buttons.
    """
    if not new:
        return Problem(ProblemKind.EMPTY)
    problem = _placeholder_problem(default, new)
    if problem is not None:
        return problem
    if len(new) > kind.max_chars:
        return Problem(ProblemKind.LENGTH, limit=kind.max_chars, length=len(new))
    if kind.one_line and len(new.splitlines()) > 1:
        return Problem(ProblemKind.LINES)
    if new.casefold() in {label.casefold() for label in taken}:
        return Problem(ProblemKind.TAKEN)
    return None
