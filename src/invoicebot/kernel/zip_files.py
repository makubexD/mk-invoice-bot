"""Open a statement zip in memory: its PDFs within the media caps (R-G55).

Nothing from the archive reaches the disk. A member that is not a PDF, or a PDF over its cap, keeps its
cleaned name and no bytes; a PDF over its cap is marked ``too_big``.
"""

from __future__ import annotations

import io
import zipfile
from dataclasses import dataclass
from enum import StrEnum

from invoicebot.channels.base import clean_file_name
from invoicebot.channels.media_limits import ZIP_READ_ERRORS, MediaRejected, check_zip
from invoicebot.config.models import MediaLimits

_PDF_SUFFIX = ".pdf"
_ENCRYPTED_FLAG = 0x1
_MACOSX = "__MACOSX"
_TOO_BIG_REASONS = frozenset({"zip_entries", "zip_ratio"})
_BUDGET_FACTOR = 2  # all PDFs of one zip together may hold this many PDF caps


class Unopened(StrEnum):
    """Why the whole statement zip could not be opened (R-G55)."""

    BROKEN = "broken"
    TOO_BIG = "too_big"


@dataclass(frozen=True)
class Entry:
    """One file of a statement zip: its cleaned name, bytes and whether it is a PDF over the cap."""

    name: str
    data: bytes | None
    too_big: bool = False


def unpack(data: bytes, limits: MediaLimits) -> list[Entry] | Unopened:
    """Return the files of a statement zip in archive order, or why it could not be opened.

    A broken or encrypted zip is ``Unopened.BROKEN``; one over the entry count or compression ratio is
    ``Unopened.TOO_BIG``.
    """
    try:
        check_zip(io.BytesIO(data), limits.zip_max_entries, limits.zip_max_ratio)
        return _entries(data, limits.max_bytes.pdf)
    except MediaRejected as exc:
        return Unopened.TOO_BIG if exc.reason in _TOO_BIG_REASONS else Unopened.BROKEN
    except ZIP_READ_ERRORS:
        return Unopened.BROKEN


def _entries(data: bytes, pdf_cap: int) -> list[Entry]:
    """Read every kept member of the zip, with the PDF bytes of those under ``pdf_cap``.

    The PDF bytes held together stay within two caps, so a zip of many large PDFs cannot fill memory.
    """
    found: list[Entry] = []
    budget = pdf_cap * _BUDGET_FACTOR
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        for info in archive.infolist():
            if info.flag_bits & _ENCRYPTED_FLAG:
                raise zipfile.BadZipFile("encrypted member")
            if info.is_dir() or _is_skipped(info.filename):
                continue
            name = clean_file_name(info.filename)
            if name is not None:
                content, too_big = _pdf_bytes(archive, info, pdf_cap)
                budget -= len(content or b"")
                if budget < 0:
                    raise MediaRejected("zip_ratio")
                found.append(Entry(name, content, too_big))
    return found


def _is_skipped(filename: str) -> bool:
    """Return whether a member is a dotfile or lives under ``__MACOSX/``."""
    parts = filename.replace("\\", "/").split("/")
    return parts[-1].startswith(".") or _MACOSX in parts[:-1]


def _pdf_bytes(archive: zipfile.ZipFile, info: zipfile.ZipInfo, cap: int) -> tuple[bytes | None, bool]:
    """Return the member's bytes if it is a PDF within ``cap``, and whether it is a PDF over ``cap``."""
    if not info.filename.lower().endswith(_PDF_SUFFIX):
        return None, False
    if info.file_size > cap:
        return None, True
    with archive.open(info) as member:
        content = member.read(cap + 1)
    if len(content) > cap:
        return None, True
    return content, False
