"""kernel/sale_folder.py: the name a sale's document is filed under."""

from unittest.mock import AsyncMock

import pytest

from invoicebot.kernel import sale_folder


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
