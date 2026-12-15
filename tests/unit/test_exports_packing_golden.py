"""R-E49, R-E51: the packing list with its default settings stays where it was drawn (golden positions).

Every character, rule and picture of lists of 2, 10, 12 and 30 lines. The golden depends on the installed
Carlito and Liberation fonts: a different font version fails here with a character diff, and
``WRITE_PACKING_GOLDEN=1 uv run pytest tests/unit/test_exports_packing_golden.py`` rewrites it
(only after checking that the page was meant to change).
"""

from __future__ import annotations

import json
import os
from decimal import Decimal
from pathlib import Path

import pypdfium2
import pytest

from invoicebot.modules.exports.packing_data import Line, PackingList
from invoicebot.modules.exports.packing_pdf import Design, Images, draw
from unit.test_exports_packing_pdf import _list, _png

GOLDEN = Path(__file__).parent.parent / "fixtures" / "packing_golden.json"
#: Points; the golden was read from the page as it was before the geometry settings.
TOLERANCE = 0.06


def _lines(count: int) -> tuple[Line, ...]:
    return tuple(
        Line(Decimal(100 + n), f"Producto de prueba {n}", Decimal("7.2"), Decimal("8280") + n)
        for n in range(count)
    )


def _cases() -> dict[str, PackingList]:
    return {f"{count}_lines": _list(lines=_lines(count)) for count in (2, 10, 12, 30)}


def _images() -> Images:
    return Images(logo=_png((300, 200)), header=_png((612, 792)), signature=_png((2309, 1331)))


def positions(pdf: bytes) -> list[list[list[float | str]]]:
    """Each page's characters as the character and its box, from the bottom left, to a hundredth."""
    pages = []
    for page in pypdfium2.PdfDocument(pdf):
        text = page.get_textpage()
        found: list[list[float | str]] = []
        for index in range(text.count_chars()):
            box = text.get_charbox(index)
            found.append([text.get_text_range(index, 1), *(round(side, 2) for side in box)])
        objects = page.get_objects(filter=[pypdfium2.raw.FPDF_PAGEOBJ_PATH, pypdfium2.raw.FPDF_PAGEOBJ_IMAGE])
        found.extend([obj.type, *(round(side, 2) for side in obj.get_bounds())] for obj in objects)
        pages.append(found)
    return pages


def test_the_golden_file_is_written_on_request() -> None:
    """R-E49: ``WRITE_PACKING_GOLDEN=1`` rewrites the golden from the current drawing; else it is read."""
    if os.environ.get("WRITE_PACKING_GOLDEN") != "1":
        pytest.skip("only to regenerate the golden")
    drawn = {name: positions(draw(data, _images())) for name, data in _cases().items()}
    GOLDEN.write_text(json.dumps(drawn, separators=(",", ":")) + "\n", encoding="utf-8")


@pytest.mark.parametrize("name", list(_cases()))
def test_default_settings_keep_every_character_where_it_was(name: str) -> None:
    """R-E49, R-E51: the default design draws every character of one or several pages in its golden box."""
    golden = json.loads(GOLDEN.read_text(encoding="utf-8"))[name]
    drawn = positions(draw(_cases()[name], _images(), Design()))

    assert [len(page) for page in drawn] == [len(page) for page in golden]
    for drawn_page, golden_page in zip(drawn, golden, strict=True):
        for now, then in zip(drawn_page, golden_page, strict=True):
            assert now[0] == then[0]  # the character, or the kind of a rule or picture
            assert now[1:] == pytest.approx(then[1:], abs=TOLERANCE)
