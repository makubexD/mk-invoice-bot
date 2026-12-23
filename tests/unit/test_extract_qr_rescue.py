"""Tests for rescuing a bent QR that fails its checksum (R-2.1)."""

from __future__ import annotations

from types import SimpleNamespace

import cv2
import numpy as np
import pytest
import zxingcpp

from invoicebot.extract.qr_rescue import rescue_qr

# Synthetic RUC from tests/synthetic_rucs.txt. No real RUC may appear here.
SYNTHETIC_RUC = "20000000001"
PAYLOAD = (f"{SYNTHETIC_RUC}|01|F001|00001234|18.00|118.00|2026-11-13|6|{SYNTHETIC_RUC}|" * 5)[:250]
VERSION = "11"
SCALE = 5
BORDER = 60
# A crease this seed makes is one zxing fails and the rescue reads.
CREASE_SEED = 6


def _clean() -> np.ndarray:
    """Return a clean version 11 symbol of ``PAYLOAD`` with a white border."""
    code = zxingcpp.create_barcode(PAYLOAD, zxingcpp.BarcodeFormat.QRCode, ec_level="M")
    image = np.array(code.to_image(scale=SCALE))
    return cv2.copyMakeBorder(image, BORDER, BORDER, BORDER, BORDER, cv2.BORDER_CONSTANT, value=255)


def _creased() -> np.ndarray:
    """Return the symbol bent by a seeded crease, blurred and noisy."""
    base = _clean()
    height, width = base.shape
    random = np.random.default_rng(CREASE_SEED)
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
    return rescue_qr(image, corners, deadline=1.0, clock=lambda: 0.0)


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

    assert rescue_qr(_clean(), _square(300), deadline=1.0, clock=lambda: 2.0) is None


def test_rescue_qr_module_under_three_pixels_returns_none() -> None:
    """R-2.1: a code too small to sample is left alone."""
    assert _rescue(_clean(), _square(60)) is None
