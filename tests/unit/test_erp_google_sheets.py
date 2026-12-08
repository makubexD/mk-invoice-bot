"""R-G2, R-G15 to R-G18: the ERP's Sheets adapter, on a mock transport."""

from __future__ import annotations

import json
from decimal import Decimal
from typing import Any

import httpx
import pytest

from invoicebot.erp_google.sheets import GoogleSheetRows
from invoicebot.kernel.storage import StorageUnavailable

pytestmark = pytest.mark.asyncio


class _Tokens:
    async def token(self) -> str:
        return "synthetic-token"


class _Sheet:
    """Answers every GET with one body and keeps the requests that change something."""

    def __init__(self, body: str = "{}", status: int = 200) -> None:
        self.body = body
        self.status = status
        self.reads: list[httpx.Request] = []
        self.changes: list[tuple[str, dict[str, Any]]] = []
        http = httpx.AsyncClient(transport=httpx.MockTransport(self._respond))
        self.rows = GoogleSheetRows(http, _Tokens(), account="synthetic-google")

    def _respond(self, request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            self.reads.append(request)
            return httpx.Response(self.status, text=self.body)
        self.changes.append((request.method, json.loads(request.content)))
        return httpx.Response(self.status, json={})


async def test_read_keeps_decimals_and_text_and_pads_short_rows() -> None:
    """R-G17: ``12.50`` is that Decimal, a text date stays text, a missing cell is None."""
    sheet = _Sheet('{"values": [["14/11/2026", 12.50, ""], ["x"]]}')

    rows = await sheet.rows.read("s", "2026", 7, 9, "A", "C")

    assert rows == [["14/11/2026", Decimal("12.50"), None], ["x", None, None], [None, None, None]]
    assert str(rows[0][1]) == "12.50"
    assert sheet.reads[0].url.params["valueRenderOption"] == "UNFORMATTED_VALUE"


async def test_write_sends_a_number_and_keeps_a_formula_as_text() -> None:
    """R-G15: written RAW, so ``=1+1`` is never computed; None empties the cell."""
    sheet = _Sheet()

    await sheet.rows.write("s", "2026", 7, "B", [Decimal("12.50"), "=1+1", None])

    assert sheet.changes == [("PUT", {"values": [[12.5, "=1+1", ""]]})]


async def test_replace_tab_with_fewer_rows_blanks_the_rest() -> None:
    """R-G18: one write holds the new rows and empties what was below and beside them."""
    sheet = _Sheet('{"values": [["a", "b"], ["c", "d"], ["e"]]}')

    await sheet.rows.replace_tab("s", "2026", [["new"]])

    assert sheet.changes == [("PUT", {"values": [["new", ""], ["", ""], ["", ""]]})]


async def test_hide_row_sends_one_hidden_row_request() -> None:
    """R-G16: the row is hidden by its zero-based index; nothing else changes."""
    sheet = _Sheet('{"sheets": [{"properties": {"title": "2026", "sheetId": 4}}]}')

    await sheet.rows.hide_row("s", "2026", 9)

    ((method, body),) = sheet.changes
    update = body["requests"][0]["updateDimensionProperties"]
    assert (method, len(body["requests"])) == ("POST", 1)
    assert update["range"] == {"sheetId": 4, "dimension": "ROWS", "startIndex": 8, "endIndex": 9}
    assert update["properties"] == {"hiddenByUser": True}


async def test_an_unavailable_service_raises_the_ports_error() -> None:
    """R-G9: a 503 is worth a retry."""
    sheet = _Sheet(status=503)

    with pytest.raises(StorageUnavailable):
        await sheet.rows.read("s", "2026", 7, None, "A", "C")


@pytest.mark.parametrize(("rows", "added"), [(6, 1), (7, 0)])
async def test_a_write_past_the_grid_adds_the_missing_rows(rows: int, added: int) -> None:
    """R-G15: a full tab grows; a refusal for any other reason is still a refusal."""
    posted: list[dict[str, Any]] = []
    puts = 0

    def respond(request: httpx.Request) -> httpx.Response:
        nonlocal puts
        if request.method == "GET":
            grid = {"sheetId": 3, "title": "2026", "gridProperties": {"rowCount": rows}}
            return httpx.Response(200, json={"sheets": [{"properties": grid}]})
        if request.method == "POST":
            posted.append(json.loads(request.content))
            return httpx.Response(200, json={})
        puts += 1
        return httpx.Response(200 if posted else 400, json={})

    http = httpx.AsyncClient(transport=httpx.MockTransport(respond))
    sheet = GoogleSheetRows(http, _Tokens(), account="synthetic-google")

    if added:
        await sheet.write("s", "2026", 7, "A", ["x"])
        grown = {"sheetId": 3, "dimension": "ROWS", "length": added}
        assert posted == [{"requests": [{"appendDimension": grown}]}]
        assert puts == 2
    else:
        with pytest.raises(StorageUnavailable):
            await sheet.write("s", "2026", 7, "A", ["x"])
        assert posted == []


async def test_tabs_lists_the_titles_in_order() -> None:
    """R-A20: the tab picked in /admin is one the spreadsheet has."""
    sheet = _Sheet('{"sheets": [{"properties": {"title": "2027"}}, {"properties": {"title": "Copia"}}]}')

    assert await sheet.rows.tabs("synthetic-sheet") == ["2027", "Copia"]


@pytest.mark.parametrize(
    ("body", "empty"),
    [
        ("{}", True),
        ('{"values": [[], ["", ""]]}', True),
        ('{"values": [[], ["", "", "x"]]}', False),
        ('{"values": [["=NOW()"]]}', False),
        ('{"values": [[0]]}', False),
        ('{"values": [[false]]}', False),
    ],
    ids=["no values", "blank cells", "a value", "a formula", "a zero", "an unticked box"],
)
async def test_is_empty_reads_the_whole_tab_and_writes_nothing(body: str, empty: bool) -> None:
    """R-A20: the copy replaces the whole tab, so any cell counts."""
    sheet = _Sheet(body)

    assert await sheet.rows.is_empty("s", "2026") is empty
    assert sheet.reads[0].url.path.endswith("/values/'2026'")
    assert sheet.reads[0].url.params["valueRenderOption"] == "FORMULA"
    assert sheet.changes == []


async def test_is_empty_refuses_an_answer_that_is_no_grid() -> None:
    """R-A20: an unreadable tab is never taken for an empty one."""
    with pytest.raises(StorageUnavailable):
        await _Sheet('{"values": "x"}').rows.is_empty("s", "2026")
