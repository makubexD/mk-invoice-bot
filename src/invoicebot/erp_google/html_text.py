"""The readable lines of a mail's HTML, with a table row kept on one line (R-E34).

The HTML is untrusted: nothing is fetched or run, only text is kept.
"""

from __future__ import annotations

from html.parser import HTMLParser
from typing import override

_SKIPPED = frozenset({"script", "style", "title"})
_BREAKS = frozenset({"br", "div", "p", "li", "ul", "ol", "h1", "h2", "h3", "h4", "h5", "h6", "hr"})
_CELLS = frozenset({"td", "th"})
_ROWS = frozenset({"tr", "table", "thead", "tbody", "tfoot"})
#: What marks a quoted older message, as a plain-text reply does.
_QUOTE = "> "


class _Lines(HTMLParser):
    """Collects lines; the cells of the row being read are held until the row ends."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.lines: list[str] = []
        self._text: list[str] = []
        self._cells: list[list[str]] = []
        self._skipping = 0
        self._quoted = 0

    @override
    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in _SKIPPED:
            self._skipping += 1
        elif tag == "blockquote":
            self.end_row()
            self._quoted += 1
        else:
            self._boundary(tag)

    @override
    def handle_endtag(self, tag: str) -> None:
        if tag in _SKIPPED:
            self._skipping = max(0, self._skipping - 1)
        elif tag == "blockquote":
            self.end_row()
            self._quoted = max(0, self._quoted - 1)
        else:
            self._boundary(tag)

    @override
    def handle_data(self, data: str) -> None:
        if not self._skipping:
            # A line break in the source is only space.
            self._text.append(data.replace("\r", " ").replace("\n", " "))

    def end_row(self) -> None:
        """Write the row: one line when every cell is one, else each cell's lines."""
        self._end_cell()
        cells, self._cells = self._cells, []
        if all(len(cell) == 1 for cell in cells) and len(cells) > 1:
            *labels, last = (cell[0] for cell in cells)
            cells = [[": ".join([*(label.rstrip(" :") for label in labels), last])]]
        prefix = _QUOTE if self._quoted else ""
        self.lines += [prefix + line for cell in cells for line in cell]

    def _boundary(self, tag: str) -> None:
        if tag in _ROWS:
            self.end_row()
        elif tag in _CELLS:
            self._end_cell()
        elif tag in _BREAKS:
            self._text.append("\n")

    def _end_cell(self) -> None:
        text, self._text = "".join(self._text), []
        if lines := [" ".join(line.split()) for line in text.split("\n") if line.strip()]:
            self._cells.append(lines)


def lines_of(html: str) -> list[str]:
    """Return the text of ``html`` as lines, without blank ones.

    Quoted blocks start with ``> ``. Markup the parser gives up on ends the text there.
    """
    parser = _Lines()
    try:
        parser.feed(html)
        parser.close()
    except (AssertionError, RecursionError, ValueError):
        # The parser's own failures on broken markup: what was read so far is kept.
        pass
    parser.end_row()
    return parser.lines
