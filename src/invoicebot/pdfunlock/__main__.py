"""Unlock helper process: open one statement PDF with pdfium and print one JSON line (E-D037, R-G33).

The bank module starts this module as ``python -m invoicebot.pdfunlock <max_bytes> <max_pages>``. One JSON
object arrives on stdin, ``{"pdf": <base64>, "passwords": [<str>, ...]}``: a password is never an argument
and the helper never opens a path. The PDF is opened with no password, then with each password in order, and
exactly one JSON line is printed:

* ``{"state": "plain", "text": ...}``: it opened with no password. For a PDF that was never encrypted no bytes
  come back and the caller keeps the original; for one that is encrypted all the same (an empty user password)
  ``pdf`` is a copy saved without security, so an encrypted file is never kept as it came (R-G33).
* ``{"state": "unlocked", "text": ..., "pdf": <base64>}``: a password opened it; ``pdf`` is a copy saved with
  ``FPDF_REMOVE_SECURITY``, which opens with no password.
* ``{"state": "locked"}``: no password opened it.
* ``{"state": "unreadable"}``: not a PDF, no pages, more than ``max_pages`` pages, too much text, or input
  or the copy without security above ``max_bytes``.

``text`` is every page's text joined by newlines. Nothing else is printed: no password, no sign of which one
worked, no input. The process caps its address space, CPU time, file writes and core dumps before it decodes
anything (R-9.1, R-9.2).
"""

from __future__ import annotations

import base64
import binascii
import ctypes
import io
import json
import resource
import sys
from typing import Any

import pypdfium2.raw as pdfium_raw
from pypdfium2 import PdfDocument, PdfiumError, PdfPage, PdfTextPage

from invoicebot.pdfunlock import MAX_TEXT_CHARS

#: Exit code for a bad invocation.
EXIT_FAILURE = 1
ARGUMENT_COUNT = 2
#: Address space one run may use (R-9.1).
MAX_ADDRESS_SPACE_BYTES = 512 * 1024 * 1024
#: CPU seconds the helper may burn before the kernel ends it (R-9.2).
MAX_CPU_SECONDS = 10
#: The helper writes to stdout only; a file write means something is wrong (R-9.2).
MAX_FILE_BYTES = 0
#: A core dump would put the passwords on disk (R-9.2).
MAX_CORE_BYTES = 0
#: ``prctl`` option; a core limit of 0 does not stop a piped handler such as apport, this does (R-9.2).
PR_SET_DUMPABLE = 4
#: Room on stdin for the JSON around the base64 PDF: the passwords and the keys.
JSON_ALLOWANCE_BYTES = 64 * 1024
#: Base64 turns every 3 bytes into 4 characters.
BASE64_RATIO = (4, 3)
#: What ``FPDF_GetSecurityHandlerRevision`` returns for a PDF that is not encrypted.
NO_SECURITY_HANDLER = -1

PLAIN = "plain"
UNLOCKED = "unlocked"
LOCKED = "locked"
UNREADABLE = "unreadable"


def _limit_resources() -> None:
    """Cap address space, CPU time, file writes and core dumps before any byte is decoded (R-9.1, R-9.2)."""
    resource.setrlimit(resource.RLIMIT_AS, (MAX_ADDRESS_SPACE_BYTES, MAX_ADDRESS_SPACE_BYTES))
    resource.setrlimit(resource.RLIMIT_CPU, (MAX_CPU_SECONDS, MAX_CPU_SECONDS))
    resource.setrlimit(resource.RLIMIT_FSIZE, (MAX_FILE_BYTES, MAX_FILE_BYTES))
    resource.setrlimit(resource.RLIMIT_CORE, (MAX_CORE_BYTES, MAX_CORE_BYTES))
    if ctypes.CDLL(None, use_errno=True).prctl(PR_SET_DUMPABLE, 0, 0, 0, 0) != 0:
        raise OSError(ctypes.get_errno(), "cannot mark the helper as not dumpable")


def _parse_input(raw: bytes, max_bytes: int) -> tuple[bytes, list[str]] | None:
    """The PDF bytes and the passwords, or ``None`` when the input is malformed or above the cap."""
    try:
        document: Any = json.loads(raw)
        pdf = base64.b64decode(document["pdf"], validate=True)
        passwords = document["passwords"]
    except (ValueError, KeyError, TypeError, binascii.Error):
        return None
    if len(pdf) > max_bytes or not isinstance(passwords, list):
        return None
    if not all(isinstance(password, str) for password in passwords):
        return None
    return pdf, passwords


def _is_password_error(err: PdfiumError) -> bool:
    return bool(err.err_code == pdfium_raw.FPDF_ERR_PASSWORD)


def _open(pdf: bytes, passwords: list[str]) -> tuple[PdfDocument, bool] | str:
    """The open document and whether a password was needed, or ``LOCKED`` / ``UNREADABLE``."""
    locked = False
    for password in (None, *passwords):
        try:
            return PdfDocument(pdf, password=password), password is not None
        except PdfiumError as err:
            if not _is_password_error(err):
                return UNREADABLE
            locked = True
    return LOCKED if locked else UNREADABLE


#: One line in reading order: its text, left edge, vertical centre and height.
_Line = tuple[str, float, float, float]


def _line_boxes(textpage: PdfTextPage, text: str) -> list[_Line]:
    """The non-blank lines of ``text`` with the box of their first visible character."""
    lines: list[_Line] = []
    offset = 0
    for raw in text.splitlines(keepends=True):
        start = offset
        offset += len(raw)
        content = raw.rstrip("\r\n")
        visible = next((i for i, char in enumerate(content) if not char.isspace()), None)
        if visible is None:
            continue
        left, bottom, _right, top = textpage.get_charbox(start + visible, loose=True)
        lines.append((content, left, (bottom + top) / 2, top - bottom))
    return lines


def _rows(lines: list[_Line]) -> list[list[_Line]]:
    """Lines from top to bottom, grouped into rows by vertical centre."""
    rows: list[list[_Line]] = []
    for line in sorted(lines, key=lambda placed: placed[2], reverse=True):
        first = rows[-1][0] if rows else None
        if first is not None and first[2] - line[2] < first[3] / 2:
            rows[-1].append(line)
        else:
            rows.append([line])
    return rows


def _page_text(page: PdfPage, max_chars: int) -> str | None:
    """The page's lines in reading order: top to bottom, left to right within a row.

    ``None`` when the raw page text is longer than ``max_chars``. A rotated page, or text whose offsets
    do not match its characters, keeps the drawing order.
    """
    textpage = page.get_textpage()
    text: str = textpage.get_text_range()
    if len(text) > max_chars:
        return None
    # Character boxes ignore /Rotate, so their top and left are not the reader's.
    # shortcut: only /Rotate is detected; text rotated by its own matrix is still sorted by page position.
    if page.get_rotation() or len(text) != textpage.count_chars():
        return text
    rows = _rows(_line_boxes(textpage, text))
    return "\r\n".join(
        " ".join(line[0] for line in sorted(row, key=lambda placed: placed[1])) for row in rows
    )


def _text_of(document: PdfDocument, max_pages: int) -> str | None:
    """Every page's text joined by newlines; ``None`` for no pages, too many, or too much text."""
    try:
        if not 0 < len(document) <= max_pages:
            return None
        pages: list[str] = []
        size = 0
        for page in document:
            page_text = _page_text(page, MAX_TEXT_CHARS - size)
            if page_text is None:
                return None
            pages.append(page_text)
            size += len(page_text)
            if size > MAX_TEXT_CHARS:
                return None
        return "\n".join(pages)
    except PdfiumError:
        return None


def _saved_without_security(document: PdfDocument) -> bytes:
    buffer = io.BytesIO()
    document.save(buffer, flags=pdfium_raw.FPDF_REMOVE_SECURITY)
    return buffer.getvalue()


def _unlock(pdf: bytes, passwords: list[str], max_pages: int, max_bytes: int) -> dict[str, str]:
    opened = _open(pdf, passwords)
    if isinstance(opened, str):
        return {"state": opened}
    document, needed_password = opened
    try:
        text = _text_of(document, max_pages)
        if text is None:
            return {"state": UNREADABLE}
        answer = {"state": UNLOCKED if needed_password else PLAIN, "text": text}
        if pdfium_raw.FPDF_GetSecurityHandlerRevision(document.raw) != NO_SECURITY_HANDLER:
            copy = _saved_without_security(document)
            if len(copy) > max_bytes:
                return {"state": UNREADABLE}
            answer["pdf"] = base64.b64encode(copy).decode("ascii")
        return answer
    except PdfiumError:
        return {"state": UNREADABLE}
    finally:
        document.close()


def _emit(result: dict[str, str]) -> None:
    sys.stdout.write(json.dumps(result) + "\n")
    sys.stdout.flush()


def main(argv: list[str] | None = None) -> int:
    """Read one request from stdin and print the result line (E-D037)."""
    _limit_resources()
    args = sys.argv[1:] if argv is None else argv
    try:
        if len(args) != ARGUMENT_COUNT:
            raise ValueError("expected <max_bytes> <max_pages>")
        max_bytes, max_pages = int(args[0]), int(args[1])
    except ValueError:
        return EXIT_FAILURE
    numerator, denominator = BASE64_RATIO
    read_limit = max_bytes * numerator // denominator + numerator + JSON_ALLOWANCE_BYTES
    raw = sys.stdin.buffer.read(read_limit + 1)
    request = None if len(raw) > read_limit else _parse_input(raw, max_bytes)
    if request is None:
        _emit({"state": UNREADABLE})
        return 0
    _emit(_unlock(request[0], request[1], max_pages, max_bytes))
    return 0


if __name__ == "__main__":
    sys.exit(main())
