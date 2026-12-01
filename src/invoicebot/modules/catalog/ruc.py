"""RUC checks for the catalog (R-C5).

The check digit repeats ``invoicebot.extract.validate.is_valid_ruc`` because a catalog module
may not import ``extract`` (R-C2); a unit test keeps the two in agreement.
"""

from __future__ import annotations

import re
from typing import Final

RUC_LENGTH: Final = 11
_WEIGHTS: Final = (5, 4, 3, 2, 7, 6, 5, 4, 3, 2)
_STANDALONE_RUN: Final = re.compile(rf"(?<![0-9])[0-9]{{{RUC_LENGTH}}}(?![0-9])")
_SEPARATORS: Final = str.maketrans("", "", " -")

#: The reasons below fill CA-003's ``{reason}``.
_NOT_DIGITS: Final = "solo debe tener números"
_BAD_CHECK_DIGIT: Final = "el dígito verificador no cuadra"


def is_valid_ruc(ruc: str) -> bool:
    """Return whether ``ruc`` is 11 ASCII digits with a valid SUNAT check digit."""
    if len(ruc) != RUC_LENGTH or not ruc.isascii() or not ruc.isdigit():
        return False
    total = sum(int(digit) * weight for digit, weight in zip(ruc[:-1], _WEIGHTS, strict=True))
    # The final modulo maps a result of 10 to 0 and of 11 to 1.
    return (11 - total % 11) % 10 == int(ruc[-1])


def ruc_problem(text: str) -> str | None:
    """Return why ``text`` is not a RUC, ignoring spaces and dashes, or ``None`` if it is one."""
    ruc = text.translate(_SEPARATORS)
    if not (ruc.isascii() and ruc.isdigit()):
        return _NOT_DIGITS
    if len(ruc) != RUC_LENGTH:
        return f"tiene {len(ruc)} dígitos; debe tener {RUC_LENGTH}"
    if not is_valid_ruc(ruc):
        return _BAD_CHECK_DIGIT
    return None


def rucs_in_text(text: str, *, exclude: str) -> list[str]:
    """Return the valid standalone RUCs in ``text``, in order of first appearance.

    Repeats are dropped, and so is ``exclude``: the company's own RUC, which a supplier's
    email carries as the buyer.
    """
    runs = dict.fromkeys(_STANDALONE_RUN.findall(text))
    return [run for run in runs if run != exclude and is_valid_ruc(run)]
