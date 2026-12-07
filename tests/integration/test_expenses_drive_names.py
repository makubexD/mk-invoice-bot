"""E-D122: a file found by name is reused only when it is the same file."""

from __future__ import annotations

import pytest

from integration.expenses_fakes import FakeFolders
from invoicebot.kernel.storage import DriveItem
from invoicebot.modules.expenses import drive

pytestmark = pytest.mark.asyncio(loop_scope="session")

_NAME = "Factura_F001-1.pdf"


async def _save(folders: FakeFolders, name: str, data: bytes, kind: str = "invoice") -> tuple[str, str]:
    return await drive.save_file(folders, "root", kind, name, data, "application/pdf")


def _uploads(folders: FakeFolders) -> int:
    return sum(call == "put_file" for call, _args in folders.calls)


async def test_a_leftover_with_the_same_bytes_is_reused() -> None:
    """E-D122: a retry after a lost record uploads nothing."""
    folders = FakeFolders("root")
    first = await _save(folders, _NAME, b"same")

    assert await _save(folders, _NAME, b"same") == first
    assert _uploads(folders) == 1


async def test_other_bytes_take_the_next_free_name() -> None:
    """E-D122: another file is never passed off as this one."""
    folders = FakeFolders("root")
    first = await _save(folders, _NAME, b"one")

    second = await _save(folders, _NAME, b"two")
    third = await _save(folders, _NAME, b"three")

    assert [second[1], third[1]] == ["Factura_F001-1_02.pdf", "Factura_F001-1_03.pdf"]
    assert len({first[0], second[0], third[0]}) == 3
    assert await _save(folders, _NAME, b"two") == second


async def test_an_entry_without_a_checksum_is_another_file() -> None:
    """E-D122: a Google document of that name has no content to compare."""

    class _Native(FakeFolders):
        async def child(self, parent_id: str, name: str) -> DriveItem | None:
            if name == _NAME:
                return DriveItem("doc", name, is_folder=False)
            return await super().child(parent_id, name)

    folders = _Native("root")

    assert (await _save(folders, _NAME, b"mine"))[1] == "Factura_F001-1_02.pdf"


@pytest.mark.parametrize("label", ["Factura_F001-1", "boleta_B001-2"])
async def test_an_other_document_never_takes_an_invoices_name(label: str) -> None:
    """E-D122, R-G10: the invoice keeps its own name."""
    assert drive.file_name_for("other", ext="pdf", n=1, label=label) == f"Otro_{label}.pdf"
