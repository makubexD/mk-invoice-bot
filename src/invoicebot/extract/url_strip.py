"""Re-read the line under a ``CONSULT… EN`` anchor, for the portal guess (D191).

The full-page OCR reads the printed portal address too small to use. This module finds the anchor
line that sits just above it, crops a band under that line from the deskewed gray image and reads
the band again as one line. The best read, reduced to URL characters, is the reading's
``url_strip``. ``cv2`` is imported at module top because lint forbids imports inside functions, and
the ``heavy-in-helper-only`` contract keeps this module in the helper process (D78). The settings
come from the spike in ``specs/spikes/portal-guess.md``.
"""

from __future__ import annotations

import re
import statistics
import time
from collections.abc import Sequence
from dataclasses import dataclass

import cv2
import numpy as np

from invoicebot.config.models import Ocr
from invoicebot.extract.fields import MAX_URL_STRIP_CHARS
from invoicebot.extract.ocr import TESSERACT_COMMAND, OcrBox, OcrText, OcrWord, read_text
from invoicebot.extract.parsing_rules import ParsingRules

#: Upscale of the cropped band before the second read (spike).
STRIP_SCALE = 3
#: Band tops, in anchor word heights below the anchor's bottom edge (spike).
STRIP_OFFSETS = (0.0, 0.15, 0.3)
#: Band heights, in anchor word heights (spike).
STRIP_HEIGHTS = (1.6, 1.8)
#: Tesseract language and page segmentation for a one-line read (spike).
STRIP_LANG = "eng"
STRIP_PSM = 7
#: Seconds one band may take, so six bands on top of the main OCR stay inside the helper's own
#: timeout and a slow re-read never costs the reading (R-9.2).
STRIP_TIMEOUT_S = 2
#: Runs of characters that are not URL characters; each becomes one space (D191).
URL_STRIP_JUNK = re.compile(r"[^A-Za-z0-9.:/_~%-]+")

#: Seconds the anchor read and all bands may take together; the read stops at the first band past it (R-9.2).
STRIP_TOTAL_S = 8.0
#: What an address line keeps even when garbled: ``//``, or a separator before a top level. Any
#: other line may be a name or an amount and is dropped (R-9.16, D191).
_ADDRESS_SHAPE = re.compile(r"//|[./\s](?:pe|com|net|org)\b", re.IGNORECASE)
#: Taller words are not a consult line, and their bands would be most of the photo (R-9.2).
_MAX_WORD_HEIGHT = 100
_MIN_WORD_HEIGHT = 1
_MIN_BOX_HEIGHT = 1
#: A long ticket is at most this wide, as the chat apps shrink it (receipt #121: 598 px, or 1196 px upscaled).
NARROW_MAX_WIDTH = 1600
#: ... and at least this many times taller than wide.
NARROW_MIN_ASPECT = 2.0
#: The enlarged anchor read starts at this share of the photo's height: the small print is below the totals.
_ENLARGED_TOP = 0.4
#: The width the lower part is enlarged to (receipt #121: 3x of 598 px found the sentence, 2x did not).
ENLARGED_WIDTH = 1800
#: The most the lower part is enlarged, so a thin photo from a channel cannot ask for a huge array.
ENLARGED_MAX_SCALE = 4
#: Page segmentation of that read: a block of lines, not a sparse page.
ENLARGED_PSM = 6
#: The most elements (pixels, the image being gray) the enlarged copy may have. The photo is already shrunk to
#: ``extraction.max_image_px``, so this only bounds a deployment that raises that limit a lot (R-9.2).
ENLARGED_MAX_PIXELS = 40_000_000
#: Seconds the anchor-only read may take.
ENLARGED_TIMEOUT_S = 5


@dataclass(frozen=True)
class Anchor:
    """The median bottom and word height of the words on the consult line (D191)."""

    bottom: int
    word_height: int


def find_anchor(text: OcrText, pattern: re.Pattern[str]) -> Anchor | None:
    """Return the first line matching ``pattern`` as an anchor, or ``None`` (D191).

    A matching line whose words lack a box, or whose median word height is out of range,
    gives no usable anchor.
    """
    for line in text.lines:
        if not line or pattern.search(" ".join(word.text for word in line)) is None:
            continue
        boxes: list[OcrBox] = []
        for word in line:
            if word.box is None:
                return None
            boxes.append(word.box)
        word_height = statistics.median_low(box.height for box in boxes)
        if not _MIN_WORD_HEIGHT <= word_height <= _MAX_WORD_HEIGHT:
            return None
        return Anchor(bottom=statistics.median_low(box.bottom for box in boxes), word_height=word_height)
    return None


def find_enlarged_anchor(
    straight: np.ndarray,
    rules: ParsingRules,
    ocr_cfg: Ocr,
    command: Sequence[str] = (TESSERACT_COMMAND,),
) -> Anchor | None:
    """Return the consult anchor found in an enlarged copy of a narrow photo's lower part, or ``None``.

    The full-page read of a long, narrow ticket (receipt #121, 598 px wide) loses the small print.
    The part below ``_ENLARGED_TOP`` of the height is read again to ``ENLARGED_WIDTH`` px wide as a block of
    lines, only to find the anchor; the anchor is mapped back to the coordinates of ``straight`` so the
    strip read crops the original. A wider or less tall photo gives ``None`` without a read.
    """
    height, width = straight.shape[:2]
    if width > NARROW_MAX_WIDTH or height < NARROW_MIN_ASPECT * width:
        return None
    top = round(height * _ENLARGED_TOP)
    crop = straight[top:, :]
    if crop.size == 0:
        return None
    scale = min(ENLARGED_MAX_SCALE, max(1, round(ENLARGED_WIDTH / width)))
    if crop.size * scale * scale > ENLARGED_MAX_PIXELS:
        return None  # the enlarged copy would pass the size cap; the full-page read stands
    try:
        upscaled = cv2.resize(crop, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
    except (cv2.error, MemoryError):
        return None
    timeout_s = min(ocr_cfg.timeout_s, ENLARGED_TIMEOUT_S)
    read_cfg = ocr_cfg.model_copy(update={"psm": ENLARGED_PSM, "timeout_s": timeout_s})
    read = read_text(upscaled, read_cfg, command)
    found = None if read is None else find_anchor(read, rules.anchor_pattern)
    if found is None:
        return None
    word_height = max(_MIN_WORD_HEIGHT, round(found.word_height / scale))
    return Anchor(bottom=top + round(found.bottom / scale), word_height=word_height)


def strip_boxes(anchor: Anchor, image_width: int, image_height: int) -> list[OcrBox]:
    """Return the full-width bands under ``anchor``, clipped to the image (D191).

    One box per offset and height, in that order; a box with less than a pixel of height left
    after clipping is left out.
    """
    boxes: list[OcrBox] = []
    for offset in STRIP_OFFSETS:
        top = anchor.bottom + round(offset * anchor.word_height)
        for factor in STRIP_HEIGHTS:
            height = round(factor * anchor.word_height)
            clipped_height = min(top + height, image_height) - top
            if clipped_height < _MIN_BOX_HEIGHT:
                continue
            boxes.append(OcrBox(left=0, top=top, width=image_width, height=clipped_height))
    return boxes


def clean_strip(raw: str) -> str | None:
    """Reduce a raw read to URL characters separated by single spaces, or ``None`` (D191)."""
    cleaned = URL_STRIP_JUNK.sub(" ", raw).strip()[:MAX_URL_STRIP_CHARS]
    return cleaned or None


def _anchor(
    straight: np.ndarray, text: OcrText, rules: ParsingRules, ocr_cfg: Ocr, command: Sequence[str]
) -> Anchor | None:
    """Return the anchor of the full-page ``text``, else the enlarged read's for a narrow photo."""
    return find_anchor(text, rules.anchor_pattern) or find_enlarged_anchor(straight, rules, ocr_cfg, command)


def read_url_strip(
    straight: np.ndarray,
    text: OcrText,
    rules: ParsingRules,
    ocr_cfg: Ocr,
    command: Sequence[str] = (TESSERACT_COMMAND,),
) -> str | None:
    """Re-read the bands under the consult anchor and return the most confident read (D191).

    ``straight`` is the deskewed gray image the word boxes refer to. Each band is cropped,
    upscaled and read as one line; the read with the highest mean word confidence wins (ties:
    the first). ``None`` when there is no anchor, no band, no read or
    the read is not an address. When the full-page text has no anchor and the photo is narrow, the anchor
    comes from an enlarged read of its lower part (``find_enlarged_anchor``), inside the same total time.
    """
    started = time.perf_counter()
    anchor = _anchor(straight, text, rules, ocr_cfg, command)
    if anchor is None:
        return None
    deadline = time.monotonic() + STRIP_TOTAL_S - (time.perf_counter() - started)
    image_height, image_width = straight.shape[:2]
    boxes = strip_boxes(anchor, image_width, image_height)
    if not boxes:
        return None
    timeout_s = min(ocr_cfg.timeout_s, STRIP_TIMEOUT_S)
    read_cfg = ocr_cfg.model_copy(update={"lang": STRIP_LANG, "psm": STRIP_PSM, "timeout_s": timeout_s})
    best_words: tuple[OcrWord, ...] | None = None
    best_confidence = -1.0
    for box in boxes:
        if time.monotonic() > deadline:
            break
        crop = straight[box.top : box.bottom, box.left : box.left + box.width]
        if crop.size == 0:
            continue
        upscaled = cv2.resize(crop, None, fx=STRIP_SCALE, fy=STRIP_SCALE, interpolation=cv2.INTER_CUBIC)
        read = read_text(upscaled, read_cfg, command)
        if read is None:
            continue
        words = tuple(word for line in read.lines for word in line)
        if not words:
            continue
        confidence = sum(word.confidence for word in words) / len(words)
        if confidence > best_confidence:
            best_confidence = confidence
            best_words = words
    if best_words is None:
        return None
    strip = clean_strip(" ".join(word.text for word in best_words))
    return strip if strip is not None and _ADDRESS_SHAPE.search(strip) else None
