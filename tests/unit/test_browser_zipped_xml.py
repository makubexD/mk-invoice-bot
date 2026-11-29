"""Unit tests for unpacking a zipped XML download (D218)."""

from __future__ import annotations

import zipfile
from pathlib import Path

import pytest

from invoicebot.fetchers.browser.zipped_xml import unzip_xml

_XML = b"<Invoice>hello</Invoice>"
_LIMIT = 1000


def _zip(path: Path, entries: dict[str, bytes], compression: int = zipfile.ZIP_STORED) -> Path:
    with zipfile.ZipFile(path, "w", compression=compression) as archive:
        for name, data in entries.items():
            archive.writestr(name, data)
    return path


def test_single_xml_entry_replaces_file(tmp_path: Path) -> None:
    """D218: a zip with one F001-1.XML entry becomes the entry's bytes."""
    path = _zip(tmp_path / "xml", {"F001-1.XML": _XML})
    unzip_xml(path, _LIMIT)
    assert path.read_bytes() == _XML
    assert [p.name for p in tmp_path.iterdir()] == ["xml"]


def test_plain_xml_unchanged(tmp_path: Path) -> None:
    """D218: a file that is not a zip is left alone."""
    path = tmp_path / "xml"
    path.write_bytes(_XML)
    unzip_xml(path, _LIMIT)
    assert path.read_bytes() == _XML


def test_two_entries_rejected(tmp_path: Path) -> None:
    """D218: a zip with two entries is rejected."""
    path = _zip(tmp_path / "xml", {"a.xml": _XML, "b.xml": _XML})
    with pytest.raises(ValueError, match="rejected"):
        unzip_xml(path, _LIMIT)


def test_non_xml_entry_rejected(tmp_path: Path) -> None:
    """D218: a zip whose only entry is a pdf is rejected."""
    path = _zip(tmp_path / "xml", {"a.pdf": _XML})
    with pytest.raises(ValueError, match="exactly one"):
        unzip_xml(path, _LIMIT)


def test_oversized_entry_rejected(tmp_path: Path) -> None:
    """D218: an entry larger than max_xml_bytes is rejected."""
    path = _zip(tmp_path / "xml", {"a.xml": b"x" * (_LIMIT + 1)})
    with pytest.raises(ValueError, match="too big"):
        unzip_xml(path, _LIMIT)


def test_high_ratio_rejected(tmp_path: Path) -> None:
    """D218: a zip compressing beyond the ratio limit is rejected."""
    path = _zip(tmp_path / "xml", {"a.xml": b"0" * 50_000}, zipfile.ZIP_DEFLATED)
    with pytest.raises(ValueError, match="rejected"):
        unzip_xml(path, 100_000)


def test_invalid_zip_rejected(tmp_path: Path) -> None:
    """D218: a file with the zip magic that is not a zip is rejected."""
    path = tmp_path / "xml"
    path.write_bytes(b"PK\x03\x04 not really a zip")
    with pytest.raises(ValueError, match="rejected"):
        unzip_xml(path, _LIMIT)
