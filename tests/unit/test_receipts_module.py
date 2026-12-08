"""The receipts module: its settings and their checks."""

from typing import Any

import pytest

from invoicebot.kernel.config import ErpConfig
from invoicebot.modules.receipts import api
from invoicebot.modules.receipts.settings import ReceiptSettings

_SECTION: dict[str, Any] = {
    "account": "owner",
    "folder_id": "1ExampleReceiptsFolderId000",
    "sheet": {"spreadsheet_id": "1ExampleReceiptsSheetId0000", "tab": "Recibos"},
}


def _erp(section: dict[str, Any]) -> ErpConfig:
    return ErpConfig.model_validate({"enabled": ["receipts"], "modules": {"receipts": section}})


def test_the_section_is_read() -> None:
    """R-U2: the account, the folder and the sheet come from ``modules.receipts``."""
    settings = ReceiptSettings.from_erp(_erp(_SECTION))

    assert (settings.account, settings.folder_id) == ("owner", "1ExampleReceiptsFolderId000")
    assert (settings.sheet.spreadsheet_id, settings.sheet.tab) == ("1ExampleReceiptsSheetId0000", "Recibos")


@pytest.mark.parametrize(
    "change",
    [{"folder_id": "a/b"}, {"sheet": {"spreadsheet_id": "S", "tab": ""}}, {"unknown": 1}],
)
def test_a_bad_section_is_refused(change: dict[str, Any]) -> None:
    """R-U2: a missing, unknown or path-like value fails at startup."""
    with pytest.raises(ValueError, match="validation error"):
        ReceiptSettings.from_erp(_erp({**_SECTION, **change}))


def test_the_module_needs_its_drive_and_sheets() -> None:
    """R-U2: without the seams the module cannot start."""
    with pytest.raises(ValueError, match="Drive"):
        api.build(_erp(_SECTION), None, None)  # type: ignore[arg-type]  # build ignores the roles
