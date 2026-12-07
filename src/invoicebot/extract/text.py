"""Text helper process: read one photo or PDF from stdin and print ``{"text": ...}`` on one line (D78, D158).

Started as ``python -m invoicebot.extract.text <kind> <max_bytes> <max_px> <max_pdf_pages> <engine> <lang>
<psm> <timeout_s>``, where ``kind`` is ``photo`` or ``pdf``. A photo is read by OCR and a PDF from its text
layer. An input over a cap, or one that cannot be decoded, gives an empty text. The caller discards stderr,
which could carry the file's text (R-9.16).
"""

from __future__ import annotations

import json
import sys

import cv2
from pypdfium2 import PdfiumError

from invoicebot.config.models import Ocr
from invoicebot.extract.__main__ import PDF_INPUT_KIND, limit_resources
from invoicebot.extract.image import ImageUnreadable, load_gray
from invoicebot.extract.ocr import preprocess, read_text
from invoicebot.extract.pdf import open_pdf


def main(argv: list[str] | None = None) -> int:
    """Read the file from stdin and print its text."""
    # Single-threaded cv2, as in the extract helper (R-9.2).
    cv2.setNumThreads(0)
    limit_resources()
    kind, max_bytes, max_px, max_pages, engine, lang, psm, timeout_s = sys.argv[1:] if argv is None else argv
    data = sys.stdin.buffer.read(int(max_bytes) + 1)
    text = ""
    if len(data) <= int(max_bytes):
        try:
            if kind == PDF_INPUT_KIND:
                text = _pdf_text(data, int(max_pages))
            else:
                ocr = Ocr(engine=engine, lang=lang, psm=int(psm), timeout_s=int(timeout_s))
                text = _photo_text(data, int(max_px), ocr)
        except (ImageUnreadable, PdfiumError, ValueError, cv2.error, MemoryError):
            text = ""
    sys.stdout.write(json.dumps({"text": text}) + "\n")
    return 0


def _pdf_text(data: bytes, max_pages: int) -> str:
    document = open_pdf(data, max_pages)
    try:
        return "\n".join(page.get_textpage().get_text_range() for page in document)
    finally:
        document.close()


def _photo_text(data: bytes, max_px: int, ocr: Ocr) -> str:
    read = read_text(preprocess(load_gray(data, max_px)), ocr)
    if read is None:
        return ""
    return "\n".join(" ".join(word.text for word in line) for line in read.lines)


if __name__ == "__main__":
    sys.exit(main())
