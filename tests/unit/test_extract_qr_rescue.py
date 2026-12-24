"""Tests for rescuing a bent QR that fails its checksum (R-2.1)."""

from __future__ import annotations

from collections.abc import Callable
from itertools import count
from types import SimpleNamespace

import cv2
import numpy as np
import pytest
import zxingcpp

from invoicebot.extract import qr_rescue
from invoicebot.extract.qr import read_invoice_qr
from invoicebot.extract.qr_rescue import BIASES, rescue_qr

# Synthetic RUC from tests/synthetic_rucs.txt. No real RUC may appear here.
SYNTHETIC_RUC = "20000000001"
PAYLOAD = (f"{SYNTHETIC_RUC}|01|F001|00001234|18.00|118.00|2026-11-13|6|{SYNTHETIC_RUC}|" * 5)[:250]
VERSION = "11"
# A plain SUNAT payload, and a crease seed that zxing fails and the rescue reads.
SMALL_PAYLOAD = f"{SYNTHETIC_RUC}|01|F001|00001234|18.00|118.00|2026-11-13|6|{SYNTHETIC_RUC}|"
SMALL_SEED = 2
SCALE = 5
BORDER = 60
# A crease this seed makes is one zxing fails and the rescue reads.
CREASE_SEED = 6
#: Blank paper put beside a code, wide enough for a position that covers no code.
BLANK_WIDTH = 400
#: A code this wide has modules of 3 px or more only up to version 8, under the typical ones.
SMALL_SIDE = 150
SMALL_SIDE_VERSIONS = [2, 3, 4, 5, 6, 7, 8]


def _clean(payload: str = PAYLOAD, ec_level: str = "M") -> np.ndarray:
    """Return a clean symbol of ``payload`` with a white border; version 11 by default."""
    code = zxingcpp.create_barcode(payload, zxingcpp.BarcodeFormat.QRCode, ec_level=ec_level)
    image = np.array(code.to_image(scale=SCALE))
    return cv2.copyMakeBorder(image, BORDER, BORDER, BORDER, BORDER, cv2.BORDER_CONSTANT, value=255)


def _creased(payload: str = PAYLOAD, ec_level: str = "M", seed: int = CREASE_SEED) -> np.ndarray:
    """Return the symbol bent by a seeded crease, blurred and noisy."""
    base = _clean(payload, ec_level)
    height, width = base.shape
    random = np.random.default_rng(seed)
    amplitude = random.uniform(4, 14)
    middle = random.uniform(0.3, 0.7) * height
    spread = random.uniform(0.08, 0.25) * height
    x, y = np.meshgrid(np.arange(width, dtype=np.float32), np.arange(height, dtype=np.float32))
    bump = amplitude * np.exp(-(((y - middle) / spread) ** 2))
    map_x = x + random.uniform(-0.5, 0.5) * bump * np.sin(x / width * np.pi)
    bent = cv2.remap(
        base,
        map_x.astype(np.float32),
        (y + bump).astype(np.float32),
        cv2.INTER_LINEAR,
        borderValue=255,
    )
    bent = cv2.GaussianBlur(bent, (0, 0), random.uniform(0.6, 1.4))
    return np.clip(bent + random.normal(0, 8, bent.shape), 0, 255).astype(np.uint8)


def _failed_corners(image: np.ndarray) -> np.ndarray:
    """Return the corners of the code zxing locates in ``image`` but cannot check."""
    results = zxingcpp.read_barcodes(image, return_errors=True)
    assert results
    assert not any(result.valid for result in results)
    position = results[0].position
    points = (position.top_left, position.top_right, position.bottom_right, position.bottom_left)
    return np.array([(point.x, point.y) for point in points], np.float32)


def _square(side: float) -> np.ndarray:
    """Return the corners of an upright square of ``side`` pixels."""
    low, high = BORDER, BORDER + side
    return np.array([(low, low), (high, low), (high, high), (low, high)], np.float32)


def _rescue(image: np.ndarray, corners: np.ndarray) -> str | None:
    return rescue_qr(image, [corners], deadline=1.0, clock=lambda: 0.0)


def _record_tries(
    monkeypatch: pytest.MonkeyPatch, quads: list[np.ndarray], answer: Callable[[int], str | None]
) -> list[tuple[int, int]]:
    """Record each try as ``(index of its quad, version)``; ``answer(index)`` is what it reads."""
    calls: list[tuple[int, int]] = []

    def try_version(_gray: np.ndarray, quad: np.ndarray, version: int, _is_late: object) -> str | None:
        index = next(i for i, known in enumerate(quads) if np.array_equal(known, quad))
        calls.append((index, version))
        return answer(index)

    monkeypatch.setattr(qr_rescue, "_try_version", try_version)
    return calls


def test_rescue_qr_bent_code_returns_the_payload() -> None:
    """R-2.1: a creased code zxing fails is read exactly."""
    image = _creased()

    assert _rescue(image, _failed_corners(image)) == PAYLOAD


def test_rescue_qr_skips_a_result_of_another_version(monkeypatch: pytest.MonkeyPatch) -> None:
    """R-2.1: only a symbol of the version tried is believed."""
    image = _creased()
    corners = _failed_corners(image)
    results = [
        SimpleNamespace(valid=True, text="other", extra={"Version": "40"}),
        SimpleNamespace(valid=True, text=PAYLOAD, extra={"Version": VERSION}),
    ]
    monkeypatch.setattr(zxingcpp, "read_barcodes", lambda *_args, **_kwargs: results)

    assert _rescue(image, corners) == PAYLOAD


def test_rescue_qr_half_covered_code_returns_none() -> None:
    """R-2.1: a code with noise over half of it is not guessed."""
    image = _creased()
    corners = _failed_corners(image)
    half = image.shape[0] // 2
    noise = np.random.default_rng(CREASE_SEED).integers(0, 256, image[half:].shape)
    image[half:] = noise.astype(np.uint8)

    assert _rescue(image, corners) is None


def test_rescue_qr_blank_area_returns_none() -> None:
    """R-2.1: corners over blank paper find no patterns."""
    blank = np.full((600, 600), 255, np.uint8)

    assert _rescue(blank, _square(400)) is None


def test_rescue_qr_past_the_deadline_decodes_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    """R-2.1: with no time left the search does not start."""

    def fail(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("zxing was called")

    monkeypatch.setattr(zxingcpp, "read_barcodes", fail)

    assert rescue_qr(_clean(), [_square(300)], deadline=1.0, clock=lambda: 2.0) is None


def test_rescue_qr_module_under_three_pixels_returns_none() -> None:
    """R-2.1: a code too small to sample is left alone."""
    assert _rescue(_clean(), _square(60)) is None


def test_rescue_qr_bent_small_code_returns_the_payload() -> None:
    """R-2.1: a plain SUNAT payload gives a small version, with only four patterns to fit."""
    image = _creased(SMALL_PAYLOAD, "Q", SMALL_SEED)

    assert _rescue(image, _failed_corners(image)) == SMALL_PAYLOAD


def test_read_invoice_qr_bent_small_code_is_rescued() -> None:
    """R-2.1: the search hands a code zxing cannot check to the rescue, with time to run."""
    read = read_invoice_qr(_creased(SMALL_PAYLOAD, "Q", SMALL_SEED))

    assert read.status == "decoded"
    assert read.hit is not None
    assert read.hit.decoder == "rescue"


@pytest.mark.parametrize(
    ("deadline", "decodes"), [(0.5, 0), (1.5, len(BIASES))], ids=["after_setup", "after_one_shift"]
)
def test_rescue_qr_deadline_stops_inside_a_version(
    monkeypatch: pytest.MonkeyPatch, deadline: float, decodes: int
) -> None:
    """R-2.1: the time budget is checked between the steps of one version."""
    image = _creased()
    corners = _failed_corners(image)
    calls: list[object] = []

    def read(picture: object, **_options: object) -> list[object]:
        calls.append(picture)
        return []

    monkeypatch.setattr(zxingcpp, "read_barcodes", read)
    monkeypatch.setattr(qr_rescue, "TYPICAL_VERSION", int(VERSION))
    ticks = count()

    assert rescue_qr(image, [corners], deadline=deadline, clock=lambda: next(ticks)) is None
    assert len(calls) == decodes


def test_rescue_qr_position_that_reads_nothing_does_not_stop_the_search() -> None:
    """R-2.1: a first position on blank paper is passed over and the next one is read (D252)."""
    image = _creased()
    blank = np.full((image.shape[0], BLANK_WIDTH), 255, np.uint8)
    corners = _failed_corners(image) + np.array([BLANK_WIDTH, 0], np.float32)

    text = rescue_qr(np.hstack([blank, image]), [_square(300), corners], deadline=1.0, clock=lambda: 0.0)

    assert text == PAYLOAD


def test_rescue_qr_no_position_returns_none() -> None:
    """R-2.1: with no position to start from there is nothing to rescue."""
    assert rescue_qr(_clean(), [], deadline=1.0, clock=lambda: 0.0) is None


def test_rescue_qr_tries_positions_in_groups_of_three(monkeypatch: pytest.MonkeyPatch) -> None:
    """R-2.1: three positions get the typical versions, then every other one, before a fourth.

    Later positions must not starve a small code's version, and the other versions go smallest
    first: a plain payload's version 5 with large modules is then tried before the 2 s end (D252).
    """
    quads = [_square(300) + offset for offset in (0, 1, 2, 3)]
    calls = _record_tries(monkeypatch, quads, lambda _index: None)

    assert rescue_qr(_clean(), quads, deadline=1.0, clock=lambda: 0.0) is None

    first, rest = calls[:9], calls[9:]
    likely = [version for index, version in first if index == 0]
    others = [version for index, version in rest if index == 0]
    assert len(likely) == 3
    assert others
    assert others == sorted(others)
    assert not set(likely) & set(others)
    assert first == [(index, version) for index in (0, 1, 2) for version in likely]
    in_group = [(index, version) for index in (0, 1, 2) for version in others]
    assert rest[: len(in_group)] == in_group
    assert rest[len(in_group) :] == [(3, version) for version in (*likely, *others)]


def test_rescue_qr_small_code_skips_the_typical_versions(monkeypatch: pytest.MonkeyPatch) -> None:
    """R-2.1: a code too small for the typical versions goes straight to its own, a position at a time.

    No try is spent on its neighbours before the first position's versions are done (D252).
    """
    quads = [_square(SMALL_SIDE), _square(SMALL_SIDE) + 1]
    calls = _record_tries(monkeypatch, quads, lambda _index: None)

    assert rescue_qr(_clean(), quads, deadline=1.0, clock=lambda: 0.0) is None

    assert calls == [(index, version) for index in (0, 1) for version in SMALL_SIDE_VERSIONS]


def test_rescue_qr_position_that_raises_does_not_stop_the_search(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """R-2.1: a position OpenCV cannot work with reads nothing, and the next one is tried."""
    quads = [_square(300), _square(300) + 1]

    def answer(index: int) -> str | None:
        if index == 0:
            raise cv2.error("boom")
        return PAYLOAD

    _record_tries(monkeypatch, quads, answer)

    assert rescue_qr(_clean(), quads, deadline=1.0, clock=lambda: 0.0) == PAYLOAD


def test_rescue_qr_past_the_deadline_tries_no_position(monkeypatch: pytest.MonkeyPatch) -> None:
    """R-2.1: with no time left, no version is tried on any of the positions."""
    quads = [_square(300), _square(300) + 1]
    calls = _record_tries(monkeypatch, quads, lambda _index: PAYLOAD)

    assert rescue_qr(_clean(), quads, deadline=1.0, clock=lambda: 2.0) is None
    assert calls == []
