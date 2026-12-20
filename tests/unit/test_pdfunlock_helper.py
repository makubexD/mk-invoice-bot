"""E-D037: the unlock helper removes a statement's password in its own process."""

from __future__ import annotations

import base64
import io
import json
import os
import subprocess
import sys
import zlib
from datetime import date

import pypdfium2 as pdfium
import pytest

from bank_pdfs import month_lines_of, placed_pdf, range_lines, sized_placed_pdf, statement_pdf
from invoicebot.pdfunlock import __main__ as helper
from invoicebot.pdfunlock.__main__ import _unlock
from invoicebot.pdfunlock.unlock import DEFAULT_MAX_BYTES, DEFAULT_MAX_PAGES, HelperUnlocker

PASSWORD = "right"  # noqa: S105 - synthetic test password
MAX_BYTES = 1_000_000
MAX_PAGES = 5


def _helper(args: list[str], stdin: bytes) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(  # noqa: S603 - fixed argv: this interpreter running our own module
        [sys.executable, "-m", "invoicebot.pdfunlock", *args],
        input=stdin,
        capture_output=True,
        check=False,
        timeout=60,
    )


def _run(
    pdf: bytes, passwords: list[str], *, max_bytes: int = MAX_BYTES, max_pages: int = MAX_PAGES
) -> tuple[dict[str, str], str]:
    request = json.dumps({"pdf": base64.b64encode(pdf).decode("ascii"), "passwords": passwords})
    done = _helper([str(max_bytes), str(max_pages)], request.encode("ascii"))
    assert done.returncode == 0
    return json.loads(done.stdout), done.stdout.decode("utf-8") + done.stderr.decode("utf-8")


def _month_pdf(password: str | None = None) -> bytes:
    return statement_pdf(month_lines_of("5678", "USD", "NOVIEMBRE", 2026), password=password)


def test_plain_pdf_is_plain_with_its_text() -> None:
    """E-D037: a PDF with no password is ``plain``, holds the text and returns no bytes."""
    pdf = statement_pdf(range_lines("1234", "SOLES", date(2026, 11, 1), date(2026, 11, 30)))
    result, _ = _run(pdf, [])
    assert result["state"] == "plain"
    assert "Moneda" in result["text"]
    assert "pdf" not in result


def test_empty_user_password_pdf_is_plain_with_a_copy_without_security() -> None:
    """R-G33: a PDF encrypted with an empty user password is ``plain`` and comes back without security."""
    pdf = _month_pdf("")
    assert b"/Encrypt" in pdf
    result, _ = _run(pdf, [])
    assert result["state"] == "plain"
    copy = base64.b64decode(result["pdf"])
    assert b"/Encrypt" not in copy
    document = pdfium.PdfDocument(copy)
    try:
        assert document[0].get_textpage().get_text_range() == result["text"]
    finally:
        document.close()
    assert "Moneda" in result["text"]


def test_encrypted_pdf_is_unlocked_by_the_right_password() -> None:
    """E-D037: the right password in the list unlocks; the returned copy opens with no password."""
    result, output = _run(_month_pdf(PASSWORD), ["wrong", PASSWORD])
    assert result["state"] == "unlocked"
    assert "Moneda" in result["text"]
    document = pdfium.PdfDocument(base64.b64decode(result["pdf"]))
    try:
        assert "Moneda" in document[0].get_textpage().get_text_range()
    finally:
        document.close()
    assert PASSWORD not in output


def test_encrypted_pdf_with_only_wrong_passwords_is_locked() -> None:
    """E-D037: no password works, so the state is ``locked``."""
    result, output = _run(_month_pdf(PASSWORD), ["wrong"])
    assert result == {"state": "locked"}
    assert PASSWORD not in output


def test_encrypted_pdf_with_no_passwords_is_locked() -> None:
    """E-D037: an empty password list leaves an encrypted PDF ``locked``."""
    assert _run(_month_pdf(PASSWORD), [])[0] == {"state": "locked"}


def test_not_a_pdf_is_unreadable() -> None:
    """E-D037: bytes that are not a PDF are ``unreadable``."""
    assert _run(b"not a pdf", [PASSWORD])[0] == {"state": "unreadable"}


def test_input_above_max_bytes_is_unreadable() -> None:
    """E-D037: a PDF above ``max_bytes`` is ``unreadable`` without being opened."""
    pdf = _month_pdf()
    result, _ = _run(pdf, [], max_bytes=len(pdf) - 1)
    assert result == {"state": "unreadable"}


def test_pdf_above_max_pages_is_unreadable() -> None:
    """E-D037: a PDF with more pages than ``max_pages`` is ``unreadable``."""
    assert _run(_month_pdf(), [], max_pages=0)[0] == {"state": "unreadable"}


@pytest.mark.parametrize(
    "request_text", ["not json", "{}", '{"pdf": 1, "passwords": []}', '{"pdf": "", "passwords": "x"}']
)
def test_malformed_request_is_unreadable(request_text: str) -> None:
    """E-D037: a request that is not the documented JSON is ``unreadable``."""
    done = _helper([str(MAX_BYTES), str(MAX_PAGES)], request_text.encode("ascii"))
    assert done.returncode == 0
    assert json.loads(done.stdout) == {"state": "unreadable"}


def test_bad_arguments_exit_non_zero() -> None:
    """E-D037: a missing or non-numeric argument is an exit code 1."""
    done = _helper(["x"], b"")
    assert done.returncode == 1


def _saved(document: pdfium.PdfDocument) -> bytes:
    buffer = io.BytesIO()
    document.save(buffer)
    document.close()
    return buffer.getvalue()


def _flate_bomb() -> bytes:
    """A small PDF whose one content stream draws text millions of times."""
    stream = zlib.compress(b"BT /F1 12 Tf " + b"(a) Tj\n" * 5_000_000 + b"ET", 9)
    head = (
        b"%PDF-1.4\n"
        b"1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n"
        b"2 0 obj << /Type /Pages /Kids [3 0 R] /Count 1 >> endobj\n"
        b"3 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 4 0 R"
        b" /Resources << /Font << /F1 5 0 R >> >> >> endobj\n"
        b"5 0 obj << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> endobj\n"
    )
    contents = b"4 0 obj << /Length %d /Filter /FlateDecode >>\nstream\n" % len(stream)
    return head + contents + stream + b"\nendstream endobj\ntrailer << /Root 1 0 R >>\n%%EOF\n"


def test_helper_process_sets_the_core_limit_with_the_others() -> None:
    """R-9.2: the helper holds the passwords, so it may not dump core; memory and CPU are capped too."""
    code = (
        "import resource as r; from invoicebot.pdfunlock.__main__ import _limit_resources as limit; limit();"
        "print([r.getrlimit(n)[1] for n in (r.RLIMIT_AS, r.RLIMIT_CPU, r.RLIMIT_FSIZE, r.RLIMIT_CORE)])"
    )
    done = subprocess.run(  # noqa: S603 - fixed argv: this interpreter running our own code
        [sys.executable, "-c", code], capture_output=True, check=True, timeout=60
    )
    assert json.loads(done.stdout) == [512 * 1024 * 1024, 10, 0, 0]


def test_plain_pdf_text_is_in_reading_order() -> None:
    """R-G33: lines come back top to bottom, and left to right within a row, not in drawing order."""
    pdf = placed_pdf([("BOTTOM", 50, 700), ("RIGHT", 250, 760), ("LEFT", 50, 760), ("TOP", 50, 780)])
    result, _ = _run(pdf, [])
    assert result["state"] == "plain"
    assert result["text"].splitlines() == ["TOP", "LEFT RIGHT", "BOTTOM"]


def test_two_columns_drawn_by_column_come_back_as_rows() -> None:
    """R-G33: fragments at the same height are one line, left to right, even drawn column by column."""
    pdf = placed_pdf(
        [
            ("L1", 50, 760),
            ("L2", 50, 745),
            ("L3", 50, 730),
            ("R1", 250, 760),
            ("R2", 250, 745),
            ("R3", 250, 730),
        ]
    )
    result, _ = _run(pdf, [])
    assert result["text"].splitlines() == ["L1 R1", "L2 R2", "L3 R3"]


def test_lines_14pt_apart_with_a_12pt_font_stay_separate() -> None:
    """R-G33: lines 14pt apart with a 12pt font are two rows, not one."""
    pdf = placed_pdf([("TOP", 50, 760), ("BOTTOM", 50, 746)])
    result, _ = _run(pdf, [])
    assert result["text"].splitlines() == ["TOP", "BOTTOM"]


def test_fragments_of_different_heights_on_one_row_stay_one_line() -> None:
    """R-G33: fragments on one row whose heights differ by about 2pt are one line."""
    pdf = sized_placed_pdf([("LEFT", 50, 760, 12), ("RIGHT", 250, 760, 10)])
    result, _ = _run(pdf, [])
    assert result["text"].splitlines() == ["LEFT RIGHT"]


def test_rotated_pdf_text_keeps_the_drawing_order() -> None:
    """R-G33: a rotated page is not reordered, its character boxes ignore the rotation."""
    document = pdfium.PdfDocument(placed_pdf([("BOTTOM", 50, 700), ("TOP", 50, 780)]))
    document[0].set_rotation(90)
    rotated = io.BytesIO()
    document.save(rotated)
    result, _ = _run(rotated.getvalue(), [])
    assert result["text"].splitlines() == ["BOTTOM", "TOP"]


def test_statement_with_the_most_pages_still_opens() -> None:
    """R-9.1: the limits leave room for a statement of ``DEFAULT_MAX_PAGES`` pages."""
    source = pdfium.PdfDocument(_month_pdf())
    document = pdfium.PdfDocument.new()
    document.import_pages(source, [0] * DEFAULT_MAX_PAGES)
    pdf = _saved(document)
    source.close()
    result, _ = _run(pdf, [], max_pages=DEFAULT_MAX_PAGES)
    assert result["state"] == "plain"
    assert result["text"].count("Moneda") == DEFAULT_MAX_PAGES


def test_pdf_near_max_bytes_still_opens() -> None:
    """R-9.1: the limits leave room for a PDF just under the size cap."""
    document = pdfium.PdfDocument.new()
    document.new_page(595, 842)
    document.new_attachment("padding").set_data(os.urandom(DEFAULT_MAX_BYTES - 100_000))
    pdf = _saved(document)
    assert DEFAULT_MAX_BYTES - 100_000 < len(pdf) <= DEFAULT_MAX_BYTES
    result, _ = _run(pdf, [], max_bytes=DEFAULT_MAX_BYTES)
    assert result["state"] == "plain"


def test_encrypted_pdf_near_max_bytes_comes_back_as_a_copy() -> None:
    """R-9.1: saving the copy without security of a PDF just under the size cap fits in the limits."""
    pdf = statement_pdf(
        month_lines_of("5678", "USD", "NOVIEMBRE", 2026), password="", padding=DEFAULT_MAX_BYTES - 100_000
    )
    result, _ = _run(pdf, [], max_bytes=DEFAULT_MAX_BYTES)
    assert result["state"] == "plain"
    assert len(base64.b64decode(result["pdf"])) > DEFAULT_MAX_BYTES * 9 // 10


def test_copy_larger_than_the_size_cap_is_unreadable() -> None:
    """R-9.1: the copy without security can outgrow the input; above the cap none comes back."""
    pdf = _month_pdf(PASSWORD)
    copy = base64.b64decode(_unlock(pdf, [PASSWORD], MAX_PAGES, MAX_BYTES)["pdf"])
    assert _unlock(pdf, [PASSWORD], MAX_PAGES, len(copy) - 1) == {"state": "unreadable"}


def test_pdf_with_too_much_text_is_unreadable() -> None:
    """R-9.1: more text than a statement could hold is refused before the caller scans it."""
    pdf = statement_pdf(["x" * 100] * 11_000)
    assert _run(pdf, [])[0] == {"state": "unreadable"}


def test_pdf_text_above_the_raw_cap_is_unreadable(monkeypatch: pytest.MonkeyPatch) -> None:
    """R-9.1: the text cap is checked on the raw page text before any line is built."""
    monkeypatch.setattr(helper, "MAX_TEXT_CHARS", 10)
    assert _unlock(_month_pdf(), [], MAX_PAGES, MAX_BYTES) == {"state": "unreadable"}


def test_helper_process_is_not_dumpable() -> None:
    """R-9.2: no crash handler, piped ones included, gets the memory that holds the passwords."""
    code = (
        "import ctypes; from invoicebot.pdfunlock.__main__ import _limit_resources as limit; limit();"
        "print(ctypes.CDLL(None).prctl(3, 0, 0, 0, 0))"  # 3 is PR_GET_DUMPABLE
    )
    done = subprocess.run(  # noqa: S603 - fixed argv: this interpreter running our own code
        [sys.executable, "-c", code], capture_output=True, check=True, timeout=60
    )
    assert done.stdout.strip() == b"0"


async def test_flate_bomb_is_ended_by_the_limits_not_by_the_timeout() -> None:
    """R-9.2: a small PDF that expands enormously dies in the helper before the caller's timeout."""
    pdf = _flate_bomb()
    assert len(pdf) < 200_000
    with pytest.raises(RuntimeError, match="exited with code"):
        await HelperUnlocker(read_password=lambda _name: None).unlock(pdf, ())
