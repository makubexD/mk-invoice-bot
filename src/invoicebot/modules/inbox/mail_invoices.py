"""Choose which of a mail's files the scan reads (R-I15). Nothing here opens a file's content."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from invoicebot.kernel.files import MediaFile

PDF_MIME = "application/pdf"
_PDF_MAGIC = b"%PDF-"


@dataclass(frozen=True)
class Candidate:
    """A PDF to read; ``position`` is its place among the mail's files, stable for the ledger."""

    position: int
    file: MediaFile


@dataclass(frozen=True)
class Picked:
    """The scan's pick: the PDFs to read, in order, and the positions of PDFs left out for their size."""

    to_read: tuple[Candidate, ...]
    too_big: tuple[int, ...]


def _named_or_typed_pdf(file: MediaFile) -> bool:
    return file.name.lower().endswith(".pdf") or file.mime.lower() == PDF_MIME


def pick_pdfs(files: Sequence[MediaFile], *, max_pdfs: int, max_bytes: int) -> Picked:
    """Keep at most ``max_pdfs`` files that are PDFs by name or type and start with the PDF header.

    A file over ``max_bytes`` is never read: its position is reported as too big. Its content is only
    compared with the header, never parsed. The MIME is forced to PDF, whatever the sender wrote.
    """
    chosen: list[Candidate] = []
    too_big: list[int] = []
    for position, file in enumerate(files):
        if not _named_or_typed_pdf(file) or not file.data.startswith(_PDF_MAGIC):
            continue
        if len(file.data) > max_bytes:
            too_big.append(position)
        elif len(chosen) < max_pdfs:
            chosen.append(Candidate(position, MediaFile(file.data, PDF_MIME, file.name)))
    return Picked(tuple(chosen), tuple(too_big))
