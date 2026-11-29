"""Unit tests for unpacking a zipped XML download (D218)."""

from __future__ import annotations

import zipfile
from collections.abc import Callable
from pathlib import Path

import pytest

from invoicebot.fetchers.browser.zipped_xml import unzip_xml

_XML = b"<Invoice>hello</Invoice>"
_LIMIT = 1000
_ZIP_LIMIT = 100_000


def _zip(path: Path, entries: dict[str, bytes], compression: int = zipfile.ZIP_STORED) -> Path:
    with zipfile.ZipFile(path, "w", compression=compression) as archive:
        for name, data in entries.items():
            archive.writestr(name, data)
    return path


def test_single_xml_entry_replaces_file(tmp_path: Path) -> None:
    """D218: a zip with one F001-1.XML entry becomes the entry's bytes."""
    path = _zip(tmp_path / "xml", {"F001-1.XML": _XML})
    unzip_xml(path, _LIMIT, _ZIP_LIMIT)
    assert path.read_bytes() == _XML
    assert [p.name for p in tmp_path.iterdir()] == ["xml"]


def test_plain_xml_unchanged(tmp_path: Path) -> None:
    """D218: a file that is not a zip is left alone."""
    path = tmp_path / "xml"
    path.write_bytes(_XML)
    unzip_xml(path, _LIMIT, _ZIP_LIMIT)
    assert path.read_bytes() == _XML


def test_two_entries_rejected(tmp_path: Path) -> None:
    """D218: a zip with two entries is rejected."""
    path = _zip(tmp_path / "xml", {"a.xml": _XML, "b.xml": _XML})
    with pytest.raises(ValueError, match="rejected"):
        unzip_xml(path, _LIMIT, _ZIP_LIMIT)


def test_non_xml_entry_rejected(tmp_path: Path) -> None:
    """D218: a zip whose only entry is a pdf is rejected."""
    path = _zip(tmp_path / "xml", {"a.pdf": _XML})
    with pytest.raises(ValueError, match="exactly one"):
        unzip_xml(path, _LIMIT, _ZIP_LIMIT)


def test_oversized_entry_rejected(tmp_path: Path) -> None:
    """D218: an entry larger than max_xml_bytes is rejected."""
    path = _zip(tmp_path / "xml", {"a.xml": b"x" * (_LIMIT + 1)})
    with pytest.raises(ValueError, match="too big"):
        unzip_xml(path, _LIMIT, _ZIP_LIMIT)


def test_high_ratio_rejected(tmp_path: Path) -> None:
    """D218: a zip compressing beyond the ratio limit is rejected."""
    path = _zip(tmp_path / "xml", {"a.xml": b"0" * 50_000}, zipfile.ZIP_DEFLATED)
    with pytest.raises(ValueError, match="rejected"):
        unzip_xml(path, 100_000, _ZIP_LIMIT)


def test_invalid_zip_rejected(tmp_path: Path) -> None:
    """D218: a file with the zip magic that is not a zip is rejected."""
    path = tmp_path / "xml"
    path.write_bytes(b"PK\x03\x04 not really a zip")
    with pytest.raises(ValueError, match="rejected"):
        unzip_xml(path, _LIMIT, _ZIP_LIMIT)


def test_zip_over_the_zip_limit_is_rejected(tmp_path: Path) -> None:
    """D218: a zip larger than the zip size limit is rejected before it is opened."""
    path = _zip(tmp_path / "xml", {"a.xml": _XML})
    with pytest.raises(ValueError, match="the zip is too big"):
        unzip_xml(path, _LIMIT, path.stat().st_size - 1)


def _encrypted(path: Path) -> Path:
    """Set the encryption flag on the one entry of a stored zip, as a password-protected zip has."""
    data = bytearray(path.read_bytes())
    data[6] |= 0x01  # local file header, general purpose flag
    central = data.index(b"PK\x01\x02")
    data[central + 8] |= 0x01  # central directory header, general purpose flag
    path.write_bytes(bytes(data))
    return path


def _corrupt_deflate(path: Path) -> Path:
    """Overwrite the compressed bytes of a deflated zip's one entry with garbage."""
    data = bytearray(path.read_bytes())
    name_length = int.from_bytes(data[26:28], "little")
    start = 30 + name_length
    data[start : start + 8] = b"\xff" * 8
    path.write_bytes(bytes(data))
    return path


@pytest.mark.parametrize("spoil", [_encrypted, _corrupt_deflate])
def test_unreadable_zip_entry_is_rejected(tmp_path: Path, spoil: Callable[[Path], Path]) -> None:
    """D218: an encrypted entry or a corrupt deflate stream is rejected, not raised as another error."""
    path = _zip(tmp_path / "xml", {"a.xml": _XML * 20}, zipfile.ZIP_DEFLATED)
    spoil(path)
    with pytest.raises(ValueError, match="rejected"):
        unzip_xml(path, _LIMIT, _ZIP_LIMIT)
