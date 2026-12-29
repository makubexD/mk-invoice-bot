"""The Sheets sink: one invoice as one row, keyed by its natural key (R-6.2, R-6.3, D130).

One job: render the configured columns and upsert the row whose first cell is the key.
The spreadsheet is a port; nothing here talks to HTTP.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from invoicebot.config.models import GoogleSheetsSink
from invoicebot.sinks.base import RowSheet
from invoicebot.sinks.expr import render

#: The flat value every sink returns for the later sinks and the completion message (D131).
LINK_ROW = "link_row"


async def upsert_row(
    sink: GoogleSheetsSink,
    sheets: RowSheet,
    key: str,
    values: Mapping[str, object],
) -> dict[str, str]:
    """Write the invoice as one row and return its link (R-6.2, R-6.3, D131).

    Column A is the key (D130); the other cells are the configured columns in
    config order. A key already in the tab's first column updates its row instead
    of appending a second one, so a retried delivery is safe.
    """
    row = [key, *(render(expression, values) for expression in sink.columns.values())]
    known_row = (await sheets.keys(sink.spreadsheet_id, sink.tab)).get(key)
    if known_row is None:
        row_number = await sheets.append(sink.spreadsheet_id, sink.tab, row)
    else:
        await sheets.update(sink.spreadsheet_id, sink.tab, known_row, row)
        row_number = known_row
    link = await sheets.row_link(sink.spreadsheet_id, sink.tab, row_number)
    return {LINK_ROW: link}


async def amend_row(
    sink: GoogleSheetsSink,
    sheets: RowSheet,
    key: str,
    values: Mapping[str, object],
    names: Sequence[str],
) -> bool:
    """Rewrite only the cells that show one of ``names`` in the row of ``key`` and say whether it did (D264).

    Every other cell keeps what the sheet holds, so the links to the files and any amount an
    XML gave are left alone. A key with no row is never appended: it returns False.
    """
    known_row = (await sheets.keys(sink.spreadsheet_id, sink.tab)).get(key)
    if known_row is None:
        return False
    row = await sheets.read_row(sink.spreadsheet_id, sink.tab, known_row)
    row.extend([""] * (len(sink.columns) + 1 - len(row)))
    for index, expression in enumerate(sink.columns.values(), start=1):
        if any(f"{{{name}" in expression for name in names):
            row[index] = render(expression, values)
    await sheets.update(sink.spreadsheet_id, sink.tab, known_row, row)
    return True
