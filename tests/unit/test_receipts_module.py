"""The receipts module: its settings and their checks."""

import logging
from collections.abc import Sequence
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, cast

import pytest

from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.setting_store import StoredSetting
from invoicebot.kernel.storage import StorageRefused, StorageUnavailable
from invoicebot.modules.receipts import api
from invoicebot.modules.receipts.settings import HEADER, ReceiptSettings

NOW = datetime(2026, 12, 7, tzinfo=UTC)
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


class _Sheets:
    """The two calls the header task makes; ``failures`` are raised first, one per read."""

    def __init__(self, *, empty: bool = True, failures: Sequence[Exception] = ()) -> None:
        self.empty = empty
        self.failures = list(failures)
        self.reads: list[str] = []
        self.writes: list[tuple[str, int, str, tuple[object, ...]]] = []

    async def is_empty(self, spreadsheet_id: str, tab: str) -> bool:
        self.reads.append(tab)
        if self.failures:
            raise self.failures.pop(0)
        return self.empty

    async def tabs(self, spreadsheet_id: str) -> list[str]:
        return []

    async def write(
        self, spreadsheet_id: str, tab: str, row: int, first_col: str, values: Sequence[object]
    ) -> None:
        self.writes.append((tab, row, first_col, tuple(values)))


def _module(sheets: _Sheets) -> Any:
    deps: Any = type("Deps", (), {"receipt_folders": _Folders(), "receipt_sheets": sheets})()
    return api.build(_erp(_SECTION), None, deps)  # type: ignore[arg-type]  # build ignores the roles


class _Folders:
    async def look(self, folder_id: str) -> None:
        return None


async def _tick(module: Any) -> None:
    [task] = module.periodic
    await task.run(None)


async def test_an_empty_tab_gets_the_header_once() -> None:
    """R-U2: one write from A1, and the tab is not read again."""
    sheets = _Sheets()
    module = _module(sheets)

    await _tick(module)
    await _tick(module)

    assert sheets.writes == [("Recibos", 1, "A", HEADER)]
    assert sheets.reads == ["Recibos"]


async def test_a_tab_with_data_is_left_as_it_is() -> None:
    """R-U2: the bot never writes over what the tab holds."""
    sheets = _Sheets(empty=False)

    await _tick(_module(sheets))

    assert sheets.writes == []


async def test_a_new_target_is_checked_and_written() -> None:
    """R-U2: a tab picked later in "Ajustes" gets its header too."""
    sheets = _Sheets()
    module = _module(sheets)
    await _tick(module)
    sheet = {**_SECTION["sheet"], "tab": "Nuevos"}
    module.settings.put("receipts.sheet", StoredSetting("receipts.sheet", sheet, "p-owner", NOW))

    await _tick(module)

    assert [write[0] for write in sheets.writes] == ["Recibos", "Nuevos"]


@pytest.mark.parametrize("error", [StorageUnavailable(), StorageRefused()], ids=["unavailable", "refused"])
async def test_a_google_failure_warns_once_and_tries_again(
    error: Exception, caplog: pytest.LogCaptureFixture
) -> None:
    """R-U2: the tab stays unsettled, and the warning names no id."""
    sheets = _Sheets(failures=[error])
    module = _module(sheets)

    with caplog.at_level(logging.WARNING):
        await _tick(module)
        assert sheets.writes == []
        await _tick(module)

    assert [write[0] for write in sheets.writes] == ["Recibos"]
    [record] = caplog.records
    assert _SECTION["sheet"]["spreadsheet_id"] not in record.getMessage()


async def test_the_header_check_before_filing_raises_while_google_does_not_answer() -> None:
    """R-U2 no row is filed on a tab that could not be looked at; the timer only logs it."""

    class _Down:
        async def is_empty(self, spreadsheet_id: str, tab: str) -> bool:
            raise StorageUnavailable("down")

    sheet = SimpleNamespace(spreadsheet_id="s", tab="t")
    live = SimpleNamespace(current=SimpleNamespace(sheet=sheet))
    header = api._HeaderWriter(cast(Any, live), cast(Any, _Down()))

    await header.tick(cast(Any, None))
    with pytest.raises(StorageUnavailable):
        await header.check()


async def test_the_header_check_before_filing_lets_a_refusal_through() -> None:
    """R-U2 a refusal no retry fixes is left to the delivery, which records why."""

    class _Refusing:
        looks = 0

        async def is_empty(self, spreadsheet_id: str, tab: str) -> bool:
            self.looks += 1
            raise StorageRefused("no tab")

    sheet = SimpleNamespace(spreadsheet_id="s", tab="t")
    live = SimpleNamespace(current=SimpleNamespace(sheet=sheet))
    sheets = _Refusing()
    header = api._HeaderWriter(cast(Any, live), cast(Any, sheets))

    await header.check()
    await header.check()

    assert sheets.looks == 2
