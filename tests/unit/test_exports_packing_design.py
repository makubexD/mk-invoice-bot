"""R-E49: the choices of the packing list's look."""

from __future__ import annotations

import ctypes
from dataclasses import replace
from decimal import Decimal
from typing import get_args

import pypdfium2
import pytest

from invoicebot.modules.exports.module import _DESIGN
from invoicebot.modules.exports.packing_data import Line
from invoicebot.modules.exports.packing_pdf import Design, Images, Margin, draw
from invoicebot.modules.exports.settings import ExportsSettings
from unit.test_exports_packing_pdf import _list, _pages, _png

#: 3.5 mm in points.
_STEP = 3.5 * 72 / 25.4
_Box = tuple[float, float, float, float]


def _pictures(pdf: bytes) -> list[_Box]:
    """The boxes of the first page's pictures, in drawing order, from the bottom left."""
    page = pypdfium2.PdfDocument(pdf)[0]
    kind = pypdfium2.raw.FPDF_PAGEOBJ_IMAGE
    return [found.get_bounds() for found in page.get_objects(filter=[kind])]


def _find(pdf: bytes, word: str) -> list[_Box]:
    """Where each ``word`` of the first page is, as left, bottom, right and top."""
    text = pypdfium2.PdfDocument(pdf)[0].get_textpage()
    search, found = text.search(word, match_case=True), []
    while (hit := search.get_next()) is not None:
        boxes = [text.get_charbox(index) for index in range(hit[0], hit[0] + hit[1])]
        found.append(
            (
                min(box[0] for box in boxes),
                min(box[1] for box in boxes),
                max(box[2] for box in boxes),
                max(box[3] for box in boxes),
            )
        )
    return found


@pytest.mark.parametrize(
    ("font", "wanted", "unwanted"),
    [
        ("mixed", (b"Carlito", b"LiberationSans", b"LiberationSerif"), ()),
        ("carlito", (b"Carlito",), (b"Liberation",)),
        ("arial", (b"LiberationSans",), (b"Carlito", b"LiberationSerif")),
        ("times", (b"LiberationSerif",), (b"Carlito", b"LiberationSans")),
    ],
)
def test_the_font_choice_sets_the_families_of_the_page(
    font: str, wanted: tuple[bytes, ...], unwanted: tuple[bytes, ...]
) -> None:
    """R-E49: Mixta keeps the three families; every other choice draws with its one."""
    pdf = draw(_list(), Images(), Design(font=font))  # type: ignore[arg-type]  # a parametrized choice

    assert all(name in pdf for name in wanted)
    assert not any(name in pdf for name in unwanted)


@pytest.mark.parametrize(("size", "scale"), [("small", 0.9), ("large", 1.1)])
def test_the_text_size_scales_the_text(size: str, scale: float) -> None:
    """R-E49: 90 and 110 % of the usual letter."""
    usual = _find(draw(_list(), Images()), "Algeciras")[0]
    sized = _find(draw(_list(), Images(), Design(text_size=size)), "Algeciras")[0]  # type: ignore[arg-type]

    assert sized[2] - sized[0] == pytest.approx((usual[2] - usual[0]) * scale, rel=0.02)


@pytest.mark.parametrize(("size", "scale"), [("small", 0.6), ("medium", 0.8)])
def test_a_smaller_logo_keeps_its_bottom_and_outer_edge(size: str, scale: float) -> None:
    """R-E49: the box shrinks towards the page's margin and the line under the letterhead."""
    # A picture with the box's own shape, so it fills the box.
    images = Images(logo=_png((1175, 878)))
    usual = _pictures(draw(_list(), images))[0]
    left, bottom, right, top = _pictures(draw(_list(), images, Design(logo_size=size)))[0]  # type: ignore[arg-type]

    assert (left, bottom) == pytest.approx((usual[0], usual[1]), abs=0.2)
    assert right - left == pytest.approx((usual[2] - usual[0]) * scale, abs=0.2)
    assert top - bottom == pytest.approx((usual[3] - usual[1]) * scale, abs=0.2)


def test_a_logo_on_the_right_mirrors_and_moves_the_letterhead_left() -> None:
    """R-E49: the logo at the right margin, the letterhead lines from the left one."""
    images = Images(logo=_png((1175, 878)))
    usual = _pictures(draw(_list(), images))[0]
    pdf = draw(_list(), images, Design(logo_side="right"))
    moved = _pictures(pdf)[0]

    assert moved[2] == pytest.approx(612 - usual[0], abs=0.2)
    assert _find(pdf, "Calle Ejemplo")[0][0] == pytest.approx(41, abs=1)


@pytest.mark.parametrize(
    ("place", "right_by", "up_by"),
    [("left", -_STEP, 0), ("right", _STEP, 0), ("up", 0, _STEP), ("down", 0, -_STEP)],
)
def test_the_signature_moves_one_step(place: str, right_by: float, up_by: float) -> None:
    """R-E49: one step of 3.5 mm from its place."""
    images = Images(signature=_png((2309, 1331)))
    usual = _pictures(draw(_list(), images))[0]
    moved = _pictures(draw(_list(), images, Design(signature_place=place)))[0]  # type: ignore[arg-type]

    assert moved[0] - usual[0] == pytest.approx(right_by, abs=0.2)
    assert moved[1] - usual[1] == pytest.approx(up_by, abs=0.2)


@pytest.mark.parametrize(("size", "scale"), [("small", 0.8), ("large", 1.1)])
def test_the_signature_grows_around_the_middle_of_its_bottom(size: str, scale: float) -> None:
    """R-E49: its bottom and its middle stay."""
    images = Images(signature=_png((2309, 1331)))
    usual = _pictures(draw(_list(), images))[0]
    sized = _pictures(draw(_list(), images, Design(signature_size=size)))[0]  # type: ignore[arg-type]

    assert sized[1] == pytest.approx(usual[1], abs=0.2)
    assert sized[0] + sized[2] == pytest.approx(usual[0] + usual[2], abs=0.2)
    assert sized[2] - sized[0] == pytest.approx((usual[2] - usual[0]) * scale, abs=0.2)


@pytest.mark.parametrize("font", ["mixed", "carlito", "arial", "times"])
@pytest.mark.parametrize("size", ["normal", "large"])
@pytest.mark.parametrize("margin", get_args(Margin))
def test_six_digit_weight_totals_never_touch_their_labels(font: str, size: str, margin: str) -> None:
    """R-E49, R-E51: the totals shrink, and their labels make room, in every margin."""
    data = _list(
        lines=(Line(Decimal(10000), "Muestra", Decimal(88), Decimal(888888)),),
        gross_total_kg=Decimal(888888),
    )
    data = replace(data, container_type="", container="", tare_kg=None, pallets=None)
    pdf = draw(data, Images(), Design(font=font, text_size=size, margin=margin))  # type: ignore[arg-type]
    net_label = _find(pdf, "Total Net Weight (Kg)")[0]
    # The last two times each total is printed: the sums row and the facts beside the labels.
    net = min(_find(pdf, "880,000.00"), key=lambda box: box[1])
    gross = min(_find(pdf, "888,888.00"), key=lambda box: box[1])
    gross_label = _find(pdf, "Weight (Kg)")

    assert net_label[2] < net[0]
    assert all(label[2] < gross[0] for label in gross_label if abs(label[1] - gross[1]) < 4)


def test_every_choice_admin_offers_is_one_the_settings_accept() -> None:
    """R-E49: /admin's values, the settings' types and the originals agree."""
    for field, _, values in _DESIGN:
        allowed = get_args(ExportsSettings.model_fields[field].annotation)
        assert sorted(value for value, _ in values) == sorted(allowed)
    assert ExportsSettings().design == Design()


def _fill(found: pypdfium2.PdfObject) -> tuple[int, int, int]:
    red, green, blue, alpha = (ctypes.c_uint(), ctypes.c_uint(), ctypes.c_uint(), ctypes.c_uint())
    pypdfium2.raw.FPDFPageObj_GetFillColor(
        found.raw, ctypes.byref(red), ctypes.byref(green), ctypes.byref(blue), ctypes.byref(alpha)
    )
    return red.value, green.value, blue.value


def _mail_colors(pdf: bytes) -> list[tuple[int, int, int]]:
    """The fill colour (red, green, blue) of each text object that holds an ``@``."""
    page = pypdfium2.PdfDocument(pdf)[0]
    texts = page.get_objects(filter=[pypdfium2.raw.FPDF_PAGEOBJ_TEXT], textpage=page.get_textpage())
    return [_fill(found) for found in texts if "@" in found.extract()]


@pytest.mark.parametrize(
    ("design", "expected"),
    [
        (Design(), [(82, 153, 143)]),
        (Design(accent="black", link="teal"), [(0, 0, 0)]),
    ],
    ids=["today", "chosen"],
)
def test_the_mail_lines_take_the_chosen_colors(design: Design, expected: list[tuple[int, int, int]]) -> None:
    """R-E49: the letterhead's mail keeps today's colour unless another is chosen."""
    colors = _mail_colors(draw(_list(), Images(), design))
    assert sorted(set(colors)) == sorted(set(expected))


def test_the_parties_mail_lines_take_the_link_color() -> None:
    """R-E49: a party's mail line is blue today, and the chosen colour when set."""
    data = replace(_list(), buyer="Cliente Uno SL\ncompras@cliente.test")
    assert set(_mail_colors(draw(data, Images()))) == {(82, 153, 143), (0, 0, 255)}
    assert set(_mail_colors(draw(data, Images(), Design(accent="black", link="black")))) == {(0, 0, 0)}


def _across(pdf: bytes, word: str) -> tuple[float, float]:
    """The left and right edges of the first ``word`` on the first page."""
    left, _, right, _ = _find(pdf, word)[0]
    return left, right


def test_narrow_margins_spread_the_page_and_wide_margins_pull_it_in() -> None:
    """R-E51: text at the sheet's sides moves out for narrow margins and in for wide ones."""
    centre = 612 / 2
    before = {word: _across(draw(_list(), Images(), Design()), word) for word in ("Callao", "Algeciras")}
    for margin, outward in (("narrow", True), ("wide", False)):
        pdf = draw(_list(), Images(), Design(margin=margin))
        for word, (left, right) in before.items():
            moved_left, moved_right = _across(pdf, word)
            assert (abs(moved_left - centre) > abs(left - centre)) is outward
            assert (abs(moved_right - centre) > abs(right - centre)) is outward


def test_the_margins_never_change_how_many_pages_or_lines_there_are() -> None:
    """R-E51: only across moves, so a list of 30 lines keeps its pages and its text."""
    lines = tuple(Line(Decimal(10 + n), f"Producto {n}", Decimal("7.2"), Decimal("80")) for n in range(30))
    data = _list(lines=lines)
    shapes = {
        margin: [text.count("Producto") for text in _pages(draw(data, Images(), Design(margin=margin)))]
        for margin in get_args(Margin)
    }

    assert len({tuple(counts) for counts in shapes.values()}) == 1


def test_the_margin_is_a_setting_with_three_values_and_an_unknown_one_is_refused() -> None:
    """R-E51: ``packing_margin`` defaults to the page as it was, reaches the design, refuses other values."""
    assert ExportsSettings().packing_margin == "normal"
    assert ExportsSettings(packing_margin="wide").design.margin == "wide"
    with pytest.raises(ValueError, match="packing_margin"):
        ExportsSettings(packing_margin="huge")


def _rules(pdf: bytes) -> list[_Box]:
    """The boxes of the first page's drawn rules and frame lines."""
    page = pypdfium2.PdfDocument(pdf)[0]
    return [found.get_bounds() for found in page.get_objects(filter=[pypdfium2.raw.FPDF_PAGEOBJ_PATH])]


@pytest.mark.parametrize(("margin", "spread"), [("narrow", 1.04), ("wide", 0.94)])
def test_margins_move_the_rules_and_pictures_but_not_the_art_or_their_size(
    margin: str, spread: float
) -> None:
    """R-E51: rules move by the spread, logo and signature keep their size and follow, the header stays."""
    images = Images(logo=_png((300, 200)), header=_png((612, 792)), signature=_png((2309, 1331)))
    usual = draw(_list(), images)
    changed = draw(_list(), images, Design(margin=margin))  # type: ignore[arg-type]
    centre = 612 / 2
    at = lambda x: centre + (x - centre) * spread  # noqa: E731  # the one formula under test

    assert [round(r[0], 1) for r in _rules(changed)] == [round(at(r[0]), 1) for r in _rules(usual)]
    before, after = _pictures(usual), _pictures(changed)
    header = next(i for i, box in enumerate(before) if box[2] - box[0] > 600)
    assert after[header] == pytest.approx(before[header], abs=0.01)
    for index in (i for i in range(len(before)) if i != header):
        assert after[index][2] - after[index][0] == pytest.approx(
            before[index][2] - before[index][0], abs=0.01
        )
        middle = (before[index][0] + before[index][2]) / 2
        assert (after[index][0] + after[index][2]) / 2 == pytest.approx(at(middle), abs=0.01)


@pytest.mark.parametrize("margin", ["narrow", "wide"])
def test_no_character_leaves_the_sheet_in_any_margin(margin: str) -> None:
    """R-E51: every character box stays inside the letter page."""
    pdf = draw(_list(), Images(), Design(margin=margin))  # type: ignore[arg-type]
    text = pypdfium2.PdfDocument(pdf)[0].get_textpage()
    boxes = [text.get_charbox(i) for i in range(text.count_chars())]

    assert all(box[0] >= 0 and box[2] <= 612 for box in boxes)
