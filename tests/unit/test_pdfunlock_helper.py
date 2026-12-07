"""E-D037: the unlock helper removes a statement's password in its own process."""

from __future__ import annotations

import base64
import json
import subprocess
import sys
from datetime import date

import pypdfium2 as pdfium
import pytest

from bank_pdfs import month_lines_of, range_lines, statement_pdf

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
