"""What a pasted Drive address names (admin spec R-A20, E-D205)."""

import pytest

from invoicebot.kernel.drive_links import folder_id, spreadsheet_id

ID = "synthetic-id_0123456789"


@pytest.mark.parametrize(
    "link",
    [
        f"https://drive.google.com/drive/folders/{ID}",
        f"  https://drive.google.com/drive/u/0/folders/{ID}?usp=sharing  ",
        f"https://DRIVE.google.com/drive/folders/{ID}/",
    ],
)
def test_folder_id_of_a_folder_address(link: str) -> None:
    """R-A20: only the id is taken."""
    assert folder_id(link) == ID


@pytest.mark.parametrize(
    "link",
    [
        f"https://docs.google.com/spreadsheets/d/{ID}",
        f"https://docs.google.com/spreadsheets/d/{ID}/edit#gid=0",
        f"https://docs.google.com/spreadsheets/u/1/d/{ID}/edit?usp=sharing",
    ],
)
def test_spreadsheet_id_of_a_sheet_address(link: str) -> None:
    """R-A20: only the id is taken."""
    assert spreadsheet_id(link) == ID


@pytest.mark.parametrize(
    "link",
    [
        f"http://drive.google.com/drive/folders/{ID}",
        f"https://example.com/drive/folders/{ID}",
        f"https://drive.google.com.example.com/drive/folders/{ID}",
        f"https://someone@drive.google.com/drive/folders/{ID}",
        f"https://drive.google.com:8443/drive/folders/{ID}",
        f"https://drive.google.com/file/d/{ID}",
        "https://drive.google.com/drive/folders/short",
        "https://drive.google.com/drive/folders/bad%2Fid-000000",
        "https://[drive.google.com/drive/folders/x",
        f"https://drive.google.com/drive/folders/{ID}?x={'a' * 500}",
        ID,
        "carpeta de facturas",
        "",
    ],
)
def test_folder_id_refuses_anything_else(link: str) -> None:
    """R-A20: another host, scheme, shape or an over-long input names no folder."""
    assert folder_id(link) is None


def test_a_folder_address_is_no_spreadsheet() -> None:
    """R-A20: each kind takes only its own address."""
    assert spreadsheet_id(f"https://drive.google.com/drive/folders/{ID}") is None
    assert folder_id(f"https://docs.google.com/spreadsheets/d/{ID}") is None
