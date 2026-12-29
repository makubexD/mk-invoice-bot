"""E-D882: the two folders that hold receipts are never an expense folder, for every reader of a month."""

from __future__ import annotations

import pytest

from integration.expenses_fakes import FakeFolders
from invoicebot.kernel.storage import INBOX_FOLDER, NO_EXPENSE_FOLDER, PURCHASES_FOLDER, DriveItem
from invoicebot.modules.expenses import drive, names
from invoicebot.modules.expenses.hand_rows import pick_folder

_RECEIPT_FOLDERS = (INBOX_FOLDER, NO_EXPENSE_FOLDER)
_MONTH = f"root/2026/11/{PURCHASES_FOLDER}"


def _folder(item_id: str, name: str) -> DriveItem:
    return DriveItem(item_id, name, is_folder=True)


def test_the_receipt_folders_keep_their_names() -> None:
    """E-D882: the names people see in Drive, sorted above every expense folder by their ``00_``."""
    assert _RECEIPT_FOLDERS == ("00_Por registrar", "00_No es gasto")


@pytest.mark.parametrize("name", _RECEIPT_FOLDERS)
def test_a_receipt_folder_has_no_number_and_no_key(name: str) -> None:
    """E-D882: decided once at the source, so no reader takes either for a payee's folder."""
    assert names.nn_prefix(name) is None
    assert names.folder_key(name) is None
    assert names.folder_key(name, labels=("Por registrar",)) is None


@pytest.mark.parametrize(
    ("name", "key"),
    [
        ("03_x", (3, "x")),
        ("00_Proveedor", (0, "proveedor")),
        ("00_Por registrar PENDIENTE", (0, "por registrar")),
        ("01_Por registrar", (1, "por registrar")),
    ],
)
def test_any_other_folder_keeps_its_number(name: str, key: tuple[int, str]) -> None:
    """R-G8: only the two exact names are left out; a hand-made folder still counts."""
    assert names.nn_prefix(name) == key[0]
    assert names.folder_key(name) == key


@pytest.mark.asyncio
async def test_month_nns_skips_the_receipt_folders() -> None:
    """R-G8: with both receipt folders and ``01_x`` the used numbers are {1}, so the next one is 2."""
    folders = FakeFolders()
    for name in (*_RECEIPT_FOLDERS, "01_x"):
        folders.mkdir(f"{_MONTH}/{name}")

    used = await drive.month_nns(folders, "root", 2026, 11)

    assert used == {1}
    assert max(used) + 1 == 2


@pytest.mark.asyncio
async def test_month_nns_of_a_month_with_only_receipt_folders_is_empty() -> None:
    """R-G8: a month capture filed into before any expense starts its numbers at 1."""
    folders = FakeFolders()
    for name in _RECEIPT_FOLDERS:
        folders.mkdir(f"{_MONTH}/{name}")

    assert await drive.month_nns(folders, "root", 2026, 11) == set()


@pytest.mark.parametrize(
    ("nn", "key"),
    [(0, "por registrar"), (None, "por registrar"), (0, "no es gasto"), (None, "no es gasto")],
)
def test_pick_folder_never_takes_a_receipt_folder(nn: int | None, key: str) -> None:
    """R-G71: a hand row that names one of the two folders, by number or by name alone, gets none."""
    children = [
        _folder("inbox", INBOX_FOLDER),
        _folder("no-expense", NO_EXPENSE_FOLDER),
        _folder("x", "03_x"),
    ]

    assert pick_folder(children, nn, key) is None


@pytest.mark.parametrize("nn", [3, None])
def test_pick_folder_still_matches_a_hand_made_folder_beside_them(nn: int | None) -> None:
    """R-G71: ``03_x`` is found by number and name, or by name alone, with both receipt folders there."""
    hand_made = _folder("x", "03_x")
    children = [_folder("inbox", INBOX_FOLDER), _folder("no-expense", NO_EXPENSE_FOLDER), hand_made]

    assert pick_folder(children, nn, "x") == hand_made
