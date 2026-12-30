"""Tests for reading an invoice PDF's text layer, render and page cap (R-2.15, D122, BR-E07)."""

from __future__ import annotations

import ctypes
import io
import json
import math
import sys
from pathlib import Path
from types import SimpleNamespace

import cv2
import numpy as np
import pypdfium2 as pdfium
import pypdfium2.raw as raw
import pytest

from invoicebot.extract import __main__ as helper
from invoicebot.extract.fields import FULL_CONFIDENCE
from invoicebot.extract.ocr import OcrWord
from invoicebot.extract.pdf import (
    DEFAULT_RENDER_DPI,
    MAX_TEXT_LAYER_CHARS,
    PDF_POINTS_PER_INCH,
    TooManyPages,
    document_pages,
    open_pdf,
    render_gray,
    text_to_ocr,
)

# Synthetic RUC from tests/synthetic_rucs.txt. No real RUC may appear here.
SYNTHETIC_RUC = "20000000001"
TEXT_LAYER_LINES = (
    f"RUC: {SYNTHETIC_RUC}",
    "FACTURA ELECTRONICA F001-15160",
    "IMPORTE TOTAL S/ 49.90",
)
TEXT_LEFT = 40
FIRST_LINE_TOP = 700
LINE_HEIGHT = 50
FONT_SIZE = 14
TEXT_PAGE = (600, 800)
IMAGE_CANVAS = (400, 1200)  # height, width
IMAGE_PAGE = (600, 200)
DRAW_FONT = cv2.FONT_HERSHEY_SIMPLEX
DRAW_SCALE = 2.0
DRAW_THICKNESS = 3
BLACK = 0
WHITE = 255
MAX_PDF_PAGES = 5
PDF_MIN_TEXT_CHARS = 40
MAX_PX = 2000
#: A long-side cap above any normal page at 200 dpi, so the default dpi applies.
ROOMY_MAX_PX = 10_000
#: The largest page side pdfium accepts, in PDF points.
HUGE_PAGE_POINTS = 14400
MAX_BYTES = 10_000_000
RULES_PATH = "config/parsing_rules.yaml"
HELPER_TIMEOUT_S = 30
HELPER_PSM = 4


def _add_text(page: pdfium.PdfPage, document: pdfium.PdfDocument, text: str, top: int) -> None:
    """Draw ``text`` on ``page`` as real PDF text, so it lands in the page's text layer."""
    font = raw.FPDFText_LoadStandardFont(document.raw, b"Helvetica")
    text_object = raw.FPDFPageObj_CreateTextObj(document.raw, font, FONT_SIZE)
    encoded = (text + "\x00").encode("utf-16-le")
    raw.FPDFText_SetText(text_object, ctypes.cast(encoded, raw.FPDF_WIDESTRING))
    raw.FPDFPageObj_Transform(text_object, 1, 0, 0, 1, TEXT_LEFT, top)
    raw.FPDFPage_InsertObject(page.raw, text_object)


def _write_text_pdf(path: Path, lines: tuple[str, ...] = TEXT_LAYER_LINES) -> None:
    """Write a one-page PDF whose ``lines`` are drawn with pdfium's text API."""
    document = pdfium.PdfDocument.new()
    page = document.new_page(width=TEXT_PAGE[0], height=TEXT_PAGE[1])
    for index, line in enumerate(lines):
        _add_text(page, document, line, FIRST_LINE_TOP - index * LINE_HEIGHT)
    page.gen_content()
    document.save(str(path))
    document.close()


def _invoice_image() -> np.ndarray:
    """Draw a clean grayscale invoice canvas with a readable RUC and total."""
    canvas = np.full(IMAGE_CANVAS, WHITE, dtype=np.uint8)
    lines = ((f"RUC {SYNTHETIC_RUC}", 140), ("TOTAL S/ 12.50", 300))
    for line, top in lines:
        cv2.putText(canvas, line, (60, top), DRAW_FONT, DRAW_SCALE, BLACK, DRAW_THICKNESS)
    return canvas


def _write_image_pdf(path: Path) -> None:
    """Write a one-page PDF that is one JPEG image and has no text layer."""
    encoded, buffer = cv2.imencode(".jpg", _invoice_image())
    assert encoded
    document = pdfium.PdfDocument.new()
    page = document.new_page(width=IMAGE_PAGE[0], height=IMAGE_PAGE[1])
    image = pdfium.PdfImage.new(document)
    image.load_jpeg(io.BytesIO(buffer.tobytes()), inline=True)
    image.set_matrix(pdfium.PdfMatrix(IMAGE_PAGE[0], 0, 0, IMAGE_PAGE[1], 0, 0))
    page.insert_obj(image)
    page.gen_content()
    document.save(str(path))
    document.close()


def _write_blank_pdf(path: Path, pages: int) -> None:
    """Write a PDF with ``pages`` blank pages."""
    document = pdfium.PdfDocument.new()
    for _ in range(pages):
        document.new_page(width=200, height=200)
    document.save(str(path))
    document.close()


def _write_huge_page_pdf(path: Path) -> None:
    """Write a one-page PDF whose page is the largest pdfium accepts."""
    document = pdfium.PdfDocument.new()
    document.new_page(width=HUGE_PAGE_POINTS, height=HUGE_PAGE_POINTS)
    document.save(str(path))
    document.close()


def _argv(kind: str) -> list[str]:
    """Build the helper argv a phone or PDF input comes in as (D122, D158)."""
    return [
        str(MAX_PX),
        str(MAX_BYTES),
        "tesseract",
        "spa",
        str(HELPER_PSM),
        str(HELPER_TIMEOUT_S),
        RULES_PATH,
        "0.5",
        "0.18",
        kind,
        str(MAX_PDF_PAGES),
        str(PDF_MIN_TEXT_CHARS),
    ]


def _feed_stdin(monkeypatch: pytest.MonkeyPatch, data: bytes) -> None:
    """Make the helper read ``data`` from its stdin (D158)."""
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(buffer=io.BytesIO(data)))


def _run_helper(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], pdf: Path
) -> dict[str, object]:
    """Run the helper over ``pdf``'s bytes on stdin with resource limits disabled."""
    monkeypatch.setattr(helper, "limit_resources", lambda: None)
    _feed_stdin(monkeypatch, pdf.read_bytes())

    assert helper.main(_argv(helper.PDF_INPUT_KIND)) == 0

    return json.loads(capsys.readouterr().out)


def test_text_pdf_yields_fields_from_its_text_layer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """R-2.15: a text PDF yields the invoice fields with source ``pdf``."""
    pdf = tmp_path / "invoice.pdf"
    _write_text_pdf(pdf)

    payload = _run_helper(monkeypatch, capsys, pdf)

    assert payload["error"] is None
    fields = payload["reading"]["fields"]
    assert fields["ruc_emisor"]["value"] == SYNTHETIC_RUC
    assert fields["serie"]["value"] == "F001"
    assert fields["numero"]["value"] == "15160"
    assert fields["total"]["value"] == "49.90"
    for name in ("ruc_emisor", "serie", "numero", "total"):
        assert fields[name]["source"] == "pdf"
        assert fields[name]["confidence"] == FULL_CONFIDENCE


def test_text_pdf_card_line_is_consumed_and_never_returned(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """D216: a PDF's card payment line is a corroboration hint, so ``card_total`` never leaves the helper."""
    pdf = tmp_path / "invoice.pdf"
    _write_text_pdf(pdf, (*TEXT_LAYER_LINES, "TARJETA VISA S/ 49.90"))

    payload = _run_helper(monkeypatch, capsys, pdf)

    assert payload["error"] is None
    fields = payload["reading"]["fields"]
    assert fields["total"]["value"] == "49.90"
    assert "card_total" not in fields


def test_image_only_pdf_is_read_through_ocr(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """R-2.15: a PDF without a text layer goes through OCR and its fields have source ``ocr``."""
    pdf = tmp_path / "scan.pdf"
    _write_image_pdf(pdf)

    payload = _run_helper(monkeypatch, capsys, pdf)

    assert payload["error"] is None
    assert payload["ocr"] is True
    fields = payload["reading"]["fields"]
    assert fields["ruc_emisor"]["source"] == "ocr"
    assert fields["total"]["source"] == "ocr"


def test_open_pdf_six_pages_raises_too_many_pages(tmp_path: Path) -> None:
    """R-2.15: a six-page PDF raises ``TooManyPages`` against the five-page cap."""
    pdf = tmp_path / "long.pdf"
    _write_blank_pdf(pdf, MAX_PDF_PAGES + 1)

    with pytest.raises(TooManyPages, match="6 pages"):
        open_pdf(pdf, MAX_PDF_PAGES)


def test_helper_pdf_over_page_cap_reports_too_many_pages(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """R-2.15: a PDF over the page cap becomes the helper's ``too_many_pages`` error."""
    pdf = tmp_path / "long.pdf"
    _write_blank_pdf(pdf, MAX_PDF_PAGES + 1)

    payload = _run_helper(monkeypatch, capsys, pdf)

    assert payload["error"] == "too_many_pages"
    assert payload["reading"] is None


def test_open_pdf_random_bytes_raise_value_error(tmp_path: Path) -> None:
    """R-2.15: bytes that are not a PDF raise ``ValueError`` (unreadable)."""
    pdf = tmp_path / "random.pdf"
    pdf.write_bytes(b"not a pdf at all" * 100)

    with pytest.raises(ValueError, match="readable PDF"):
        open_pdf(pdf, MAX_PDF_PAGES)


def test_text_to_ocr_splits_lines_and_words_at_full_confidence() -> None:
    """R-2.15: a text layer becomes OCR lines of words, each word at full confidence."""
    ocr_text = text_to_ocr("RUC: 20000000001\r\nFACTURA ELECTRONICA\r\n\r\n")

    assert ocr_text.lines == (
        (
            OcrWord(text="RUC:", confidence=FULL_CONFIDENCE),
            OcrWord(text="20000000001", confidence=FULL_CONFIDENCE),
        ),
        (
            OcrWord(text="FACTURA", confidence=FULL_CONFIDENCE),
            OcrWord(text="ELECTRONICA", confidence=FULL_CONFIDENCE),
        ),
    )


def test_render_gray_page_one_is_a_gray_uint8_array(tmp_path: Path) -> None:
    """R-2.15: page 1 renders to a detached two-dimensional ``uint8`` array."""
    pdf = tmp_path / "invoice.pdf"
    _write_text_pdf(pdf)
    document = open_pdf(pdf, MAX_PDF_PAGES)
    try:
        gray = render_gray(document, MAX_PX, dpi=72)
    finally:
        document.close()

    assert gray.dtype == np.uint8
    assert gray.ndim == 2
    assert gray.shape == (TEXT_PAGE[1], TEXT_PAGE[0])


def test_render_gray_caps_a_page_larger_than_the_pixel_limit(tmp_path: Path) -> None:
    """R-9.1: a page whose long side exceeds ``max_px`` at 200 dpi renders with its long side capped."""
    pdf = tmp_path / "huge.pdf"
    _write_huge_page_pdf(pdf)
    document = open_pdf(pdf, MAX_PDF_PAGES)
    try:
        gray = render_gray(document, MAX_PX)
    finally:
        document.close()

    assert max(gray.shape) <= MAX_PX
    assert max(gray.shape) >= MAX_PX - 1


def test_render_gray_keeps_a_small_page_at_the_default_dpi(tmp_path: Path) -> None:
    """R-9.1: a page under the long-side cap renders at the full default 200 dpi unchanged."""
    pdf = tmp_path / "invoice.pdf"
    _write_text_pdf(pdf)
    document = open_pdf(pdf, MAX_PDF_PAGES)
    try:
        gray = render_gray(document, ROOMY_MAX_PX)
    finally:
        document.close()

    scale = DEFAULT_RENDER_DPI / PDF_POINTS_PER_INCH
    expected = (math.ceil(TEXT_PAGE[1] * scale), math.ceil(TEXT_PAGE[0] * scale))
    assert gray.shape == expected


def test_helper_reads_a_text_pdf_from_stdin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """D158: a synthetic PDF fed on stdin is read from its text layer."""
    pdf = tmp_path / "stdin.pdf"
    _write_text_pdf(pdf)

    payload = _run_helper(monkeypatch, capsys, pdf)

    assert payload["error"] is None
    assert payload["reading"]["fields"]["ruc_emisor"]["value"] == SYNTHETIC_RUC


def _raise_memory_error(document: pdfium.PdfDocument, options: object) -> dict[str, object]:
    """Stand in for ``_pdf_payload`` when the render cannot allocate its bitmap."""
    raise MemoryError


def test_pdf_memory_error_is_reported_unreadable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """R-9.1: an allocation failure while reading a PDF answers unreadable, not a retry."""
    pdf = tmp_path / "invoice.pdf"
    _write_blank_pdf(pdf, 1)
    monkeypatch.setattr(helper, "_pdf_payload", _raise_memory_error)

    payload = _run_helper(monkeypatch, capsys, pdf)

    assert payload == helper._unreadable(ocr=False)


def test_text_pdf_of_two_pages_reads_the_amounts_on_page_two(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """D272: the text layer of every page is read, in page order."""
    document = pdfium.PdfDocument.new()
    pages = (
        (f"RUC: {SYNTHETIC_RUC}", "FACTURA ELECTRONICA", "F001 - Nº 00001234"),
        ("OP. GRAVADAS S/ 100.00", "I.G.V. (18%) S/ 18.00", "IMPORTE TOTAL S/ 118.00"),
    )
    for lines in pages:
        page = document.new_page(width=TEXT_PAGE[0], height=TEXT_PAGE[1])
        for index, line in enumerate(lines):
            _add_text(page, document, line, FIRST_LINE_TOP - index * LINE_HEIGHT)
        page.gen_content()
    pdf = tmp_path / "two.pdf"
    document.save(str(pdf))
    document.close()

    payload = _run_helper(monkeypatch, capsys, pdf)

    fields = payload["reading"]["fields"]
    assert (fields["serie"]["value"], fields["numero"]["value"]) == ("F001", "1234")
    assert (fields["base"]["value"], fields["igv"]["value"], fields["total"]["value"]) == (
        "100.00",
        "18.00",
        "118.00",
    )
    assert fields["total"]["source"] == "pdf"


def _write_pages_pdf(path: Path, pages: tuple[tuple[str, ...], ...]) -> None:
    """Write a PDF with one page per tuple of text lines (an empty tuple is a page with no text)."""
    document = pdfium.PdfDocument.new()
    for lines in pages:
        page = document.new_page(width=TEXT_PAGE[0], height=TEXT_PAGE[1])
        for index, line in enumerate(lines):
            _add_text(page, document, line, FIRST_LINE_TOP - index * LINE_HEIGHT)
        page.gen_content()
    document.save(str(path))
    document.close()


def test_page_two_text_does_not_stop_the_ocr_of_a_scanned_page_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """D272 review: page 1 alone decides between its text layer and OCR."""
    pdf = tmp_path / "scan-then-text.pdf"
    _write_pages_pdf(pdf, ((), TEXT_LAYER_LINES))

    payload = _run_helper(monkeypatch, capsys, pdf)

    assert payload["ocr"] is True


def test_later_pages_fill_only_the_amounts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """D272 review: a serie and number on page 2 are not read; its total is."""
    pdf = tmp_path / "later.pdf"
    _write_pages_pdf(
        pdf,
        (
            (f"RUC: {SYNTHETIC_RUC}", "FACTURA ELECTRONICA DE VENTA para el cliente", "F001-15160"),
            ("GUIA B777-9999", "IMPORTE TOTAL S/ 20.00"),
        ),
    )

    fields = _run_helper(monkeypatch, capsys, pdf)["reading"]["fields"]

    assert (fields["serie"]["value"], fields["numero"]["value"]) == ("F001", "15160")
    assert fields["total"]["value"] == "20.00"


def test_document_pages_skips_a_later_page_pdfium_cannot_read() -> None:
    """D272 review: a bad page after the first is skipped, page 1's text is kept."""

    class _Page:
        def __init__(self, text: str | None) -> None:
            self._text = text

        def get_textpage(self) -> SimpleNamespace:
            if self._text is None:
                raise pdfium.PdfiumError("boom")
            return SimpleNamespace(get_text_range=lambda: self._text)

    document = [_Page("first"), _Page(None), _Page("third")]

    assert document_pages(document) == ["first", "", "third"]  # type: ignore[arg-type]


def test_page_one_total_wins_over_a_later_page_and_its_printed_url_is_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """D272 review: a later page adds no amount when page 1 has a total, but its printed address counts."""
    pdf = tmp_path / "wins.pdf"
    _write_pages_pdf(
        pdf,
        (
            (*TEXT_LAYER_LINES, "OP. GRAVADAS S/ 40.00"),
            (
                "IMPORTE TOTAL S/ 99.00",
                "Este documento puede ser validado en:",
                "https://facturas.tienda.example.pe/c",
            ),
        ),
    )

    reading = _run_helper(monkeypatch, capsys, pdf)["reading"]

    assert reading["fields"]["total"]["value"] == "49.90"
    assert reading["printed_url"] == "https://facturas.tienda.example.pe/c"


def test_text_pdf_total_below_base_plus_igv_is_not_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """D272: a total lower than the base plus IGV of the same text is dropped, not read at full confidence."""
    pdf = tmp_path / "low.pdf"
    _write_pages_pdf(
        pdf,
        (
            (f"RUC: {SYNTHETIC_RUC}", "FACTURA ELECTRONICA", "F001 - Nº 00001234"),
            ("OP. GRAVADAS S/ 100.00", "I.G.V. (18%) S/ 18.00", "TOTAL S/ 0.00"),
        ),
    )

    fields = _run_helper(monkeypatch, capsys, pdf)["reading"]["fields"]

    assert (fields["base"]["value"], fields["igv"]["value"]) == ("100.00", "18.00")
    assert "total" not in fields


def test_text_pdf_total_below_base_plus_igv_by_a_discount_is_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """D274: a total lower than base + IGV by the printed discount is valid and stays."""
    pdf = tmp_path / "discount.pdf"
    _write_pages_pdf(
        pdf,
        (
            (f"RUC: {SYNTHETIC_RUC}", "FACTURA ELECTRONICA", "F001 - Nº 00001234"),
            (
                "OP. GRAVADAS S/ 100.00",
                "I.G.V. (18%) S/ 18.00",
                "DESCUENTOS S/ 10.00",
                "IMPORTE TOTAL S/ 108.00",
            ),
        ),
    )

    fields = _run_helper(monkeypatch, capsys, pdf)["reading"]["fields"]

    assert fields["total"]["value"] == "108.00"


def test_document_pages_stops_reading_once_the_text_budget_is_spent() -> None:
    """R-9.2 (audit 2026-12-30): pages after the budget is spent are not read at all."""
    read: list[int] = []

    class _Page:
        def __init__(self, number: int) -> None:
            self._number = number

        def get_textpage(self) -> SimpleNamespace:
            read.append(self._number)
            return SimpleNamespace(get_text_range=lambda: "x" * MAX_TEXT_LAYER_CHARS)

    pages = document_pages([_Page(0), _Page(1), _Page(2)])  # type: ignore[arg-type]

    assert len(pages) == 1
    assert read == [0]
