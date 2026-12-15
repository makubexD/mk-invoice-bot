"""The invoice XML files of a load, whether they came loose or inside a zip (R-C23, E-D073).

Mail and Drive both hand over the bytes of an attachment or a file; this module turns them into
``LoadFile`` values. A file that cannot be read becomes a ``LoadFile`` with a problem (the error's class
name, never its text), so one bad file does not stop the load.
"""

from __future__ import annotations

import asyncio
import io
import tempfile
import zipfile
from pathlib import Path
from typing import Final

from invoicebot.catalog_load.invoice_xml import NotAnInvoice, invoice_rows
from invoicebot.channels.media_limits import ZIP_READ_ERRORS, MediaRejected, check_zip
from invoicebot.extract.ubl import MAX_XML_BYTES, XmlRejected
from invoicebot.modules.catalog.api import LoadFile

XML_SUFFIX: Final = ".xml"
ZIP_SUFFIX: Final = ".zip"
_MAX_ZIP_ENTRIES: Final = 100
_MAX_ZIP_RATIO: Final = 100
#: All the XML of one zip, held at once.
_MAX_ZIP_XML_BYTES: Final = 4 * MAX_XML_BYTES
_NOT_AN_INVOICE: Final = "not an invoice"


async def xml_files(
    data: bytes, name: str, *, source: str, ref: str, name_is_claimed: bool = False
) -> list[LoadFile]:
    """Return one ``LoadFile`` per XML of the file ``name``; a zip that cannot be opened is one problem file.

    A zip member's ``file_ref`` is ``ref/<member>``; ``file_name`` is always the outer file's ``name``.
    """
    if not name.lower().endswith(ZIP_SUFFIX):
        return [xml_file(data, source=source, ref=ref, name=name, name_is_claimed=name_is_claimed)]
    try:
        members = await asyncio.to_thread(_unzip, data)
    except (MediaRejected, ValueError, *ZIP_READ_ERRORS) as err:
        return [LoadFile(source, ref, name, (), problem=type(err).__name__)]
    return [
        xml_file(content, source=source, ref=f"{ref}/{member}", name=name, name_is_claimed=name_is_claimed)
        for member, content in members
    ]


def xml_file(content: bytes, *, source: str, ref: str, name: str, name_is_claimed: bool = False) -> LoadFile:
    """Return the invoice's rows, or the reason the XML has none."""
    try:
        rows = invoice_rows(
            content, source=source, file_ref=ref, file_name=name, name_is_claimed=name_is_claimed
        )
    except NotAnInvoice:
        return LoadFile(source, ref, name, (), ignored=_NOT_AN_INVOICE)
    except XmlRejected as err:
        return LoadFile(source, ref, name, (), problem=type(err).__name__)
    return LoadFile(source, ref, name, rows)


def _unzip(data: bytes) -> list[tuple[str, bytes]]:
    """Return the ``.xml`` members of a zip, after the entry-count and ratio checks.

    Raises:
        MediaRejected: too many entries or too much compression.
        ValueError: an XML member, or all of them together, is over the size cap.
    """
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "attachment.zip"
        path.write_bytes(data)
        check_zip(path, _MAX_ZIP_ENTRIES, _MAX_ZIP_RATIO)
    found: list[tuple[str, bytes]] = []
    total = 0
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        for entry in archive.infolist():
            if not entry.filename.lower().endswith(XML_SUFFIX):
                continue
            with archive.open(entry) as member:
                content = member.read(MAX_XML_BYTES + 1)
            if len(content) > MAX_XML_BYTES:
                raise ValueError("a zipped XML is too big")
            total += len(content)
            if total > _MAX_ZIP_XML_BYTES:
                raise ValueError("the zipped XML files are too big together")
            found.append((entry.filename, content))
    return found
