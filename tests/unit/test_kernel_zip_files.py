"""Unit tests for opening a statement zip in memory (R-G55)."""

from __future__ import annotations

import io
import zipfile

from invoicebot.config.models import MediaLimits, MediaMaxBytes
from invoicebot.kernel.zip_files import Entry, Unopened, unpack

_PDF = b"%PDF-1.7 statement"
_OTHER_PDF = b"%PDF-1.7 other"


def _limits(*, pdf: int = 1000, entries: int = 20) -> MediaLimits:
    """Limits with the configured caps, lowered per test where needed."""
    return MediaLimits(
        max_megapixels=40,
        max_bytes=MediaMaxBytes(image=5_000_000, pdf=pdf, xml=1_000_000, zip=2_000_000),
        zip_max_entries=entries,
        zip_max_ratio=50,
    )


def _zip(files: list[tuple[str, bytes]]) -> bytes:
    """Build an uncompressed zip with the given members in order."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_STORED) as archive:
        for name, data in files:
            archive.writestr(name, data)
    return buffer.getvalue()


def _encrypted_zip(files: list[tuple[str, bytes]]) -> bytes:
    """Build a zip whose first member is flagged encrypted in the central directory."""
    raw = bytearray(_zip(files))
    central = raw.find(b"PK\x01\x02")
    raw[central + 8] |= 0x1
    return bytes(raw)


def test_unpack_pdfs_and_txt_keeps_order_and_nulls_non_pdf() -> None:
    """R-G55: two PDFs and a .txt give three entries in archive order, the .txt with no data."""
    data = _zip([("one.pdf", _PDF), ("notes.txt", b"hola"), ("two.PDF", _OTHER_PDF)])
    assert unpack(data, _limits()) == [
        Entry("one.pdf", _PDF),
        Entry("notes.txt", None),
        Entry("two.PDF", _OTHER_PDF),
    ]


def test_unpack_skips_directory_dotfile_and_macosx() -> None:
    """R-G55: a folder, .DS_Store and a member under __MACOSX/ are skipped."""
    data = _zip(
        [
            ("folder/", b""),
            (".DS_Store", b"junk"),
            ("__MACOSX/x.pdf", _PDF),
            ("good.pdf", _PDF),
        ]
    )
    assert unpack(data, _limits()) == [Entry("good.pdf", _PDF)]


def test_unpack_nested_path_keeps_cleaned_base_name() -> None:
    """R-G55: a path a/b/e.PDF gives the name e.PDF with its data."""
    assert unpack(_zip([("a/b/e.PDF", _PDF)]), _limits()) == [Entry("e.PDF", _PDF)]


def test_unpack_non_zip_is_broken() -> None:
    """R-G55: bytes that are not a zip give Unopened.BROKEN."""
    assert unpack(b"not a zip", _limits()) is Unopened.BROKEN


def test_unpack_encrypted_member_is_broken() -> None:
    """R-G55: a zip with a member flagged encrypted gives Unopened.BROKEN."""
    assert unpack(_encrypted_zip([("a.pdf", _PDF)]), _limits()) is Unopened.BROKEN


def test_unpack_over_entry_cap_is_too_big() -> None:
    """R-G55: more entries than zip_max_entries gives Unopened.TOO_BIG."""
    data = _zip([(f"{index}.pdf", _PDF) for index in range(3)])
    assert unpack(data, _limits(entries=2)) is Unopened.TOO_BIG


def test_unpack_pdf_over_cap_has_no_data_and_is_too_big_while_others_keep_theirs() -> None:
    """R-G55: a PDF over the cap has no data and too_big True; a .txt and a PDF within it have it False."""
    big = b"%PDF-1.7 " + b"x" * 30
    small = b"%PDF-1.7"
    data = _zip([("big.pdf", big), ("notes.txt", b"hola"), ("small.pdf", small)])
    assert unpack(data, _limits(pdf=20)) == [
        Entry("big.pdf", None, True),
        Entry("notes.txt", None, False),
        Entry("small.pdf", small, False),
    ]


def test_unpack_pdfs_over_the_total_budget_are_too_big() -> None:
    """R-G55: PDFs that each fit the cap but together pass two caps give Unopened.TOO_BIG."""
    data = _zip([(f"{index}.pdf", b"%PDF-1.7" + bytes([index]) * 10) for index in range(3)])
    assert unpack(data, _limits(pdf=20)) is Unopened.TOO_BIG
    assert isinstance(unpack(data, _limits(pdf=40)), list)


def test_unpack_empty_zip_gives_empty_list() -> None:
    """R-G55: an empty zip gives no entries."""
    assert unpack(_zip([]), _limits()) == []
