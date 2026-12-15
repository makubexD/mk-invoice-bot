"""The packing list's PDF (R-E38), read back with pypdfium2. All values are synthetic."""

from __future__ import annotations

import re
from dataclasses import replace
from decimal import Decimal
from io import BytesIO
from pathlib import Path

import pypdfium2
import pytest
from PIL import Image

from invoicebot.modules.exports import packing_pdf
from invoicebot.modules.exports.packing_data import WORD_IDS, Line, PackingList
from invoicebot.modules.exports.packing_pdf import FontMissing, Images, draw, split
from invoicebot.modules.exports.texts_es import EXPORTS


def _list(**changes: object) -> PackingList:
    data = PackingList(
        letterhead="Calle Ejemplo 1\nventas@ejemplo.test",
        seller="Empresa Ejemplo SAC\nAv. Ejemplo 1",
        buyer="Cliente Uno SL\nCalle Dos 2",
        origin="Callao",
        destination="Algeciras",
        date="08/12/2026",
        remarks="Sin observaciones del embarque",
        container_type="40' HC",
        container="ABCU1234567",
        seal_customs="A12345",
        seal_line="HL12345",
        tare_kg=Decimal("3900"),
        pallets=Decimal("20"),
        gross_total_kg=Decimal("11500"),
        words={text_id: EXPORTS.entries[text_id] for text_id in WORD_IDS},
        lines=(
            Line(Decimal("1000"), "Agua Ejemplo 600 ml", Decimal("7.2"), Decimal("8280")),
            Line(Decimal("400"), "Jugo Ejemplo 1 L", Decimal("7"), Decimal("3220")),
        ),
    )
    return replace(data, **changes)  # type: ignore[arg-type]  # a test names real fields


def _pages(pdf: bytes) -> list[str]:
    document = pypdfium2.PdfDocument(pdf)
    return [page.get_textpage().get_text_bounded() for page in document]


def _png(size: tuple[int, int] = (40, 30)) -> bytes:
    output = BytesIO()
    Image.new("RGBA", size, (120, 30, 30, 255)).save(output, "PNG")
    return output.getvalue()


def test_draw_is_one_letter_page_with_every_word_and_value() -> None:
    """R-E38: everything the data holds is on the page."""
    data = _list()
    pdf = draw(data, Images())

    document = pypdfium2.PdfDocument(pdf)
    [text] = _pages(pdf)

    assert document[0].get_size() == (612, 792)
    printed = set(text.split())
    words = [word for text_id, word in data.words.items() if text_id != "EM-328"]
    for value in (*words, data.letterhead, data.seller, data.buyer, data.remarks):
        assert set(value.split()) <= printed, value
    for value in ("Callao", "Algeciras", "08/12/2026", "40'", "ABCU1234567", "A12345", "HL12345"):
        assert value in text
    for value in ("3,900", "20", "1,000", "400", "1,400"):  # tare, pallets, quantities and cases
        assert value in printed
    # Net and gross per unit, then each line's totals and the list's.
    for value in ("7.20", "8.28", "7,200.00", "8,280.00", "2,800.00", "10,000.00", "11,500.00"):
        assert value in printed


def test_draw_rounds_half_up() -> None:
    """R-E38: 2.675 shows 2.68."""
    line = Line(Decimal(1), "Agua Ejemplo", Decimal("2.675"), Decimal("2.675"))

    [text] = _pages(draw(_list(lines=(line,), gross_total_kg=Decimal("2.675")), Images()))

    assert "2.68" in text
    assert "2.67" not in text


def test_draw_prints_nothing_for_an_empty_word_or_value() -> None:
    """R-E37: "-" reads as nothing."""
    words = _list().words | {"EM-327": "", "EM-302": ""}

    [text] = _pages(draw(_list(words=words, pallets=None, tare_kg=None, letterhead=""), Images()))

    assert "Signature" not in text
    assert "Packing" not in text
    assert "PALLETS" not in text
    assert "None" not in text


@pytest.mark.parametrize("images", [Images(), Images(_png(), _png(), _png())], ids=["none", "all"])
def test_draw_takes_each_image_or_none(images: Images) -> None:
    """R-E38: a missing image leaves its place blank."""
    document = pypdfium2.PdfDocument(draw(_list(), images))
    drawn = [item for item in document[0].get_objects() if isinstance(item, pypdfium2.PdfImage)]

    assert len(drawn) == (3 if images.logo else 0)


def test_draw_without_a_font_names_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """R-E38: the missing file is said."""
    monkeypatch.setattr(packing_pdf, "FONT_DIRS", (tmp_path,))

    with pytest.raises(FontMissing, match=r"Carlito-Regular\.ttf"):
        draw(_list(), Images())


@pytest.mark.parametrize(("count", "pages"), [(1, 1), (11, 1), (12, 2), (25, 2), (40, 2), (80, 4)])
def test_draw_any_number_of_lines_closes_on_the_last_page_only(count: int, pages: int) -> None:
    """R-E38: every line once and in order, the totals never alone, "Page i of n" past one page."""
    lines = tuple(
        Line(Decimal(1), f"Bebida Ejemplo {number:03}", Decimal(1), Decimal(1)) for number in range(count)
    )
    images = Images(logo=_png())

    pdf = draw(_list(lines=lines, gross_total_kg=Decimal(count)), images)
    texts = _pages(pdf)

    assert len(texts) == pages
    printed = [re.findall(r"Bebida Ejemplo (\d{3})", text) for text in texts]
    assert [int(number) for page in printed for number in page] == list(range(count))
    assert printed[-1]
    assert ["Signature & Stamp" in text for text in texts] == [False] * (pages - 1) + [True]
    assert ["Total of Packages" in text for text in texts] == [False] * (pages - 1) + [True]
    assert ["(2) Buyer/Consignee" in text for text in texts] == [True] + [False] * (pages - 1)
    assert all("Description of Goods" in text for text in texts)
    for number, text in enumerate(texts, start=1):
        assert (f"Page {number} of {pages}" in text) == (pages > 1)
    document = pypdfium2.PdfDocument(pdf)
    assert all(any(isinstance(item, pypdfium2.PdfImage) for item in page.get_objects()) for page in document)


def test_split_keeps_every_line_and_never_leaves_the_closing_alone() -> None:
    """R-E38: up to 500 lines."""
    for count in range(1, 501):
        pages = split(count)

        assert sum(pages) == count
        assert all(pages)
