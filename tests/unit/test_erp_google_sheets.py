"""R-G2, R-G15 to R-G18: the ERP's Sheets adapter, on a mock transport."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from decimal import Decimal
from typing import Any

import httpx
import pytest

from invoicebot.erp_google.sheets import MAX_PDF_BYTES, GoogleSheetRows
from invoicebot.kernel.storage import StorageRefused, StorageUnavailable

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


@pytest.mark.parametrize("title", ["Copia", "COPIA"])
async def test_hide_row_sends_one_hidden_row_request(title: str) -> None:
    """R-G16: the row is hidden by its zero-based index, in the tab of that name whatever its case."""
    sheet = _Sheet(json.dumps({"sheets": [{"properties": {"title": title, "sheetId": 4}}]}))

    await sheet.rows.hide_row("s", "Copia", 9)

    ((method, body),) = sheet.changes
    update = body["requests"][0]["updateDimensionProperties"]
    assert (method, len(body["requests"])) == ("POST", 1)
    assert update["range"] == {"sheetId": 4, "dimension": "ROWS", "startIndex": 8, "endIndex": 9}
    assert update["properties"] == {"hiddenByUser": True}


_ONE_TAB = '{"sheets": [{"properties": {"title": "2026", "sheetId": 4}}]}'
_INSERTED: list[Any] = ["BCP-S", "29/10/2026", "=1+1", None, Decimal("115.80")]


async def test_insert_row_sends_the_insert_and_its_cells_in_one_request() -> None:
    """R-G15: one batchUpdate inserts the row and writes it, so both happen or neither."""
    sheet = _Sheet(_ONE_TAB)

    await sheet.rows.insert_row("s", "2026", 9, _INSERTED)

    ((method, body),) = sheet.changes
    insert, update = body["requests"]
    assert method == "POST"
    assert insert == {
        "insertDimension": {
            "range": {"sheetId": 4, "dimension": "ROWS", "startIndex": 8, "endIndex": 9},
            "inheritFromBefore": True,
        }
    }
    cells = update["updateCells"]
    assert cells["start"] == {"sheetId": 4, "rowIndex": 8, "columnIndex": 0}
    assert cells["fields"] == "userEnteredValue"
    assert cells["rows"] == [
        {
            "values": [
                {"userEnteredValue": {"stringValue": "BCP-S"}},
                {"userEnteredValue": {"stringValue": "29/10/2026"}},
                {"userEnteredValue": {"stringValue": "=1+1"}},
                {},
                {"userEnteredValue": {"numberValue": 115.8}},
            ]
        }
    ]


async def test_insert_row_is_sent_once_when_the_service_is_unavailable() -> None:
    """R-G15: a failed insert is never retried here; the caller reads the row before it calls again."""
    posts = 0

    def respond(request: httpx.Request) -> httpx.Response:
        nonlocal posts
        if request.method == "GET":
            return httpx.Response(200, text=_ONE_TAB)
        posts += 1
        return httpx.Response(503, json={})

    http = httpx.AsyncClient(transport=httpx.MockTransport(respond))
    sheet = GoogleSheetRows(http, _Tokens(), account="synthetic-google")

    with pytest.raises(StorageUnavailable):
        await sheet.insert_row("s", "2026", 9, _INSERTED)
    assert posts == 1


async def test_insert_row_in_a_tab_the_spreadsheet_lacks_sends_nothing() -> None:
    """R-G15: with no tab of that name nothing is inserted."""
    sheet = _Sheet(_ONE_TAB)

    with pytest.raises(StorageRefused):
        await sheet.rows.insert_row("s", "2025", 9, _INSERTED)
    assert sheet.changes == []


async def test_insert_row_finds_a_tab_whose_title_differs_only_in_case() -> None:
    """R-G15: the tab is found ignoring case, as the reads and writes of the same book find it."""
    sheet = _Sheet('{"sheets": [{"properties": {"title": "MOVIMIENTOS", "sheetId": 4}}]}')

    await sheet.rows.insert_row("s", "Movimientos", 9, _INSERTED)

    ((_, body),) = sheet.changes
    assert body["requests"][0]["insertDimension"]["range"]["sheetId"] == 4


async def test_insert_row_refuses_the_first_row_before_any_request() -> None:
    """R-G15: the new row takes the format of the row above it, and row 1 has none."""
    sheet = _Sheet(_ONE_TAB)

    with pytest.raises(ValueError, match="under another row"):
        await sheet.rows.insert_row("s", "2026", 1, _INSERTED)
    assert (sheet.reads, sheet.changes) == ([], [])


async def test_an_unavailable_service_raises_the_ports_error() -> None:
    """R-G9: a 503 is worth a retry."""
    sheet = _Sheet(status=503)

    with pytest.raises(StorageUnavailable):
        await sheet.rows.read("s", "2026", 7, None, "A", "C")


@pytest.mark.parametrize(("title", "rows", "added"), [("Libro", 6, 1), ("LIBRO", 6, 1), ("Libro", 7, 0)])
async def test_a_write_past_the_grid_adds_the_missing_rows(title: str, rows: int, added: int) -> None:
    """R-G15: a full tab grows, whatever the case of its title; any other refusal is still a refusal."""
    posted: list[dict[str, Any]] = []
    puts = 0

    def respond(request: httpx.Request) -> httpx.Response:
        nonlocal puts
        if request.method == "GET":
            grid = {"sheetId": 3, "title": title, "gridProperties": {"rowCount": rows}}
            return httpx.Response(200, json={"sheets": [{"properties": grid}]})
        if request.method == "POST":
            posted.append(json.loads(request.content))
            return httpx.Response(200, json={})
        puts += 1
        return httpx.Response(200 if posted else 400, json={})

    http = httpx.AsyncClient(transport=httpx.MockTransport(respond))
    sheet = GoogleSheetRows(http, _Tokens(), account="synthetic-google")

    if added:
        await sheet.write("s", "Libro", 7, "A", ["x"])
        grown = {"sheetId": 3, "dimension": "ROWS", "length": added}
        assert posted == [{"requests": [{"appendDimension": grown}]}]
        assert puts == 2
    else:
        with pytest.raises(StorageUnavailable):
            await sheet.write("s", "Libro", 7, "A", ["x"])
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


_PROPERTIES = {"sheets": [{"properties": {"title": "Cliente", "sheetId": 7}}]}


def _exporting(answers: list[httpx.Response]) -> tuple[GoogleSheetRows, list[httpx.Request]]:
    """A client whose tab lookup finds ``Cliente`` and whose downloads answer in order."""
    downloads: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.host == "sheets.googleapis.com":
            return httpx.Response(200, json=_PROPERTIES)
        downloads.append(request)
        return answers.pop(0)

    http = httpx.AsyncClient(transport=httpx.MockTransport(respond))
    return GoogleSheetRows(http, _Tokens(), account="synthetic-google"), downloads


def _redirect(location: str) -> httpx.Response:
    return httpx.Response(307, headers={"location": location})


async def test_export_tab_pdf_asks_for_the_tab_and_keeps_the_token_on_google_docs() -> None:
    """R-Q13: the tab's gid is exported, whatever its title's case; the signed download gets no token."""
    rows, downloads = _exporting(
        [
            _redirect("https://doc-00-sheets.googleusercontent.com/export/signed"),
            httpx.Response(200, content=b"%PDF-1.4 synthetic"),
        ]
    )

    assert await rows.export_tab_pdf("synthetic-sheet", "CLIENTE") == b"%PDF-1.4 synthetic"

    first, second = downloads
    assert (first.method, first.url.path) == ("GET", "/spreadsheets/d/synthetic-sheet/export")
    assert dict(first.url.params) == {"format": "pdf", "gid": "7"}
    assert "authorization" in first.headers
    assert "authorization" not in second.headers


@pytest.mark.parametrize(
    "location",
    [
        "https://accounts.google.com/signin",
        "http://doc-00-sheets.googleusercontent.com/export",
        "https://googleusercontent.com.example.org/export",
        "https://example.org/export",
    ],
)
async def test_export_tab_pdf_refuses_a_redirect_elsewhere(location: str) -> None:
    """R-Q13: only Google's two hosts, over HTTPS."""
    rows, downloads = _exporting([_redirect(location)])

    with pytest.raises(StorageRefused):
        await rows.export_tab_pdf("synthetic-sheet", "Cliente")

    assert len(downloads) == 1


async def test_export_tab_pdf_over_the_cap_is_refused_before_it_is_read_whole() -> None:
    """R-Q13: the read stops at the first chunk over the cap."""
    read: list[int] = []

    async def chunks() -> AsyncIterator[bytes]:
        for number in range(100):
            read.append(number)
            yield b"%PDF-" + b"x" * (MAX_PDF_BYTES // 2)

    rows, _ = _exporting([httpx.Response(200, content=chunks())])

    with pytest.raises(StorageRefused):
        await rows.export_tab_pdf("synthetic-sheet", "Cliente")

    assert len(read) < 5


@pytest.mark.parametrize(
    ("answer", "error"),
    [
        (httpx.Response(200, headers={"content-length": str(MAX_PDF_BYTES + 1)}), StorageRefused),
        (httpx.Response(200, content=b"<html>sign in</html>"), StorageRefused),
        (httpx.Response(404), StorageRefused),
        (httpx.Response(503), StorageUnavailable),
    ],
    ids=["declared too large", "not a PDF", "404", "503"],
)
async def test_export_tab_pdf_maps_a_failure(answer: httpx.Response, error: type[Exception]) -> None:
    """R-Q13, R-G9: a bad answer is one of the two storage errors."""
    rows, _ = _exporting([answer])

    with pytest.raises(error) as raised:
        await rows.export_tab_pdf("synthetic-sheet", "Cliente")

    assert type(raised.value) is error


async def test_read_named_keeps_decimals() -> None:
    """R-Q13: a named range reads like any other range."""
    sheet = _Sheet('{"values": [["valve", 12.50]]}')

    assert await sheet.rows.read_named("s", "lines") == [["valve", Decimal("12.50")]]
    assert sheet.reads[0].url.path.endswith("/s/values/lines")


async def test_write_named_blanks_what_the_range_held_beyond_the_rows() -> None:
    """R-Q13: one line fewer leaves no old line behind."""
    sheet = _Sheet('{"values": [["a", 1], ["b", 2]]}')

    await sheet.rows.write_named("s", "lines", [["c", Decimal("3")]])

    assert sheet.changes == [("PUT", {"values": [["c", 3.0], ["", ""]]})]


@pytest.mark.parametrize(("status", "error"), [(404, StorageRefused), (503, StorageUnavailable)])
@pytest.mark.parametrize("method", ["read_named", "write_named"])
async def test_named_range_calls_map_a_failure(method: str, status: int, error: type[Exception]) -> None:
    """R-Q13, R-G9: the same two errors as the other methods."""
    sheet = _Sheet(status=status)

    with pytest.raises(error) as raised:
        if method == "read_named":
            await sheet.rows.read_named("s", "lines")
        else:
            await sheet.rows.write_named("s", "lines", [["c"]])

    assert type(raised.value) is error


async def test_add_tab_sends_one_add_sheet_request() -> None:
    """R-G37: a missing tab is added with one ``addSheet``."""
    sheet = _Sheet()

    await sheet.rows.add_tab("s", "Todos")

    assert sheet.changes == [("POST", {"requests": [{"addSheet": {"properties": {"title": "Todos"}}}]})]


async def test_add_tab_refused_raises_the_ports_error() -> None:
    """R-G37: a refusal is not reported as done."""
    sheet = _Sheet(status=400)

    with pytest.raises(StorageRefused):
        await sheet.rows.add_tab("s", "Todos")
