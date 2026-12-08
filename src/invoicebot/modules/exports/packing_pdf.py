"""Draws the packing list's page (R-E38). Pure and synchronous: a caller on the loop uses a thread.

Positions are points from the top left of a letter page. Every word comes from the ``PackingList``.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from functools import cache
from io import BytesIO
from itertools import pairwise
from pathlib import Path

from reportlab.lib.utils import ImageReader, simpleSplit
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas

from invoicebot.kernel.amounts import plain
from invoicebot.modules.exports.packing_data import Line, PackingList

FONT_DIRS: tuple[Path, ...] = (Path("/usr/share/fonts"), Path.home() / ".local/share/fonts")
_TEXT, _BOLD, _SANS, _TITLE, _SERIF = "pl-text", "pl-bold", "pl-sans", "pl-title", "pl-serif"
#: Each font's file and how far below the baseline its box ends, as a share of its size.
_FONTS: Mapping[str, tuple[str, float]] = {
    _TEXT: ("Carlito-Regular.ttf", 0.25),
    _BOLD: ("Carlito-Bold.ttf", 0.25),
    _SANS: ("LiberationSans-Regular.ttf", 0.21),
    _TITLE: ("LiberationSans-Bold.ttf", 0.21),
    _SERIF: ("LiberationSerif-Regular.ttf", 0.216),
}

_WIDTH, _HEIGHT = 612.0, 792.0
_SMALL, _MEDIUM, _LARGE = 8.04, 9.96, 11.04
#: Text too wide for its place shrinks, down to this.
_SMALLEST = 4.0
_BLACK, _BLUE, _TEAL = (0.0, 0.0, 0.0), (0.0, 0.0, 1.0), (0.32, 0.6, 0.56)
_LEFT, _MIDDLE, _RIGHT = 40.6, 354.1, 558.9
_COLUMNS = (_LEFT, 78.0, _MIDDLE, 407.4, 454.4, 505.9, _RIGHT)
#: The right edges of the four weight columns.
_WEIGHTS = (402.2, 449.4, 501.2, 554.3)
#: The lines one page takes with the parties above them and the closing block below.
_ONE_PAGE = 11


@dataclass(frozen=True, slots=True)
class Images:
    """The company's images; a missing one leaves its place blank (R-E39)."""

    logo: bytes | None = None
    #: The page's background art, fitted to the page from its bottom edge.
    header: bytes | None = None
    signature: bytes | None = None


class FontMissing(RuntimeError):
    """A font file of the page is not installed."""


@cache
def _register(directories: tuple[Path, ...]) -> None:
    for font, (file_name, _) in _FONTS.items():
        found = next((path for root in directories for path in root.rglob(file_name)), None)
        if found is None:
            raise FontMissing(f"font file {file_name} is not installed")
        pdfmetrics.registerFont(TTFont(font, str(found)))


def _kilos(value: Decimal) -> str:
    return f"{value.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP):,}"


def _width(text: str, font: str, size: float) -> float:
    return float(pdfmetrics.stringWidth(text, font, size))


@dataclass(frozen=True, slots=True)
class _Style:
    font: str = _TEXT
    size: float = _SMALL
    color: tuple[float, float, float] = _BLACK


_PLAIN = _Style()
_STRONG = _Style(_BOLD)
_LABEL = _Style(size=_MEDIUM)
_VALUE = _Style(_BOLD, _MEDIUM)
_SUM = _Style(_BOLD, _LARGE)
_FOOT = _Style(_SERIF, _MEDIUM)


@dataclass(frozen=True, slots=True)
class _Page:
    canvas: Canvas

    def text(
        self,
        x: float,
        bottom: float,
        text: str,
        style: _Style = _PLAIN,
        *,
        align: float = 0.0,
        fit: float | None = None,
    ) -> None:
        """Write ``text``; ``align`` is the share of its width left of ``x`` (0.5 centres, 1 ends there)."""
        size = style.size
        if fit is not None:
            while _width(text, style.font, size) > fit and size > _SMALLEST:
                size -= 0.2
        self.canvas.setFillColorRGB(*style.color)
        self.canvas.setFont(style.font, size)
        y = _HEIGHT - (bottom - _FONTS[style.font][1] * size)
        self.canvas.drawString(x - align * _width(text, style.font, size), y, text)

    def across(self, top: float, left: float = _LEFT, right: float = 559.4, thick: float = 0.5) -> None:
        self.canvas.setFillColorRGB(*_BLACK)
        self.canvas.rect(left, _HEIGHT - top - thick, right - left, thick, stroke=0, fill=1)

    def down(self, x: float, top: float, bottom: float) -> None:
        self.canvas.setFillColorRGB(*_BLACK)
        self.canvas.rect(x, _HEIGHT - bottom, 0.5, bottom - top, stroke=0, fill=1)

    def image(self, data: bytes | None, left: float, top: float, width: float, height: float) -> None:
        """Fit the image inside the box, from its bottom edge."""
        if data is None:
            return
        self.canvas.drawImage(
            ImageReader(BytesIO(data)),
            left,
            _HEIGHT - top - height,
            width,
            height,
            mask="auto",
            preserveAspectRatio=True,
            anchor="s",
        )


def _letterhead(page: _Page, data: PackingList, images: Images) -> None:
    page.image(images.header, 0, 0, _WIDTH, _HEIGHT)
    page.image(images.logo, 37.5, 5.25, 117.5, 87.8)
    for index, line in enumerate(data.letterhead.splitlines()):
        style = _Style(_SANS, _MEDIUM, _TEAL if "@" in line else _BLACK)
        page.text(571, 41 + index * 13.2, line, style, align=1, fit=390)
    page.across(94.8, 40, 576)


def _parties(page: _Page, data: PackingList) -> None:
    words = data.words
    page.text(_WIDTH / 2, 126.3, words["EM-302"], _Style(_TITLE, 15.96), align=0.5, fit=500)
    for x, width, heading, block in (
        (46.2, 305.0, words["EM-303"], data.seller),
        (359.6, 196.0, words["EM-305"], data.buyer),
    ):
        page.text(x, 155.5, heading, fit=width)
        for index, line in enumerate(block.splitlines()):
            style = _Style(color=_BLUE) if "@" in line else _PLAIN
            page.text(x, 170 + index * 14.5, line, style, fit=width)
    for left, right, text in (
        (_LEFT, _MIDDLE, f"{words['EM-306']} {data.origin}"),
        (_MIDDLE, _RIGHT, f"{words['EM-307']} {data.destination}"),
    ):
        page.text((left + right) / 2, 257.5, text.strip(), align=0.5, fit=right - left - 6)
    for top in (144.7, 245.4):
        page.across(top)
    for x in (_LEFT, _MIDDLE, _RIGHT):
        page.down(x, 144.7, 260)


def _titles(page: _Page, words: Mapping[str, str]) -> None:
    """The column titles, wrapped to their columns and centred in the heading's height."""
    top, bottom, pitch = 259.5, 303.9, 9.85
    for number, (left, right) in enumerate(pairwise(_COLUMNS)):
        room, size = right - left - 3, _SMALL
        parts = simpleSplit(words[f"EM-{308 + number}"], _TEXT, size, room)
        while len(parts) * pitch > bottom - top and size > _SMALLEST:
            size -= 0.4
            parts = simpleSplit(words[f"EM-{308 + number}"], _TEXT, size, room)
        first = (top + bottom) / 2 - len(parts) * pitch / 2 + pitch
        for index, part in enumerate(parts):
            page.text((left + right) / 2, first + index * pitch, part, _Style(size=size), align=0.5, fit=room)
    page.across(top)
    page.across(bottom)


def _table(page: _Page, data: PackingList, lines: Sequence[Line], bottom: float) -> None:
    _titles(page, data.words)
    for x in _COLUMNS:
        page.down(x, 259.5, bottom)
    count = len(lines)
    pitch = 13.93 if count <= 7 else min(11.0 if count > 9 else 92.8 / (count - 1), 13.93)
    for index, line in enumerate(lines):
        row = 314.2 + index * pitch
        page.text(59.3, row, plain(line.quantity), align=0.5, fit=35)
        page.text(83.5, row, line.description, fit=268)
        weights = (line.net_kg, line.gross_kg / line.quantity, line.quantity * line.net_kg, line.gross_kg)
        for edge, weight in zip(_WEIGHTS, weights, strict=True):
            page.text(edge, row, _kilos(weight), align=1, fit=46)
    page.across(bottom)


def _totals(page: _Page, data: PackingList, shift: float) -> None:
    """The totals and the shipment's facts, ``shift`` below their place."""
    words = data.words
    cases = plain(sum((line.quantity for line in data.lines), Decimal(0)))
    net = _kilos(sum((line.quantity * line.net_kg for line in data.lines), Decimal(0)))
    gross = _kilos(data.gross_total_kg)
    pallets = "" if data.pallets is None else plain(data.pallets)
    tare = "" if data.tare_kg is None else f"{plain(data.tare_kg)} {words['EM-324']}"

    page.text(83.5, 425.8 + shift, f"{cases} {words['EM-314']}".strip(), _STRONG)
    page.across(456.2 + shift)
    page.across(473.5 + shift, thick=0.7)
    page.across(474.9 + shift, thick=0.7)
    page.text(46.9, 471.9 + shift, cases, _SUM, fit=34)
    if pallets:
        page.text(96, 471.9 + shift, f"{pallets} {words['EM-315']}".strip(), _SUM)
    page.text(500.8, 471.4 + shift, net, _VALUE, align=1)
    page.text(553.8, 471.4 + shift, gross, _VALUE, align=1)

    seals = "  ".join(seal for seal in (data.seal_customs, data.seal_line) if seal)
    for bottom, label, value in (
        (501.4, words["EM-316"], data.container_type),
        (517.1, words["EM-317"], data.container),
        (532.8, words["EM-318"], seals),
        (558.0, words["EM-319"], tare),
    ):
        page.text(46.2, bottom + shift, label, _LABEL, fit=115)
        page.text(166.6, bottom + shift, value, _VALUE, fit=185)
    for bottom, label, value, unit in (
        (517.1, words["EM-320"], pallets, words["EM-321"] if pallets else ""),
        (532.8, words["EM-322"], net, words["EM-324"]),
        (558.0, "", gross, words["EM-324"]),
    ):
        page.text(359.6, bottom + shift, label, _LABEL, fit=98)
        page.text(500.8, bottom + shift, value, _VALUE, align=1)
        page.text(511.5, bottom + shift, unit, _VALUE, fit=46)
    # The gross total's label takes two rows when it does not fit one.
    parts = simpleSplit(words["EM-323"], _TEXT, _MEDIUM, 95)
    rows = (558.0,) if len(parts) < 2 else (545.8, 558.0)
    for bottom, part in zip(rows, [parts[:1], parts[1:]], strict=False):
        page.text(359.6, bottom + shift, " ".join(part), _LABEL, fit=98)


def _signature(page: _Page, data: PackingList, images: Images, shift: float) -> None:
    words = data.words
    for top, right in ((573.5, 561.0), (575.0, 561.0), (671.5, 559.4), (672.9, 559.4)):
        page.across(top + shift, right=right, thick=0.7)
    for x in (_LEFT, 160.9, _MIDDLE, _RIGHT):
        page.down(x, 575 + shift, 672 + shift)
    page.image(images.signature, 351.9, 549 + shift, 230.9, 133.1)
    base = 671.4 + shift
    page.text(46.2, base, f"{words['EM-325']} {data.date}".strip(), _FOOT, fit=112)
    page.text(166.6, base, words["EM-326"], _FOOT, fit=185)
    page.text(359.6, base, words["EM-327"], _FOOT, fit=195)
    for index, part in enumerate(simpleSplit(data.remarks, _TEXT, _SMALL, 183)[:7]):
        page.text(166.6, 590 + shift + index * 10, part, fit=185)


def draw(data: PackingList, images: Images) -> bytes:
    """The list as a PDF.

    Raises:
        FontMissing: a font of the page is not installed.
        ValueError: more lines than one page takes.
    """
    _register(FONT_DIRS)
    if len(data.lines) > _ONE_PAGE:
        # shortcut: one page only; the page split (R-E38) is the next step of this phase.
        raise ValueError(f"{len(data.lines)} lines do not fit one page")
    output = BytesIO()
    canvas = Canvas(output, pagesize=(_WIDTH, _HEIGHT), initialFontName=_TEXT)
    canvas.setTitle(data.words["EM-302"])
    page = _Page(canvas)
    shift = max(0, len(data.lines) - 9) * 11.0
    _letterhead(page, data, images)
    _parties(page, data)
    _table(page, data, data.lines, 443.5 + shift)
    _totals(page, data, shift)
    _signature(page, data, images, shift)
    canvas.showPage()
    canvas.save()
    return output.getvalue()
