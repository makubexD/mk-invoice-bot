"""Unpack an XML download that the portal serves inside a zip (D218).

One job: replace a saved zip with the single XML it holds, within hard size limits.
"""

from __future__ import annotations

import lzma
import zipfile
import zlib
from pathlib import Path

from invoicebot.channels.media_limits import MediaRejected, check_zip

MAX_ZIP_ENTRIES = 1
MAX_ZIP_RATIO = 100
_ZIP_MAGIC = b"PK\x03\x04"
#: What zipfile raises on a broken, encrypted or unsupported archive, besides BadZipFile.
_ZIP_ERRORS = (zipfile.BadZipFile, zlib.error, lzma.LZMAError, EOFError, NotImplementedError, RuntimeError)


def unzip_xml(path: Path, max_xml_bytes: int, max_zip_bytes: int) -> None:
    """Replace a zipped download with its one XML entry; leave any other file alone.

    Raises:
        ValueError: the zip is larger than ``max_zip_bytes``, invalid, has other than one
            XML entry, or that entry is larger than ``max_xml_bytes``.
    """
    with path.open("rb") as file:
        if file.read(len(_ZIP_MAGIC)) != _ZIP_MAGIC:
            return
    if path.stat().st_size > max_zip_bytes:
        raise ValueError("the zip is too big")
    try:
        check_zip(path, MAX_ZIP_ENTRIES, MAX_ZIP_RATIO)
        data = _read_xml_entry(path, max_xml_bytes)
    except (MediaRejected, *_ZIP_ERRORS) as exc:
        raise ValueError("zipped XML rejected") from exc
    temp = path.with_name(path.name + ".unzip")
    try:
        temp.write_bytes(data)
        temp.replace(path)
    except OSError as exc:
        temp.unlink(missing_ok=True)
        raise ValueError("the unpacked XML could not be saved") from exc


def _read_xml_entry(path: Path, max_xml_bytes: int) -> bytes:
    """The bytes of the archive's only entry, which must be an XML within the cap."""
    with zipfile.ZipFile(path) as archive:
        entries = archive.infolist()
        if len(entries) != 1 or not entries[0].filename.lower().endswith(".xml"):
            raise ValueError("the zip must hold exactly one .xml entry")
        with archive.open(entries[0]) as entry:
            data = entry.read(max_xml_bytes + 1)
    if len(data) > max_xml_bytes:
        raise ValueError("the zipped XML is too big")
    return data
