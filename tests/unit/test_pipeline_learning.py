"""Tests for keeping a receipt photo (``pipeline/learning.py``)."""

from __future__ import annotations

import logging
import stat
from pathlib import Path

import pytest

from invoicebot.channels.media_limits import PNG_SIGNATURE
from invoicebot.pipeline.learning import keep_photo, keep_reading

_JPEG = b"\xff\xd8\xff\xe0synthetic"


def _source(tmp_path: Path, content: bytes) -> Path:
    path = tmp_path / "file"
    path.write_bytes(content)
    return path


def test_a_jpeg_is_kept_owner_only(tmp_path: Path) -> None:
    """R-2.16: a source with no suffix and JPEG bytes is kept as photo.jpg, owner only."""
    keep_photo(tmp_path / "data", 7, _source(tmp_path, _JPEG))

    root = tmp_path / "data" / "learning"
    copy = root / "7" / "photo.jpg"
    assert copy.read_bytes() == _JPEG
    assert stat.S_IMODE(copy.stat().st_mode) == 0o600
    assert stat.S_IMODE(copy.parent.stat().st_mode) == 0o700
    assert stat.S_IMODE(root.stat().st_mode) == 0o700


def test_a_png_keeps_its_suffix(tmp_path: Path) -> None:
    """R-2.16: PNG bytes are kept as photo.png."""
    keep_photo(tmp_path, 7, _source(tmp_path, PNG_SIGNATURE + b"synthetic"))

    assert [p.name for p in (tmp_path / "learning" / "7").iterdir()] == ["photo.png"]


def test_a_second_call_overwrites(tmp_path: Path) -> None:
    """R-2.16: a second download leaves one file with the new bytes."""
    keep_photo(tmp_path, 7, _source(tmp_path, _JPEG + b"-a-longer-first-copy"))
    keep_photo(tmp_path, 7, _source(tmp_path, _JPEG))

    files = list((tmp_path / "learning" / "7").iterdir())
    assert [p.name for p in files] == ["photo.jpg"]
    assert files[0].read_bytes() == _JPEG


def test_a_missing_source_only_warns(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """R-2.16: a failure raises nothing, keeps nothing and logs no path."""
    with caplog.at_level(logging.WARNING):
        keep_photo(tmp_path, 7, tmp_path / "file")

    assert not (tmp_path / "learning").exists()
    [record] = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert record.getMessage() == "photo not kept"
    assert str(tmp_path) not in str(vars(record))


def test_keep_photo_removes_an_earlier_case(tmp_path: Path) -> None:
    """R-2.16: a reused invoice id does not keep the old record or photo."""
    case = tmp_path / "learning" / "7"
    case.mkdir(parents=True)
    (case / "photo.png").write_bytes(b"old")
    (case / "record.json").write_text("{}")
    photo = tmp_path / "new"
    photo.write_bytes(b"new photo")

    keep_photo(tmp_path, 7, photo)

    assert sorted(p.name for p in case.iterdir()) == ["photo.jpg"]


def test_keep_reading_leaves_out_the_url_strip(tmp_path: Path) -> None:
    """R-2.16: the raw text under the consult anchor is not kept."""
    keep_reading(tmp_path, 7, {"reading": {"fields": {}, "url_strip": "JUAN PEREZ"}})

    case = tmp_path / "learning" / "7"
    assert "JUAN" not in (case / "record.json").read_text()
    assert [p.name for p in case.iterdir()] == ["record.json"]


def test_keep_reading_survives_a_malformed_reading(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """R-2.16: a reading without ``fields`` is only logged; it never raises into the extraction."""
    with caplog.at_level(logging.WARNING):
        keep_reading(tmp_path, 8, {"reading": {"url_strip": "x"}})

    assert not list(tmp_path.rglob("record.json"))
    [record] = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert record.getMessage() == "reading not kept"
    assert vars(record)["error_type"] == "KeyError"
