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
from typing import ClassVar, Literal

from reportlab.lib.utils import ImageReader, simpleSplit
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas

from invoicebot.kernel.amounts import plain
from invoicebot.modules.exports.packing_data import Line, PackingList

FONT_DIRS: tuple[Path, ...] = (Path("/usr/share/fonts"), Path.home() / ".local/share/fonts")
_TEXT, _BOLD, _SANS, _TITLE, _SERIF = "pl-text", "pl-bold", "pl-sans", "pl-title", "pl-serif"
_SERIF_BOLD = "pl-serif-bold"
#: Each font's file and how far below the baseline its box ends, as a share of its size.
_FONTS: Mapping[str, tuple[str, float]] = {
    _TEXT: ("Carlito-Regular.ttf", 0.25),
    _BOLD: ("Carlito-Bold.ttf", 0.25),
    _SANS: ("LiberationSans-Regular.ttf", 0.21),
    _TITLE: ("LiberationSans-Bold.ttf", 0.21),
    _SERIF: ("LiberationSerif-Regular.ttf", 0.216),
    _SERIF_BOLD: ("LiberationSerif-Bold.ttf", 0.216),
}

#: The choices /admin offers for the page (R-E49); the first of each is the page as it was.
FontChoice = Literal["mixed", "carlito", "arial", "times"]
TextSize = Literal["normal", "small", "large"]
LogoSize = Literal["normal", "small", "medium"]
LogoSide = Literal["left", "right"]
SignatureSize = Literal["normal", "small", "large"]
SignaturePlace = Literal["same", "left", "right", "up", "down"]
Shade = Literal["teal", "blue", "black"]
Margin = Literal["normal", "narrow", "wide"]
#: The font each role takes when the whole page is one family; "mixed" keeps each role's own.
_FAMILIES: Mapping[str, Mapping[str, str]] = {
    "mixed": {},
    "carlito": {_SANS: _TEXT, _TITLE: _BOLD, _SERIF: _TEXT},
    "arial": {_TEXT: _SANS, _BOLD: _TITLE, _SERIF: _SANS},
    "times": {_TEXT: _SERIF, _BOLD: _SERIF_BOLD, _SANS: _SERIF, _TITLE: _SERIF_BOLD},
}
_TEXT_SCALE: Mapping[str, float] = {"small": 0.9, "normal": 1.0, "large": 1.1}
_LOGO_SCALE: Mapping[str, float] = {"small": 0.6, "medium": 0.8, "normal": 1.0}
_SIGNATURE_SCALE: Mapping[str, float] = {"small": 0.8, "normal": 1.0, "large": 1.1}
#: How far the page's lines, columns and text spread from its vertical centre line; only across, never down,
#: so the lines a page takes (``split``) do not change (R-E51).
_MARGIN_SCALE: Mapping[str, float] = {"narrow": 1.04, "normal": 1.0, "wide": 0.94}
#: One step of 3.5 mm, right and down (R-E49).
_STEP = 3.5 * 72 / 25.4
_SIGNATURE_MOVE: Mapping[str, tuple[float, float]] = {
    "same": (0.0, 0.0),
    "left": (-_STEP, 0.0),
    "right": (_STEP, 0.0),
    "up": (0.0, -_STEP),
    "down": (0.0, _STEP),
}
#: The boxes of the logo and of the signature as left, top, width and height.
_LOGO_BOX = (37.5, 5.25, 117.5, 87.8)
_SIGNATURE_BOX = (351.9, 549.0, 230.9, 133.1)

_WIDTH, _HEIGHT = 612.0, 792.0
_SMALL, _MEDIUM, _LARGE = 8.04, 9.96, 11.04
#: Text too wide for its place shrinks, down to this.
_SMALLEST = 4.0
_BLACK = (0.0, 0.0, 0.0)
_SHADES = {"teal": (0.32, 0.6, 0.56), "blue": (0.0, 0.0, 1.0), "black": _BLACK}
_LEFT, _MIDDLE, _RIGHT = 40.6, 354.1, 558.9
_COLUMNS = (_LEFT, 78.0, _MIDDLE, 407.4, 454.4, 505.9, _RIGHT)
#: Where the totals' values end, and the most they and a total's label take.
_NET_END, _GROSS_END, _SUM_ROOM = 500.8, 553.8, 46.0
_LABEL_LEFT, _LABEL_ROOM = 359.6, 98.0
#: The right edges of the four weight columns.
_WEIGHTS = (402.2, 449.4, 501.2, 554.3)
#: The lines a page takes: the first has the parties above them, and the last the closing block below.
_FIRST_WITH_CLOSING, _FIRST = 11, 24
_NEXT_WITH_CLOSING, _NEXT = 17, 34
#: The fewest lines kept for the last page, so the closing block is never alone.
_CARRIED = 3
#: A later page starts its table this far above where the first page does.
_LATER_SHIFT = 112 - 259.5
_PITCH = 13.93


@dataclass(frozen=True, slots=True)
class Images:
    """The company's images; a missing one leaves its place blank (R-E38).

    ``images.pictures`` fills an empty slot with the placeholder; the page draws what it is given.
    """

    SLOTS: ClassVar[tuple[str, ...]] = ("logo", "header", "signature")

    logo: bytes | None = None
    #: The page's background art, fitted to the page from its bottom edge.
    header: bytes | None = None
    signature: bytes | None = None


@dataclass(frozen=True, slots=True)
class Design:
    """How the page looks; the defaults are the page without any choice (R-E49)."""

    font: FontChoice = "mixed"
    text_size: TextSize = "normal"
    logo_size: LogoSize = "normal"
    logo_side: LogoSide = "left"
    signature_size: SignatureSize = "normal"
    signature_place: SignaturePlace = "same"
    #: The letterhead's mail line, and the mail lines of the two parties.
    accent: Shade = "teal"
    link: Shade = "blue"
    #: The side margins: "narrow" spreads the page 4 % wider across, "wide" pulls it in 6 % (R-E51).
    margin: Margin = "normal"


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
    design: Design

    def font(self, role: str) -> str:
        """The font that draws ``role`` in this design."""
        return _FAMILIES[self.design.font].get(role, role)

    @property
    def spread(self) -> float:
        """How far this design spreads the page across (R-E51)."""
        return _MARGIN_SCALE[self.design.margin]

    def at(self, x: float) -> float:
        """The place of a layout position ``x`` across the page in this design."""
        return _WIDTH / 2 + (x - _WIDTH / 2) * self.spread

    def wrap(self, text: str, role: str, size: float, room: float) -> list[str]:
        """``text`` split into the lines of ``room`` layout points, in this design's font and size."""
        return [str(line) for line in simpleSplit(text, self.font(role), self.size(size), room * self.spread)]

    def size(self, size: float) -> float:
        """``size`` in this design."""
        return size * _TEXT_SCALE[self.design.text_size]

    def text(
        self,
        x: float,
        bottom: float,
        text: str,
        style: _Style = _PLAIN,
        *,
        align: float = 0.0,
        fit: float | None = None,
    ) -> float:
        """Write ``text`` and return the width it took.

        ``align`` is the share of its width left of ``x`` (0.5 centres, 1 ends there).
        """
        font, size = self.font(style.font), self.size(style.size)
        if fit is not None:
            while _width(text, font, size) > fit * self.spread and size > _SMALLEST:
                size -= 0.2
        self.canvas.setFillColorRGB(*style.color)
        self.canvas.setFont(font, size)
        y = _HEIGHT - (bottom - _FONTS[font][1] * size)
        width = _width(text, font, size)
        self.canvas.drawString(self.at(x) - align * width, y, text)
        return width

    def across(self, top: float, left: float = _LEFT, right: float = 559.4, thick: float = 0.5) -> None:
        self.canvas.setFillColorRGB(*_BLACK)
        self.canvas.rect(
            self.at(left), _HEIGHT - top - thick, (right - left) * self.spread, thick, stroke=0, fill=1
        )

    def down(self, x: float, top: float, bottom: float) -> None:
        self.canvas.setFillColorRGB(*_BLACK)
        self.canvas.rect(self.at(x), _HEIGHT - bottom, 0.5, bottom - top, stroke=0, fill=1)

    def image(
        self, data: bytes | None, left: float, top: float, width: float, height: float, *, follow: bool = True
    ) -> None:
        """Fit the image inside the box, from its bottom edge; the box keeps its size but follows the margins.

        The page's background art (``follow=False``) stays the page's size.
        """
        if data is None:
            return
        if follow:
            left = self.at(left + width / 2) - width / 2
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
    page.image(images.header, 0, 0, _WIDTH, _HEIGHT, follow=False)
    left, top, width, height = _LOGO_BOX
    scale = _LOGO_SCALE[page.design.logo_size]
    mirrored = page.design.logo_side == "right"
    page.image(
        images.logo,
        _WIDTH - left - width * scale if mirrored else left,
        top + height * (1 - scale),
        width * scale,
        height * scale,
    )
    # With the logo on the right the lines start at the left margin instead of ending at the right one.
    x, align = (_WIDTH - 571, 0.0) if mirrored else (571.0, 1.0)
    for index, line in enumerate(data.letterhead.splitlines()):
        style = _Style(_SANS, _MEDIUM, _SHADES[page.design.accent] if "@" in line else _BLACK)
        page.text(x, 41 + index * 13.2, line, style, align=align, fit=390)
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
            style = _Style(color=_SHADES[page.design.link]) if "@" in line else _PLAIN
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


def _titles(page: _Page, words: Mapping[str, str], shift: float) -> None:
    """The column titles, wrapped to their columns and centred in the heading's height."""
    top, bottom, pitch = 259.5 + shift, 303.9 + shift, 9.85
    for number, (left, right) in enumerate(pairwise(_COLUMNS)):
        room, size = right - left - 3, _SMALL
        parts = page.wrap(words[f"EM-{308 + number}"], _TEXT, size, room)
        while len(parts) * pitch > bottom - top and page.size(size) > _SMALLEST:
            size -= 0.4
            parts = page.wrap(words[f"EM-{308 + number}"], _TEXT, size, room)
        first = (top + bottom) / 2 - len(parts) * pitch / 2 + pitch
        for index, part in enumerate(parts):
            page.text((left + right) / 2, first + index * pitch, part, _Style(size=size), align=0.5, fit=room)
    page.across(top)
    page.across(bottom)


def _table(page: _Page, words: Mapping[str, str], lines: Sequence[Line], shift: float, bottom: float) -> None:
    """The column titles ``shift`` from their first-page place, the lines and the frame down to ``bottom``."""
    _titles(page, words, shift)
    for x in _COLUMNS:
        page.down(x, 259.5 + shift, bottom)
    # Eight to eleven lines close up to stay above the cases; only a page with the parties needs it.
    pitch = _PITCH
    if shift == 0 and 7 < len(lines) <= _FIRST_WITH_CLOSING:
        pitch = 11.0 if len(lines) > 9 else min(92.8 / (len(lines) - 1), _PITCH)
    for index, line in enumerate(lines):
        row = 314.2 + shift + index * pitch
        page.text(59.3, row, plain(line.quantity), align=0.5, fit=35)
        page.text(83.5, row, line.description, fit=268)
        weights = (line.net_kg, line.gross_kg / line.quantity, line.quantity * line.net_kg, line.gross_kg)
        for edge, weight in zip(_WEIGHTS, weights, strict=True):
            page.text(edge, row, _kilos(weight), align=1, fit=46)
    page.across(bottom)


def _label_room(page: _Page, value_width: float) -> float:
    """The room, in layout points, a total's label has beside a value of this width."""
    return min(_LABEL_ROOM, _NET_END - value_width / page.spread - _LABEL_LEFT - 1.5)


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
    page.text(_NET_END, 471.4 + shift, net, _VALUE, align=1, fit=_SUM_ROOM)
    page.text(_GROSS_END, 471.4 + shift, gross, _VALUE, align=1, fit=_SUM_ROOM)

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
        value_width = page.text(_NET_END, bottom + shift, value, _VALUE, align=1, fit=_SUM_ROOM)
        page.text(_LABEL_LEFT, bottom + shift, label, _LABEL, fit=_label_room(page, value_width))
        page.text(511.5, bottom + shift, unit, _VALUE, fit=46)
    gross_width = value_width  # the last row is the gross total
    # The gross total's label takes two rows when it does not fit one.
    parts = page.wrap(words["EM-323"], _TEXT, _MEDIUM, 95)
    rows = (558.0,) if len(parts) < 2 else (545.8, 558.0)
    for bottom, part in zip(rows, [parts[:1], parts[1:]], strict=False):
        room = _label_room(page, gross_width) if bottom == 558.0 else _LABEL_ROOM
        page.text(_LABEL_LEFT, bottom + shift, " ".join(part), _LABEL, fit=room)


def _signature(page: _Page, data: PackingList, images: Images, shift: float) -> None:
    words = data.words
    for top, right in ((573.5, 561.0), (575.0, 561.0), (671.5, 559.4), (672.9, 559.4)):
        page.across(top + shift, right=right, thick=0.7)
    for x in (_LEFT, 160.9, _MIDDLE, _RIGHT):
        page.down(x, 575 + shift, 672 + shift)
    left, top, width, height = _SIGNATURE_BOX
    scale = _SIGNATURE_SCALE[page.design.signature_size]
    right_by, down_by = _SIGNATURE_MOVE[page.design.signature_place]
    page.image(
        images.signature,
        left + width * (1 - scale) / 2 + right_by,
        top + shift + height * (1 - scale) + down_by,
        width * scale,
        height * scale,
    )
    base = 671.4 + shift
    page.text(46.2, base, f"{words['EM-325']} {data.date}".strip(), _FOOT, fit=112)
    page.text(166.6, base, words["EM-326"], _FOOT, fit=185)
    page.text(359.6, base, words["EM-327"], _FOOT, fit=195)
    remarks = page.wrap(data.remarks, _TEXT, _SMALL, 183)
    for index, part in enumerate(remarks[:7]):
        page.text(166.6, 590 + shift + index * 10, part, fit=185)


def split(count: int) -> list[int]:
    """How many of ``count`` lines each page takes; the last also takes the closing block (R-E38)."""
    if count <= _FIRST_WITH_CLOSING:
        return [count]
    pages: list[int] = []
    left, room = count, _FIRST
    while left > room:
        pages.append(min(room, left - _CARRIED))
        left -= pages[-1]
        room = _NEXT
    if left > (_NEXT_WITH_CLOSING if pages else _FIRST_WITH_CLOSING):  # the lines fit, the closing does not
        pages.append(left - _CARRIED)
        left = _CARRIED
    return [*pages, left]


def draw(data: PackingList, images: Images, design: Design | None = None) -> bytes:
    """The list as a PDF of as many letter pages as its lines need.

    Raises:
        FontMissing: a font of the page is not installed.
    """
    _register(FONT_DIRS)
    output = BytesIO()
    canvas = Canvas(output, pagesize=(_WIDTH, _HEIGHT), initialFontName=_TEXT)
    canvas.setTitle(data.words["EM-302"])
    page = _Page(canvas, design or Design())
    counts = split(len(data.lines))
    start = 0
    for number, count in enumerate(counts, start=1):
        first, last = number == 1, number == len(counts)
        lines = data.lines[start : start + count]
        start += count
        _letterhead(page, data, images)
        if first:
            _parties(page, data)
        shift = 0.0 if first else _LATER_SHIFT
        if last:
            # Only a first page that is also the last grows past nine lines.
            grown = max(0, count - 9) * 11.0 if first else 0.0
            _table(page, data.words, lines, shift, 443.5 + grown)
            _totals(page, data, grown)
            _signature(page, data, images, grown)
        else:
            _table(page, data.words, lines, shift, 314.2 + shift + count * _PITCH)
        if len(counts) > 1:
            label = data.words["EM-328"].replace("{page}", str(number)).replace("{pages}", str(len(counts)))
            page.text(_RIGHT, 140 if first else 110, label, _Style(size=7), align=1)
        canvas.showPage()
    canvas.save()
    return output.getvalue()
