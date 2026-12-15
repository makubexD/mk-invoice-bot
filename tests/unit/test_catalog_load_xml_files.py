"""R-C23: a zipped XML bundle from the mailbox is held to a total size, not only a size per file."""

from __future__ import annotations

import io
import os
import zipfile

import pytest

from invoicebot.catalog_load.xml_files import xml_files
from invoicebot.extract.ubl import MAX_XML_BYTES


async def test_zip_just_under_the_total_cap_gives_its_files() -> None:
    """R-C23: four almost-2 MB members are within the total cap; each is read (and refused as no invoice)."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for number in range(4):
            archive.writestr(f"f{number}.xml", os.urandom(MAX_XML_BYTES - 1024))

    files = await xml_files(buffer.getvalue(), "lote.zip", source="correo", ref="m1/lote.zip")

    assert len(files) == 4
    assert all(f.file_name == "lote.zip" for f in files)


async def test_zip_whose_xml_files_are_big_together_is_one_problem_file() -> None:
    """R-C23: five almost-2 MB members pass the per-file cap but not the total one."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for number in range(5):
            archive.writestr(f"f{number}.xml", os.urandom(MAX_XML_BYTES - 1024))

    files = await xml_files(buffer.getvalue(), "lote.zip", source="correo", ref="m1/lote.zip")

    assert [(f.file_name, f.problem, f.rows) for f in files] == [("lote.zip", "ValueError", ())]


def _zip_with_a_broken_member(damage: str) -> bytes:
    """A small zip whose one member has bad deflate data, or a compression method nothing reads."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("a.xml", b"<a/>" * 100)
    data = bytearray(buffer.getvalue())
    if damage == "data":
        data[30 + len("a.xml")] = 0xFF
    else:
        central = data.index(b"PK\x01\x02")
        data[8] = data[central + 10] = 99
    return bytes(data)


@pytest.mark.parametrize(("damage", "kind"), [("data", "error"), ("method", "NotImplementedError")])
async def test_a_zip_member_that_cannot_be_read_is_one_problem_file(damage: str, kind: str) -> None:
    """R-C23: a broken member is that file's problem, not the end of the load."""
    files = await xml_files(_zip_with_a_broken_member(damage), "lote.zip", source="correo", ref="m1")

    assert [(f.problem, f.rows) for f in files] == [(kind, ())]
