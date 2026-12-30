"""Tests for the extra gray read that finds the consult anchor a binarized read broke (D191)."""

from __future__ import annotations

import time
from pathlib import Path

import numpy as np
import pytest

import invoicebot.extract.__main__ as helper
from invoicebot.config.models import Ocr
from invoicebot.extract.fields import Reading
from invoicebot.extract.ocr import OcrBox, OcrText, OcrWord
from invoicebot.extract.ocr_parse import parse_ocr
from invoicebot.extract.parsing_rules import load_rules

ROOT = Path(__file__).resolve().parents[2]
OCR_CONFIG = Ocr(engine="tesseract", lang="spa", psm=4, timeout_s=30)
FAR_DEADLINE = float("inf")
PAST_DEADLINE = 0.0
LEFT_LIMIT = 5.0
BOX = OcrBox(left=0, top=100, width=40, height=17)
URL = "https://sfe.bizlinks.com.pe/sfeperu/public/loginAnonimo.jsf"


def _text(*lines: str) -> OcrText:
    return OcrText(tuple(tuple(OcrWord(word, 0.9, BOX) for word in line.split()) for line in lines))


def _reader(text: OcrText | None, calls: list[float], *, failed: bool = False) -> helper._CandidateReader:
    """Return a reader that records the seconds it was given and answers ``text``."""

    def read(
        _image: np.ndarray, left: float, _psm: int | None
    ) -> tuple[OcrText | None, Reading | None] | None:
        calls.append(left)
        if failed:
            return None
        return text, None if text is None else parse_ocr(text, RULES).reading

    return read


RULES = load_rules(ROOT / "config" / "parsing_rules.yaml")


def _run(
    images: tuple[np.ndarray, np.ndarray],
    first: OcrText,
    read_image: helper._CandidateReader,
    deadline: float,
) -> tuple[np.ndarray, OcrText, Reading]:
    source, straight = images
    return helper._gray_anchor_read(source, straight, first, read_image, RULES, Reading({}, None), deadline)


@pytest.fixture
def images() -> tuple[np.ndarray, np.ndarray]:
    return np.zeros((10, 10), dtype=np.uint8), np.ones((10, 10), dtype=np.uint8)


def test_gray_read_replaces_the_text_when_it_holds_the_anchor(images: tuple[np.ndarray, np.ndarray]) -> None:
    """A broken first read gets one gray read within the time left; its text and image are kept."""
    gray = _text("ESTE DOCUMENTO DE SER VALIDADO EN", URL)
    calls: list[float] = []
    deadline = time.monotonic() + LEFT_LIMIT
    source, text, reading = _run(images, _text("ESTE DOCUMENTO E"), _reader(gray, calls), deadline)
    assert (source is images[1], text, reading.printed_url) == (True, gray, URL)
    assert len(calls) == 1
    assert 0 < calls[0] <= LEFT_LIMIT


def test_gray_read_is_skipped_when_the_first_text_has_the_anchor(
    images: tuple[np.ndarray, np.ndarray],
) -> None:
    """No extra OCR pass runs when the anchor is already there."""
    calls: list[float] = []
    first = _text("ESTE DOCUMENTO DE SER VALIDADO EN", URL)
    assert _run(images, first, _reader(None, calls), FAR_DEADLINE)[1] is first
    assert calls == []


def test_gray_read_is_skipped_past_the_deadline(images: tuple[np.ndarray, np.ndarray]) -> None:
    """No extra pass runs once less than the minimum time is left."""
    calls: list[float] = []
    broken = _text("ESTE DOCUMENTO E")
    assert _run(images, broken, _reader(None, calls), PAST_DEADLINE)[1] is broken
    assert calls == []


@pytest.mark.parametrize("failed", [True, False])
def test_gray_read_without_an_anchor_or_a_read_keeps_the_first_text(
    images: tuple[np.ndarray, np.ndarray], failed: bool
) -> None:
    """A gray read that failed, or has no anchor either, changes nothing."""
    calls: list[float] = []
    broken = _text("ESTE DOCUMENTO E")
    reader = _reader(_text("OTRA COSA"), calls, failed=failed)
    source, text, _ = _run(images, broken, reader, time.monotonic() + LEFT_LIMIT)
    assert (source is images[0], text, len(calls)) == (True, broken, 1)
