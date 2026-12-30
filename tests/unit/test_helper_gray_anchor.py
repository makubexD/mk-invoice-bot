"""Tests for the extra gray read that finds the consult anchor a binarized read broke (D191)."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

import invoicebot.extract.__main__ as helper
from invoicebot.config.models import Ocr
from invoicebot.extract.fields import Reading
from invoicebot.extract.ocr import OcrBox, OcrText, OcrWord
from invoicebot.extract.parsing_rules import ParsingRules, load_rules

ROOT = Path(__file__).resolve().parents[2]
OCR_CONFIG = Ocr(engine="tesseract", lang="spa", psm=4, timeout_s=30)
FAR_DEADLINE = float("inf")
PAST_DEADLINE = 0.0
BOX = OcrBox(left=0, top=100, width=40, height=17)
URL = "https://sfe.bizlinks.com.pe/sfeperu/public/loginAnonimo.jsf"


def _text(*lines: str) -> OcrText:
    return OcrText(tuple(tuple(OcrWord(word, 0.9, BOX) for word in line.split()) for line in lines))


@pytest.fixture
def rules() -> ParsingRules:
    return load_rules(ROOT / "config" / "parsing_rules.yaml")


@pytest.fixture
def images() -> tuple[np.ndarray, np.ndarray]:
    return np.zeros((10, 10), dtype=np.uint8), np.ones((10, 10), dtype=np.uint8)


def _run(
    images: tuple[np.ndarray, np.ndarray], text: OcrText, rules: ParsingRules, deadline: float
) -> tuple[np.ndarray, OcrText, Reading]:
    source, straight = images
    return helper._gray_anchor_read(source, straight, text, OCR_CONFIG, rules, Reading({}, None), deadline)


def test_gray_read_replaces_the_text_when_it_holds_the_anchor(
    monkeypatch: pytest.MonkeyPatch, images: tuple[np.ndarray, np.ndarray], rules: ParsingRules
) -> None:
    """A broken first read gets one gray read; its anchor text and image are the ones kept."""
    gray = _text("ESTE DOCUMENTO DE SER VALIDADO EN", URL)
    monkeypatch.setattr(helper, "read_text", lambda _image, _cfg: gray)
    broken = _text("ESTE DOCUMENTO E", "btéps://sfeibizlinks")
    source, text, reading = _run(images, broken, rules, FAR_DEADLINE)
    assert (source is images[1], text) == (True, gray)
    assert reading.printed_url == URL


def test_gray_read_is_skipped_when_the_first_text_has_the_anchor(
    monkeypatch: pytest.MonkeyPatch, images: tuple[np.ndarray, np.ndarray], rules: ParsingRules
) -> None:
    """No extra OCR pass runs when the anchor is already there."""
    monkeypatch.setattr(helper, "read_text", lambda _image, _cfg: pytest.fail("a pass ran"))
    first = _text("ESTE DOCUMENTO DE SER VALIDADO EN", URL)
    assert _run(images, first, rules, FAR_DEADLINE)[1] is first


def test_gray_read_is_skipped_past_the_deadline(
    monkeypatch: pytest.MonkeyPatch, images: tuple[np.ndarray, np.ndarray], rules: ParsingRules
) -> None:
    """No extra pass runs once the time budget is spent."""
    monkeypatch.setattr(helper, "read_text", lambda _image, _cfg: pytest.fail("a pass ran"))
    broken = _text("ESTE DOCUMENTO E")
    assert _run(images, broken, rules, PAST_DEADLINE)[1] is broken


def test_gray_read_without_an_anchor_keeps_the_first_text(
    monkeypatch: pytest.MonkeyPatch, images: tuple[np.ndarray, np.ndarray], rules: ParsingRules
) -> None:
    """A gray read that has no anchor either changes nothing."""
    monkeypatch.setattr(helper, "read_text", lambda _image, _cfg: _text("OTRA COSA"))
    broken = _text("ESTE DOCUMENTO E")
    source, text, _ = _run(images, broken, rules, FAR_DEADLINE)
    assert (source is images[0], text) == (True, broken)
