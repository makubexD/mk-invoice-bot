"""E-D037 spike: pdfium alone removes a statement's password (no new PDF library)."""

from __future__ import annotations

import io
from datetime import date

import pypdfium2 as pdfium
import pypdfium2.raw as pdfium_raw
import pytest
from pypdfium2 import PdfiumError

from bank_pdfs import month_lines_of, range_lines, statement_pdf


def _text(data: bytes, password: str | None = None) -> str:
    document = pdfium.PdfDocument(data, password=password)
    try:
        return "\n".join(page.get_textpage().get_text_range() for page in document)
    finally:
        document.close()


def _without_security(data: bytes, password: str) -> bytes:
    """Save a copy with the password removed: ``FPDF_SaveAsCopy`` + ``FPDF_REMOVE_SECURITY``."""
    document = pdfium.PdfDocument(data, password=password)
    try:
        buffer = io.BytesIO()
        document.save(buffer, flags=pdfium_raw.FPDF_REMOVE_SECURITY)
        return buffer.getvalue()
    finally:
        document.close()


def test_plain_range_statement_text_holds_every_line() -> None:
    """E-D037: a plain range statement's pdfium text holds every line."""
    lines = range_lines("1234", "SOLES", date(2026, 11, 1), date(2026, 11, 30))
    text = _text(statement_pdf(lines))
    for line in lines:
        assert line in text


def test_encrypted_month_statement_password_is_removed() -> None:
    """E-D037: no password and a wrong one fail; the right one opens; the saved copy opens bare."""
    lines = month_lines_of("5678", "USD", "NOVIEMBRE", 2026)
    original = _text(statement_pdf(lines))
    encrypted = statement_pdf(lines, password="secret")  # noqa: S106 - synthetic test password
    with pytest.raises(PdfiumError):
        pdfium.PdfDocument(encrypted)
    with pytest.raises(PdfiumError):
        pdfium.PdfDocument(encrypted, password="wrong")  # noqa: S106 - synthetic test password
    assert _text(encrypted, "secret") == original
    copy = _without_security(encrypted, "secret")
    assert _text(copy) == original


def test_missing_total_leaves_its_line_out() -> None:
    """R-G33: a total passed as None leaves its line out."""
    lines = month_lines_of("5678", "PEN", "NOVIEMBRE", 2026, total_in=None)
    assert not any(line.startswith("Depositos") for line in lines)
    assert "Retiros 800.00" in lines
