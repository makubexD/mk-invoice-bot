"""Spreadsheet cells for the ERP modules, over the Sheets API (R-G2, R-G15 to R-G18).

Values are read unformatted and written raw, so a number stays a number and no text becomes a formula.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from decimal import Decimal
from string import ascii_letters
from typing import Any, cast
from urllib.parse import quote

import httpx

from invoicebot.erp_google import TIMEOUT_S, storage_errors
from invoicebot.kernel.storage import Cell
from invoicebot.sinks.base import TokenSource
from invoicebot.sinks.google_api import (
    GoogleError,
    GoogleTransient,
    auth_headers,
    json_object,
    raise_google_error,
)
from invoicebot.sinks.google_sheets import RAW, SHEETS_URL, a1_range, sheet_id_of, tab_titles

#: Numbers as numbers; a real date cell still comes back as the text the sheet shows.
_READ_PARAMS = {"valueRenderOption": "UNFORMATTED_VALUE", "dateTimeRenderOption": "FORMATTED_STRING"}


def _whole_tab(tab: str) -> str:
    """The A1 range that means every cell of ``tab``."""
    return a1_range(tab, "A1").removesuffix("!A1")


def _values_url(spreadsheet_id: str, cells: str) -> str:
    return f"{SHEETS_URL}/{spreadsheet_id}/values/{quote(cells, safe='')}"


def _cell(raw: object) -> Cell:
    if isinstance(raw, bool):
        return "TRUE" if raw else "FALSE"
    if isinstance(raw, Decimal):
        return raw
    if not isinstance(raw, str):
        raise GoogleError()
    return raw or None


def _rows(response: httpx.Response) -> list[list[Cell]]:
    """Return the rows of a ``values`` answer, with every JSON number as a ``Decimal``."""
    try:
        body: object = response.json(parse_float=Decimal, parse_int=Decimal)
    except ValueError as err:
        raise GoogleError() from err
    values = body.get("values", []) if isinstance(body, dict) else None
    if not isinstance(values, list) or not all(isinstance(row, list) for row in values):
        raise GoogleError()
    return [[_cell(raw) for raw in row] for row in values]


def _sent(value: Cell) -> str | float:
    """Return a cell as JSON takes it; an empty string clears, where a null would leave the old value."""
    if value is None:
        return ""
    return float(value) if isinstance(value, Decimal) else value


def _row_count(found: Mapping[str, object], sheet_id: int) -> int:
    """Return how many rows the grid of ``sheet_id`` has, from a ``sheets.properties`` answer."""
    try:
        sheets = cast("list[dict[str, dict[str, Any]]]", found["sheets"])
        grids = {s["properties"]["sheetId"]: s["properties"]["gridProperties"] for s in sheets}
        return int(grids[sheet_id]["rowCount"])
    except (KeyError, TypeError, ValueError) as err:
        raise GoogleError() from err


def _column_count(first_col: str, last_col: str) -> int:
    def index(letters: str) -> int:
        number = 0
        for letter in letters.upper():
            number = number * 26 + ord(letter) - ord("A") + 1
        return number

    return index(last_col) - index(first_col) + 1


class GoogleSheetRows:
    """One Google account's spreadsheets as the ``SheetValues`` port."""

    def __init__(self, http: httpx.AsyncClient, tokens: TokenSource, *, account: str) -> None:
        self._http = http
        self._tokens = tokens
        self._account = account

    async def tabs(self, spreadsheet_id: str) -> list[str]:
        """Return the title of every tab, in the spreadsheet's order."""
        async with storage_errors():
            found = await self._send(
                "GET", f"{SHEETS_URL}/{spreadsheet_id}", params={"fields": "sheets.properties"}
            )
            return tab_titles(json_object(found))

    async def is_empty(self, spreadsheet_id: str, tab: str) -> bool:
        """Return whether no cell of the whole tab holds a value or a formula."""
        async with storage_errors():
            response = await self._send(
                "GET",
                _values_url(spreadsheet_id, _whole_tab(tab)),
                params={"valueRenderOption": "FORMULA"},
            )
            rows = json_object(response).get("values", [])
            if not isinstance(rows, list) or not all(isinstance(row, list) for row in rows):
                raise GoogleError()
        return all(cell in (None, "") for row in rows for cell in row)

    async def read(
        self,
        spreadsheet_id: str,
        tab: str,
        first_row: int,
        last_row: int | None,
        first_col: str,
        last_col: str,
    ) -> list[list[Cell]]:
        """Return one list per row from ``first_row``, each padded with ``None`` to the column count."""
        end = "" if last_row is None else str(last_row)
        cells = a1_range(tab, f"{first_col}{first_row}:{last_col}{end}")
        async with storage_errors():
            response = await self._send("GET", _values_url(spreadsheet_id, cells), params=_READ_PARAMS)
            rows = _rows(response)
        if last_row is not None:
            # Google drops the empty rows at the end of a range.
            rows += [[] for _ in range(last_row - first_row + 1 - len(rows))]
        width = _column_count(first_col, last_col)
        return [row + [None] * (width - len(row)) for row in rows]

    async def write(
        self, spreadsheet_id: str, tab: str, row: int, first_col: str, values: Sequence[Cell]
    ) -> None:
        """Write ``values`` raw from ``first_col``."""
        async with storage_errors():
            await self._update(spreadsheet_id, tab, f"{first_col}{row}", [values])

    async def replace_tab(self, spreadsheet_id: str, tab: str, rows: Sequence[Sequence[Cell]]) -> None:
        """Write ``rows`` from A1 and blank whatever the tab held beyond them, in one write."""
        async with storage_errors():
            url = _values_url(spreadsheet_id, _whole_tab(tab))
            response = await self._send("GET", url, params=_READ_PARAMS)
            old = _rows(response)
            width = max((len(row) for row in (*old, *rows)), default=0)
            padded = [[*row, *[None] * (width - len(row))] for row in rows]
            padded += [[None] * width for _ in range(len(old) - len(rows))]
            if padded:
                await self._update(spreadsheet_id, tab, "A1", padded)

    async def hide_row(self, spreadsheet_id: str, tab: str, row: int) -> None:
        """Hide the row numbered ``row``; its values stay."""
        async with storage_errors():
            found = await self._send(
                "GET", f"{SHEETS_URL}/{spreadsheet_id}", params={"fields": "sheets.properties"}
            )
            dimension = {
                "sheetId": sheet_id_of(json_object(found), tab),
                "dimension": "ROWS",
                "startIndex": row - 1,
                "endIndex": row,
            }
            update = {"range": dimension, "properties": {"hiddenByUser": True}, "fields": "hiddenByUser"}
            await self._send(
                "POST",
                f"{SHEETS_URL}/{spreadsheet_id}:batchUpdate",
                body={"requests": [{"updateDimensionProperties": update}]},
            )

    async def _update(
        self, spreadsheet_id: str, tab: str, start: str, rows: Sequence[Sequence[Cell]]
    ) -> None:
        """Write ``rows`` from the cell ``start``, adding rows to a tab that is too short for them."""
        cells = a1_range(tab, start)
        last_row = int(start.lstrip(ascii_letters)) + len(rows) - 1
        try:
            await self._put(spreadsheet_id, cells, rows)
        except GoogleTransient:
            raise
        except GoogleError:
            if not await self._grow(spreadsheet_id, tab, last_row):
                raise
            await self._put(spreadsheet_id, cells, rows)

    async def _grow(self, spreadsheet_id: str, tab: str, last_row: int) -> bool:
        """Add the rows the tab lacks to reach ``last_row``; False when it lacks none."""
        found = json_object(
            await self._send("GET", f"{SHEETS_URL}/{spreadsheet_id}", params={"fields": "sheets.properties"})
        )
        sheet_id = sheet_id_of(found, tab)
        missing = last_row - _row_count(found, sheet_id)
        if missing <= 0:
            return False
        request = {"sheetId": sheet_id, "dimension": "ROWS", "length": missing}
        await self._send(
            "POST",
            f"{SHEETS_URL}/{spreadsheet_id}:batchUpdate",
            body={"requests": [{"appendDimension": request}]},
        )
        return True

    async def _put(self, spreadsheet_id: str, cells: str, rows: Sequence[Sequence[Cell]]) -> None:
        await self._send(
            "PUT",
            _values_url(spreadsheet_id, cells),
            params={"valueInputOption": RAW},
            body={"values": [[_sent(value) for value in row] for row in rows]},
        )

    async def _send(
        self,
        method: str,
        url: str,
        *,
        params: dict[str, str] | None = None,
        body: dict[str, object] | None = None,
    ) -> httpx.Response:
        response = await self._http.request(
            method,
            url,
            params=params,
            json=body,
            headers=auth_headers(await self._tokens.token()),
            timeout=TIMEOUT_S,
        )
        raise_google_error(response, self._account)
        return response
