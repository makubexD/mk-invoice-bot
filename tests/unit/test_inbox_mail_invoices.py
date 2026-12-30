"""R-I15, R-I21: which files of a mail the scan reads."""

from __future__ import annotations

from invoicebot.kernel.files import MediaFile
from invoicebot.modules.inbox.mail_invoices import pick_pdfs

_PDF = b"%PDF-1.4 body"


def _file(name: str, data: bytes = _PDF, mime: str = "application/pdf") -> MediaFile:
    return MediaFile(data, mime, name)


def test_a_pdf_over_the_cap_is_reported_and_never_returned() -> None:
    """R-I21: one byte over the cap is left out, and its position says where it was."""
    picked = pick_pdfs([_file("a.pdf"), _file("b.pdf", _PDF + b"x")], max_pdfs=3, max_bytes=len(_PDF))

    assert [c.position for c in picked.to_read] == [0]
    assert picked.too_big == (1,)


def test_a_pdf_named_file_without_the_pdf_header_is_dropped() -> None:
    """R-I15: the bytes decide, not the name."""
    picked = pick_pdfs([_file("x.pdf", b"<html>")], max_pdfs=3, max_bytes=1000)

    assert (picked.to_read, picked.too_big) == ((), ())


def test_a_pdf_with_another_mime_is_kept_with_the_mime_forced() -> None:
    """R-I15: the sender's MIME is not trusted."""
    picked = pick_pdfs([_file("x.pdf", mime="application/octet-stream")], max_pdfs=3, max_bytes=1000)

    assert [c.file.mime for c in picked.to_read] == ["application/pdf"]


def test_a_typed_pdf_without_a_pdf_name_is_kept() -> None:
    """R-I15: the type alone also makes a candidate."""
    picked = pick_pdfs([_file("factura")], max_pdfs=3, max_bytes=1000)

    assert [c.position for c in picked.to_read] == [0]


def test_only_the_first_pdfs_up_to_the_limit_are_kept_and_xml_is_ignored() -> None:
    """R-I15, R-I21: five PDFs with a limit of three keep the first three; an XML is never a candidate."""
    files = [_file("a.xml", b"<x/>", "text/xml"), *(_file(f"{n}.pdf") for n in range(5))]

    picked = pick_pdfs(files, max_pdfs=3, max_bytes=1000)

    assert [c.position for c in picked.to_read] == [1, 2, 3]
