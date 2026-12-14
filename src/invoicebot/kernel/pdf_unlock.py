"""The seam through which an ERP module opens a password-protected PDF (E-D037).

A module names ``PdfUnlocker`` and never the helper process or the secrets behind it.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Protocol


class PdfLocked(Exception):
    """None of the named passwords opens the PDF."""


class PdfUnreadable(Exception):
    """The bytes are not a readable PDF, or exceed the caps."""


@dataclass(frozen=True)
class UnlockedPdf:
    """A readable PDF: its text, its bytes and whether a password was needed.

    ``data`` is the input for a PDF that was never encrypted and a copy without security for an encrypted one,
    also one that needed no password. It stays out of ``repr`` so a log line never carries a statement.
    """

    text: str = field(repr=False)
    data: bytes = field(repr=False)
    was_locked: bool


class PdfUnlocker(Protocol):
    """Opens a PDF with the passwords of the names a caller gives.

    Implementers never put a password or the PDF's bytes in an exception message or a log line.
    """

    async def unlock(self, data: bytes, password_names: Sequence[str]) -> UnlockedPdf:
        """Return the PDF's text and a copy that opens with no password.

        ``password_names`` are secret names; only those are read.

        Raises:
            PdfLocked: no password opens it.
            PdfUnreadable: it is not a readable PDF.
        """
        ...
