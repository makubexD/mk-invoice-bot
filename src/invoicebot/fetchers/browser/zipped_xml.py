"""Unpack an XML download that the portal serves inside a zip (D218).

One job: replace a saved zip with the single XML it holds, within hard size limits.
"""

from __future__ import annotations

import zipfile
from pathlib import Path

from invoicebot.channels.media_limits import MediaRejected, check_zip

MAX_ZIP_ENTRIES = 1
MAX_ZIP_RATIO = 100
_ZIP_MAGIC = b"PK\x03\x04"


def unzip_xml(path: Path, max_xml_bytes: int) -> None:
    """Replace a zipped download with its one XML entry; leave any other file alone.

    Raises:
        ValueError: the zip is invalid, has other than one XML entry, or is too big.
    """
    with path.open("rb") as file:
        if file.read(len(_ZIP_MAGIC)) != _ZIP_MAGIC:
            return
    try:
        check_zip(path, MAX_ZIP_ENTRIES, MAX_ZIP_RATIO)
        data = _read_xml_entry(path, max_xml_bytes)
    except (MediaRejected, zipfile.BadZipFile) as exc:
        raise ValueError("zipped XML rejected") from exc
    temp = path.with_name(path.name + ".unzip")
    temp.write_bytes(data)
    temp.replace(path)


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
