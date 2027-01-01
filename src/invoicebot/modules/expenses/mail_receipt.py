"""Choose the receipt from abroad among the files of one mail (R-G80)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final

from invoicebot.kernel.files import MediaFile
from invoicebot.modules.expenses import reading

#: What a mail's files come to: a paid receipt to register, an invoice still to pay, or nothing readable.
FOUND: Final = "found"
UNPAID: Final = "unpaid"
NONE: Final = "none"


@dataclass(frozen=True)
class Choice:
    """The outcome of :func:`choose`; ``file`` and ``found`` are set only for ``FOUND``."""

    kind: str
    file: MediaFile | None = None
    found: reading.ProofReading | None = None


def choose(read: list[tuple[MediaFile, reading.ProofReading]]) -> Choice:
    """Return the paid receipt of the files read; of several, the one named "Receipt" first.

    An invoice whose "Amount paid" is missing is never a paid receipt; with no paid one, it says ``UNPAID``.
    """
    numbered = [(file, found) for file, found in read if found.receipt_no is not None]
    paid = [(file, found) for file, found in numbered if found.paid]
    if paid:
        paid.sort(key=lambda pair: not pair[0].name.casefold().startswith("receipt"))
        return Choice(FOUND, *paid[0])
    return Choice(UNPAID if numbered else NONE)
