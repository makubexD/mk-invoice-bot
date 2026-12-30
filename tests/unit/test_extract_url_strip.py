"""Tests for the strip re-read under the printed URL anchor (D191)."""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pytest

import invoicebot.extract.url_strip as url_strip_module
from invoicebot.config.models import Ocr
from invoicebot.extract.fields import MAX_URL_STRIP_CHARS
from invoicebot.extract.ocr import OcrBox, OcrText, OcrWord
from invoicebot.extract.parsing_rules import ParsingRules, load_rules
from invoicebot.extract.url_strip import (
    Anchor,
    clean_strip,
    find_anchor,
    find_enlarged_anchor,
    read_url_strip,
    strip_boxes,
)

ROOT = Path(__file__).resolve().parents[2]
RULES_PATH = ROOT / "config" / "parsing_rules.yaml"

WIDTH = 600
HEIGHT = 200
WHITE = 255
TIMEOUT_S = 30
OCR_CONFIG = Ocr(engine="tesseract", lang="spa", psm=4, timeout_s=TIMEOUT_S)

TSV_HEADER = "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext"
FAKE_ONE_WORD_SCRIPT = (
    "import sys\n"
    "sys.stdin.buffer.read()\n"
    f"print({TSV_HEADER!r})\n"
    f"print({('5\t1\t1\t1\t1\t1\t0\t0\t10\t10\t50\thitps.//portal.example')!r})\n"
)
FAKE_BY_HEIGHT_SCRIPT = (
    "import sys\n"
    "import cv2\n"
    "import numpy as np\n"
    "data = sys.stdin.buffer.read()\n"
    "image = cv2.imdecode(np.frombuffer(data, dtype=np.uint8), cv2.IMREAD_GRAYSCALE)\n"
    "height = int(image.shape[0])\n"
    f"print({TSV_HEADER!r})\n"
    "print(f'5\\t1\\t1\\t1\\t1\\t1\\t0\\t0\\t10\\t10\\t{height}\\thitps.//crop{height}')\n"
)


@pytest.fixture(scope="module")
def rules() -> ParsingRules:
    """Return the checked-in parsing rules."""
    return load_rules(RULES_PATH)


def _anchor_text() -> OcrText:
    """Return an OCR result whose consult line is boxed, as the full-page pass reports it."""
    return OcrText(
        lines=(
            (
                OcrWord(text="RUC", confidence=0.9, box=OcrBox(10, 10, 40, 20)),
                OcrWord(text="20000000001", confidence=0.9, box=OcrBox(60, 10, 120, 20)),
            ),
            (
                OcrWord(text="CONSULTADO", confidence=0.9, box=OcrBox(10, 100, 80, 20)),
                OcrWord(text="EN;", confidence=0.9, box=OcrBox(95, 104, 20, 22)),
            ),
        )
    )


def test_find_anchor_matched_line_returns_median_bottom_and_height(rules: ParsingRules) -> None:
    """D191: the first matching line gives the median bottom and word height of its words."""
    assert find_anchor(_anchor_text(), rules.anchor_pattern) == Anchor(bottom=120, word_height=20)


def test_find_anchor_no_matching_line_returns_none(rules: ParsingRules) -> None:
    """D191: a page without a consult line has no anchor."""
    text = OcrText(lines=((OcrWord(text="TOTAL", confidence=0.9, box=OcrBox(10, 10, 60, 20)),),))

    assert find_anchor(text, rules.anchor_pattern) is None


def test_find_anchor_matching_word_without_box_returns_none(rules: ParsingRules) -> None:
    """D191: a matching line with a word that has no box cannot place a band, so there is none."""
    text = OcrText(
        lines=(
            (
                OcrWord(text="CONSULTADO", confidence=0.9, box=OcrBox(10, 100, 80, 20)),
                OcrWord(text="EN;", confidence=0.9),
            ),
        )
    )

    assert find_anchor(text, rules.anchor_pattern) is None


def test_strip_boxes_returns_six_bands_in_offset_then_height_order() -> None:
    """D191: offsets and heights make six full-width bands, the first at the anchor's bottom."""
    boxes = strip_boxes(Anchor(bottom=120, word_height=20), WIDTH, 1280)

    assert len(boxes) == 6
    assert boxes[0] == OcrBox(left=0, top=120, width=WIDTH, height=32)
    assert boxes[-1] == OcrBox(left=0, top=126, width=WIDTH, height=36)


def test_strip_boxes_near_image_bottom_keeps_clipped_bands_only() -> None:
    """D191: bands clipped to the image keep at least one pixel and end at its bottom edge."""
    boxes = strip_boxes(Anchor(bottom=1275, word_height=20), WIDTH, 1280)

    assert boxes
    assert all(box.height >= 1 and box.top + box.height == 1280 for box in boxes)


def test_clean_strip_keeps_url_characters_and_trims() -> None:
    """D191: junk runs become one space, the edges are trimmed and URL characters stay."""
    assert clean_strip("hitps.//sy.example pe/tiemda ") == "hitps.//sy.example pe/tiemda"
    assert clean_strip("https://a.pe/x»…") == "https://a.pe/x"


def test_clean_strip_all_junk_returns_none() -> None:
    """D191: a read with no URL character yields no strip."""
    assert clean_strip("«»") is None


def test_clean_strip_long_input_is_cut_to_the_cap() -> None:
    """D191: a strip longer than the cap keeps only its first characters."""
    assert clean_strip("a" * 300) == "a" * MAX_URL_STRIP_CHARS


def test_read_url_strip_boxed_anchor_returns_the_read(rules: ParsingRules) -> None:
    """D191: a boxed consult line makes the strip re-read return its cleaned word text."""
    image = np.full((HEIGHT, WIDTH), WHITE, dtype=np.uint8)

    result = read_url_strip(
        image,
        _anchor_text(),
        rules,
        OCR_CONFIG,
        command=(sys.executable, "-c", FAKE_ONE_WORD_SCRIPT),
    )

    assert result == "hitps.//portal.example"


def test_read_url_strip_no_anchor_returns_none_without_running_ocr(
    rules: ParsingRules, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D191: without an anchor a wide photo's strip is not read and the OCR command is never run."""

    def fail(*args: object, **kwargs: object) -> None:
        raise AssertionError("read_text must not run without an anchor")

    monkeypatch.setattr(url_strip_module, "read_text", fail)
    text = OcrText(lines=((OcrWord(text="TOTAL", confidence=0.9, box=OcrBox(10, 10, 60, 20)),),))

    wide = np.full((HEIGHT, 1700), WHITE, dtype=np.uint8)
    assert read_url_strip(wide, text, rules, OCR_CONFIG) is None


def test_read_url_strip_tallest_crop_with_highest_confidence_wins(rules: ParsingRules) -> None:
    """D191: the band read with the highest mean confidence supplies the strip."""
    image = np.full((HEIGHT, WIDTH), WHITE, dtype=np.uint8)

    result = read_url_strip(
        image,
        _anchor_text(),
        rules,
        OCR_CONFIG,
        command=(sys.executable, "-c", FAKE_BY_HEIGHT_SCRIPT),
    )

    assert result == "hitps.//crop108"


def test_read_url_strip_caps_each_band_at_the_strip_timeout(
    rules: ParsingRules, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D191, R-9.2: every band is read as one English line under the strip's own short timeout."""
    configs: list[Ocr] = []

    def record(_image: np.ndarray, cfg: Ocr, _command: object) -> None:
        configs.append(cfg)

    monkeypatch.setattr(url_strip_module, "read_text", record)
    image = np.full((HEIGHT, WIDTH), WHITE, dtype=np.uint8)

    assert read_url_strip(image, _anchor_text(), rules, OCR_CONFIG) is None
    assert configs
    assert {(cfg.lang, cfg.psm, cfg.timeout_s) for cfg in configs} == {("eng", 7, 2)}


@pytest.mark.parametrize("line", ["JUAN PEREZ 45678912", "TOTAL S/ 118.00", "EJEMPLO S.A.C."])
def test_read_url_strip_line_that_is_no_address_returns_none(
    rules: ParsingRules, monkeypatch: pytest.MonkeyPatch, line: str
) -> None:
    """R-9.16, D191: a name or an amount under the anchor is never kept."""
    read = OcrText(lines=(tuple(OcrWord(text=word, confidence=0.9) for word in line.split()),))
    monkeypatch.setattr(url_strip_module, "read_text", lambda *_args: read)
    image = np.full((HEIGHT, WIDTH), WHITE, dtype=np.uint8)

    assert read_url_strip(image, _anchor_text(), rules, OCR_CONFIG) is None


def test_read_url_strip_past_its_deadline_stops_reading(
    rules: ParsingRules, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-9.2, D191: no band is read once the strip's total time is spent."""
    reads: list[object] = []
    monkeypatch.setattr(url_strip_module, "STRIP_TOTAL_S", -1.0)
    monkeypatch.setattr(url_strip_module, "read_text", lambda *args: reads.append(args))

    assert (
        read_url_strip(np.full((HEIGHT, WIDTH), WHITE, dtype=np.uint8), _anchor_text(), rules, OCR_CONFIG)
        is None
    )
    assert reads == []


def test_find_anchor_giant_words_returns_none(rules: ParsingRules) -> None:
    """R-9.2, D191: words too tall for a consult line give no anchor, so no photo-sized band is read."""
    text = OcrText(
        lines=(
            (
                OcrWord(text="CONSULTADO", confidence=0.9, box=OcrBox(10, 100, 80, 400)),
                OcrWord(text="EN:", confidence=0.9, box=OcrBox(100, 100, 80, 400)),
            ),
        )
    )

    assert find_anchor(text, rules.anchor_pattern) is None


#: The consult sentence as an enlarged read of a 598 px ticket gave it (receipt #121); the link line under it
#: is the garbled `hxto ll Eesiuracionelesuonica Cono Sn` (no address shape, so no strip).
ENLARGED_SCRIPT = (
    "import sys\n"
    "sys.stdin.buffer.read()\n"
    f"print({TSV_HEADER!r})\n"
    f"print({('5\t1\t1\t1\t1\t1\t10\t300\t80\t24\t90\tEste')!r})\n"
    f"print({('5\t1\t1\t1\t1\t2\t100\t300\t80\t24\t90\tcomprobante')!r})\n"
    f"print({('5\t1\t1\t1\t1\t3\t190\t300\t80\t24\t90\tconsultado')!r})\n"
    f"print({('5\t1\t1\t1\t1\t4\t280\t300\t30\t24\t90\ten')!r})\n"
)
NARROW = np.full((1280, 598), WHITE, dtype=np.uint8)
#: Answers a tall image (the enlarged lower part) with the sentence and a band with an address.
ENLARGED_THEN_ADDRESS_SCRIPT = (
    "import sys\n"
    "import cv2\n"
    "import numpy as np\n"
    "data = sys.stdin.buffer.read()\n"
    "image = cv2.imdecode(np.frombuffer(data, dtype=np.uint8), cv2.IMREAD_GRAYSCALE)\n"
    "tall = image.shape[0] > 500\n"
    "word, top, conf = ('consultado en', 300, 90) if tall else ('hitps.//portal.example', 0, 50)\n"
    f"print({TSV_HEADER!r})\n"
    "print(f'5\\t1\\t1\\t1\\t1\\t1\\t10\\t{top}\\t80\\t24\\t{conf}\\t{word}')\n"
)


def test_find_enlarged_anchor_narrow_photo_maps_the_anchor_back_to_the_photo(rules: ParsingRules) -> None:
    """R-2.10: a narrow ticket's enlarged anchor is given in the photo's own pixels."""
    anchor = find_enlarged_anchor(NARROW, rules, OCR_CONFIG, (sys.executable, "-c", ENLARGED_SCRIPT))

    top = round(1280 * 0.4)
    scale = 3
    assert anchor == Anchor(bottom=top + round(324 / scale), word_height=round(24 / scale))


def test_find_enlarged_anchor_wide_photo_runs_no_read(
    rules: ParsingRules, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-2.10: a photo wider than the narrow limit, or not tall enough, gives no anchor and runs no OCR."""

    def fail(*args: object, **kwargs: object) -> None:
        raise AssertionError("read_text must not run for a wide photo")

    monkeypatch.setattr(url_strip_module, "read_text", fail)
    wide = np.full((4000, url_strip_module.NARROW_MAX_WIDTH + 1), WHITE, dtype=np.uint8)
    squat = np.full((1000, 598), WHITE, dtype=np.uint8)

    assert find_enlarged_anchor(wide, rules, OCR_CONFIG) is None
    assert find_enlarged_anchor(squat, rules, OCR_CONFIG) is None


def test_find_enlarged_anchor_very_tall_photo_runs_no_read(
    rules: ParsingRules, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-9.2: a thin photo whose enlarged copy would pass the size cap is not enlarged: no array, no OCR."""

    def fail(*args: object, **kwargs: object) -> None:
        raise AssertionError("read_text must not run when the enlarged copy would be too big")

    monkeypatch.setattr(url_strip_module, "read_text", fail)
    thin = np.full((40000, 200), WHITE, dtype=np.uint8)

    assert find_enlarged_anchor(thin, rules, OCR_CONFIG) is None


def test_find_enlarged_anchor_failed_resize_gives_none(
    rules: ParsingRules, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-9.2: an enlarged copy that cannot be built gives no anchor and runs no OCR."""

    def fail(*args: object, **kwargs: object) -> None:
        raise MemoryError

    monkeypatch.setattr(url_strip_module.cv2, "resize", fail)
    monkeypatch.setattr(url_strip_module, "read_text", fail)

    assert find_enlarged_anchor(NARROW, rules, OCR_CONFIG) is None


def test_find_enlarged_anchor_upscaled_ticket_is_still_narrow(rules: ParsingRules) -> None:
    """R-2.10: the 2x upscaled read of a 598 px ticket (1196 px wide) is still read."""
    upscaled = np.full((2560, 1196), WHITE, dtype=np.uint8)

    anchor = find_enlarged_anchor(upscaled, rules, OCR_CONFIG, (sys.executable, "-c", ENLARGED_SCRIPT))

    scale = 2
    assert anchor == Anchor(bottom=round(2560 * 0.4) + round(324 / scale), word_height=round(24 / scale))


def test_find_enlarged_anchor_read_without_the_sentence_gives_none(rules: ParsingRules) -> None:
    """R-2.10: an enlarged read with no consult line gives no anchor."""
    command = (sys.executable, "-c", FAKE_ONE_WORD_SCRIPT)
    assert find_enlarged_anchor(NARROW, rules, OCR_CONFIG, command) is None


def test_read_url_strip_narrow_photo_without_an_anchor_in_the_text_uses_the_enlarged_one(
    rules: ParsingRules,
) -> None:
    """R-2.10: no anchor in the text, a narrow photo: the strip is read under the enlarged anchor."""
    text = OcrText(lines=((OcrWord(text="TOTAL", confidence=0.9, box=OcrBox(10, 10, 60, 20)),),))

    result = read_url_strip(
        NARROW, text, rules, OCR_CONFIG, (sys.executable, "-c", ENLARGED_THEN_ADDRESS_SCRIPT)
    )

    assert result == "hitps.//portal.example"


def test_find_enlarged_anchor_thin_photo_is_enlarged_at_most_four_times(
    rules: ParsingRules, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-9.2: a 20 px wide, tall photo from a channel is enlarged by the cap, not by 90 times."""
    shapes: list[tuple[int, ...]] = []

    def record(image: np.ndarray, *args: object, **kwargs: object) -> None:
        shapes.append(image.shape)

    monkeypatch.setattr(url_strip_module, "read_text", record)

    assert find_enlarged_anchor(np.full((4000, 20), WHITE, dtype=np.uint8), rules, OCR_CONFIG) is None
    assert shapes == [(2400 * url_strip_module.ENLARGED_MAX_SCALE, 20 * url_strip_module.ENLARGED_MAX_SCALE)]
