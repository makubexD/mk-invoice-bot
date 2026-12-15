"""kernel/sale_folder.py: the name a sale's document is filed under."""

import hashlib
from unittest.mock import AsyncMock

import pytest

from invoicebot.kernel import sale_folder
from invoicebot.kernel.storage import DriveItem


@pytest.mark.parametrize(
    ("document", "name"),
    [
        ("EG07-00000012", "COT-1_Guía_EG07-00000012.pdf"),
        (None, "COT-1_Guía.pdf"),
        ("", "COT-1_Guía.pdf"),
        ("../../x", "COT-1_Guía.pdf"),
        ("E001-1\n2", "COT-1_Guía.pdf"),
        ("F" * 21, "COT-1_Guía.pdf"),
    ],
)
async def test_save_document_number_names_the_file_only_when_safe(document: str | None, name: str) -> None:
    """R-E9: ``_<document>`` is added to the name; a value read from a file is checked first."""
    folders = AsyncMock()
    folders.children.return_value = []
    filing = sale_folder.Filing(
        "COT-1", "folder", "Cliente", sale_folder.LOADING, "Guía", "pdf", "application/pdf", document
    )

    _, saved = await sale_folder.save(folders, "root", filing, b"x")

    assert saved == name


@pytest.mark.parametrize(
    ("reuse_same", "held", "name"),
    [
        (True, b"x", "COT-1_Guía.pdf"),
        (True, b"other", "COT-1_Guía_2.pdf"),
        (False, b"x", "COT-1_Guía_2.pdf"),
    ],
)
async def test_save_reuses_a_taken_name_only_for_the_same_bytes_when_asked(
    reuse_same: bool, held: bytes, name: str
) -> None:
    """R-E44: ``reuse_same`` returns a file of that name with these bytes; else the next free name."""
    folders = AsyncMock()
    checksum = hashlib.md5(held, usedforsecurity=False).hexdigest()
    folders.children.return_value = [DriveItem("old", "COT-1_Guía.pdf", is_folder=False, md5=checksum)]
    folders.put_file.return_value = "new"
    filing = sale_folder.Filing(
        "COT-1", "folder", "Cliente", sale_folder.LOADING, "Guía", "pdf", "application/pdf"
    )

    file_id, saved = await sale_folder.save(folders, "root", filing, b"x", reuse_same=reuse_same)

    assert (saved, file_id) == (name, "old" if name == "COT-1_Guía.pdf" else "new")
