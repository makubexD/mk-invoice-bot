"""Tests for reading a SUNAT QR out of a photo (R-2.1, R-2.8, R-9.16)."""

from __future__ import annotations

import io
import json
import sys
import time
from collections.abc import Callable, Sequence
from types import SimpleNamespace
from typing import get_args

import cv2
import numpy as np
import pytest
import zxingcpp
from pydantic import TypeAdapter, ValidationError

from invoicebot.extract import __main__ as helper
from invoicebot.extract import qr
from invoicebot.extract.fields import QR_ISSUER, reading_from_json, without_hints
from invoicebot.extract.image import variants
from invoicebot.extract.names import QrDecoder, QrVariant
from invoicebot.extract.pdf import TooManyPages
from invoicebot.extract.qr import OPENCV_DECODER, RESCUE_DECODER, ZXING_DECODER, QrRead, read_invoice_qr
from invoicebot.extract.qr_payload import parse_qr_payload, with_url_trust

# Synthetic RUC from tests/synthetic_rucs.txt. No real RUC may appear here.
SYNTHETIC_RUC = "20000000001"
PAYLOAD = f"{SYNTHETIC_RUC}|01|F001|15160|7.36|49.90|2026-11-13|6|{SYNTHETIC_RUC}"
EXPECTED = parse_qr_payload(PAYLOAD)
URL = "https://example.com/menu"
NOT_A_PAYLOAD = "Mesa 12"
WHITE = 255
CANVAS = (800, 800)  # height, width
MARK = 128
LARGE_CANVAS = 2000
SMALL_SCALE = 3
QR_SCALE = 6
MAX_PX = 2000
MAX_BYTES = 10_000_000
SMALL_MAX_BYTES = 1024
HELPER_PSM = 6
HELPER_TIMEOUT_S = 5
RULES_PATH = "config/parsing_rules.yaml"


def _canvas(height: int, width: int) -> np.ndarray:
    """Return a white canvas of ``height`` x ``width`` grayscale pixels."""
    return np.full((height, width), WHITE, dtype=np.uint8)


def _code(text: str, scale: int = QR_SCALE) -> np.ndarray:
    """Return a QR image for ``text``, enlarged so both decoders can see it."""
    qr = cv2.QRCodeEncoder.create().encode(text)
    return cv2.resize(qr, None, fx=scale, fy=scale, interpolation=cv2.INTER_NEAREST)


def _paste(canvas: np.ndarray, code: np.ndarray, top: int, left: int) -> np.ndarray:
    """Draw ``code`` on ``canvas`` at ``top``/``left`` and return the canvas."""
    height, width = code.shape
    canvas[top : top + height, left : left + width] = code
    return canvas


def _argv(*, max_bytes: int = MAX_BYTES) -> list[str]:
    """Build the helper argv one photo input comes in as (D122, D158)."""
    return [
        str(MAX_PX),
        str(max_bytes),
        "tesseract",
        "spa",
        str(HELPER_PSM),
        str(HELPER_TIMEOUT_S),
        RULES_PATH,
        "0.5",
        "0.18",
    ]


def _feed_stdin(monkeypatch: pytest.MonkeyPatch, data: bytes) -> None:
    """Make the helper read ``data`` from its stdin (D158)."""
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(buffer=io.BytesIO(data)))


def test_read_invoice_qr_clean_image_returns_payload() -> None:
    """R-2.1: a clean QR on a white canvas decodes to its SUNAT reading."""
    canvas = _paste(_canvas(*CANVAS), _code(PAYLOAD), 100, 100)

    hit = read_invoice_qr(canvas).hit

    assert hit is not None
    assert hit.reading == EXPECTED
    assert hit.variant == "original"
    assert hit.decoder == "zxing"


@pytest.mark.parametrize(
    "rotate_code",
    [cv2.ROTATE_90_CLOCKWISE, cv2.ROTATE_180],
    ids=["rotated_90", "rotated_180"],
)
def test_read_invoice_qr_rotated_code_is_read(rotate_code: int) -> None:
    """R-2.1: the same QR turned 90 or 180 degrees is still read."""
    code = cv2.rotate(_code(PAYLOAD), rotate_code)
    canvas = _paste(_canvas(*CANVAS), code, 100, 100)

    hit = read_invoice_qr(canvas).hit

    assert hit is not None
    assert hit.reading == EXPECTED


def test_read_invoice_qr_small_code_in_bottom_corner_of_large_photo() -> None:
    """R-2.1: a small QR at the bottom of a 2000 px photo is found by a variant."""
    canvas = _paste(
        _canvas(LARGE_CANVAS, LARGE_CANVAS),
        _code(PAYLOAD, SMALL_SCALE),
        LARGE_CANVAS - 150,
        LARGE_CANVAS - 150,
    )

    hit = read_invoice_qr(canvas).hit

    assert hit is not None
    assert hit.reading == EXPECTED


def test_read_invoice_qr_blurred_code_is_read() -> None:
    """R-2.1: a lightly blurred QR still decodes."""
    canvas = _paste(_canvas(*CANVAS), _code(PAYLOAD), 100, 100)
    blurred = cv2.GaussianBlur(canvas, (5, 5), 1.5)

    hit = read_invoice_qr(blurred).hit

    assert hit is not None
    assert hit.reading == EXPECTED


def test_read_invoice_qr_two_codes_prefers_the_payload() -> None:
    """R-2.1, R-2.8: when a URL and a SUNAT payload share the photo, the payload wins."""
    canvas = _paste(_canvas(1200, 1200), _code(URL), 100, 100)
    _paste(canvas, _code(PAYLOAD), 600, 600)

    hit = read_invoice_qr(canvas).hit

    assert hit is not None
    assert hit.reading == EXPECTED
    assert hit.reading.document_url is None


def test_read_invoice_qr_only_a_non_sunat_code_returns_none() -> None:
    """R-2.1: a QR that is not a SUNAT payload and not a URL is skipped."""
    canvas = _paste(_canvas(*CANVAS), _code(NOT_A_PAYLOAD), 100, 100)

    assert read_invoice_qr(canvas).hit is None


def test_read_invoice_qr_url_only_is_kept() -> None:
    """R-2.8: a URL is kept when no variant finds a data payload."""
    canvas = _paste(_canvas(*CANVAS), _code(URL), 100, 100)

    hit = read_invoice_qr(canvas).hit

    assert hit is not None
    assert hit.reading.document_url == URL
    assert hit.reading.fields == {}


def test_read_invoice_qr_blank_image_returns_none() -> None:
    """R-2.1: a photo with no code yields no hit."""
    read = read_invoice_qr(_canvas(*CANVAS))

    assert read.hit is None
    assert read.status == "not_found"


CORNERS = ((10.0, 20.0), (110.0, 20.0), (110.0, 120.0), (10.0, 120.0))
#: A second code, clear of the one at ``CORNERS``.
OTHER_CORNERS = ((200.0, 20.0), (300.0, 20.0), (300.0, 120.0), (200.0, 120.0))


def _result(
    text: str,
    *,
    valid: bool = True,
    fmt: zxingcpp.BarcodeFormat = zxingcpp.BarcodeFormat.QRCode,
    corners: tuple[tuple[float, float], ...] = CORNERS,
) -> SimpleNamespace:
    """Return a stand-in for one zxing result located at ``corners``."""
    names = ("top_left", "top_right", "bottom_right", "bottom_left")
    position = SimpleNamespace(
        **{name: SimpleNamespace(x=x, y=y) for name, (x, y) in zip(names, corners, strict=True)}
    )
    return SimpleNamespace(text=text, valid=valid, format=fmt, position=position)


def _fake_zxing(
    monkeypatch: pytest.MonkeyPatch,
    answer: Callable[[np.ndarray, zxingcpp.Binarizer], list[SimpleNamespace]],
) -> None:
    """Make zxing answer each call with ``answer(image, binarizer)``."""

    def read(
        image: np.ndarray, *, binarizer: zxingcpp.Binarizer, **_options: object
    ) -> list[SimpleNamespace]:
        return answer(image, binarizer)

    monkeypatch.setattr(zxingcpp, "read_barcodes", read)


def _opencv_calls(monkeypatch: pytest.MonkeyPatch) -> list[np.ndarray]:
    """Record the images handed to the OpenCV pass, which reads nothing."""
    calls: list[np.ndarray] = []

    def decode(_detector: object, image: np.ndarray) -> tuple[str, ...]:
        calls.append(image)
        return ()

    monkeypatch.setattr(qr, "_decode_opencv", decode)
    return calls


def _is_original(image: np.ndarray) -> bool:
    return image.shape == CANVAS


def _is_upscaled_2x(image: np.ndarray) -> bool:
    return image.shape == (CANVAS[0] * 2, CANVAS[1] * 2)


def _fails_on_upscaled_2x(image: np.ndarray, binarizer: zxingcpp.Binarizer) -> list[SimpleNamespace]:
    """Locate a failed code at ``CORNERS`` of the 2x variant only, once: one binarizer answers."""
    if _is_upscaled_2x(image) and binarizer == zxingcpp.Binarizer.LocalAverage:
        return [_result(PAYLOAD, valid=False)]
    return []


def _marked_canvas() -> np.ndarray:
    """Return the canvas with a grey top left pixel: its turned and sharpened copies differ there."""
    canvas = _canvas(*CANVAS)
    canvas[0, 0] = MARK
    return canvas


def test_read_invoice_qr_clean_code_skips_opencv(monkeypatch: pytest.MonkeyPatch) -> None:
    """R-2.1: a code zxing reads is decoded without the OpenCV pass."""
    calls = _opencv_calls(monkeypatch)

    read = read_invoice_qr(_paste(_canvas(*CANVAS), _code(PAYLOAD), 100, 100))

    assert read.status == "decoded"
    assert read.hit is not None
    assert read.hit.decoder == "zxing"
    assert calls == []


def test_read_invoice_qr_failed_checksum_is_never_parsed(monkeypatch: pytest.MonkeyPatch) -> None:
    """R-2.1: a payload that looks right but fails its checksum is not read."""
    _fake_zxing(monkeypatch, lambda _image, _binarizer: [_result(PAYLOAD, valid=False)])
    calls = _opencv_calls(monkeypatch)

    read = read_invoice_qr(_canvas(*CANVAS))

    assert read.hit is None
    assert read.status == "checksum_failed"
    assert read.quads[0].tolist() == [list(point) for point in CORNERS]
    assert {(quad.dtype, quad.shape) for quad in read.quads} == {(np.dtype(np.float32), (4, 2))}
    assert calls == []


def test_read_invoice_qr_failure_off_the_original_keeps_its_position(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """R-2.1: a code located on another variant only is kept at its place on the photo (D252)."""
    _fake_zxing(monkeypatch, _fails_on_upscaled_2x)
    _fake_rescue(monkeypatch, None)

    read = read_invoice_qr(_canvas(*CANVAS))

    assert (read.hit, read.status) == (None, "checksum_failed")
    assert [quad.tolist() for quad in read.quads] == [[[x / 2, y / 2] for x, y in CORNERS]]


def test_read_invoice_qr_failed_pdf417_is_not_a_failed_qr(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """R-2.1: only a QR code that fails its checksum is reported."""
    failed = _result(PAYLOAD, valid=False, fmt=zxingcpp.BarcodeFormat.PDF417)
    _fake_zxing(monkeypatch, lambda _image, _binarizer: [failed])
    calls = _opencv_calls(monkeypatch)

    read = read_invoice_qr(_canvas(*CANVAS))

    assert read.status == "not_found"
    assert calls != []


def test_read_invoice_qr_global_histogram_alone_reads_it(monkeypatch: pytest.MonkeyPatch) -> None:
    """R-2.1: both binarizers are tried."""
    _fake_zxing(
        monkeypatch,
        lambda _image, binarizer: (
            [_result(PAYLOAD)] if binarizer == zxingcpp.Binarizer.GlobalHistogram else []
        ),
    )

    read = read_invoice_qr(_canvas(*CANVAS))

    assert read.hit is not None
    assert read.hit.reading == EXPECTED


def test_read_invoice_qr_non_sunat_code_runs_opencv(monkeypatch: pytest.MonkeyPatch) -> None:
    """R-2.1: a valid code that is not SUNAT's leaves the OpenCV pass to run."""
    _fake_zxing(monkeypatch, lambda _image, _binarizer: [_result(NOT_A_PAYLOAD)])
    calls = _opencv_calls(monkeypatch)

    read = read_invoice_qr(_canvas(*CANVAS))

    assert read.hit is None
    assert read.status == "not_found"
    assert calls != []


def test_read_invoice_qr_failed_then_valid_is_decoded(monkeypatch: pytest.MonkeyPatch) -> None:
    """R-2.1: a later variant that reads the payload wins over an earlier failure."""
    _fake_zxing(
        monkeypatch,
        lambda image, _binarizer: [_result(PAYLOAD, valid=not _is_original(image))],
    )

    read = read_invoice_qr(_canvas(*CANVAS))

    assert read.status == "decoded"
    assert read.hit is not None
    assert read.hit.variant == "upscaled_2x"


def test_read_invoice_qr_bare_url_beside_a_failed_code(monkeypatch: pytest.MonkeyPatch) -> None:
    """R-2.1, R-2.8: a URL with no fields is kept, and the failure is still reported."""
    _fake_zxing(
        monkeypatch,
        lambda _image, _binarizer: [
            _result(URL),
            _result(PAYLOAD, valid=False, corners=OTHER_CORNERS),
        ],
    )
    calls = _opencv_calls(monkeypatch)

    read = read_invoice_qr(_canvas(*CANVAS))

    assert read.hit is not None
    assert read.hit.reading.document_url == URL
    assert read.status == "checksum_failed"
    assert read.quads
    assert calls == []


@pytest.mark.parametrize("fails_on_original", [True, False], ids=["same_variant", "later_variant"])
def test_read_invoice_qr_code_already_read_is_not_failed(
    monkeypatch: pytest.MonkeyPatch, fails_on_original: bool
) -> None:
    """R-2.1: one code that reads once and fails once is decoded, with no rescue."""

    def answer(image: np.ndarray, binarizer: zxingcpp.Binarizer) -> list[SimpleNamespace]:
        if not _is_original(image):
            return [] if fails_on_original else [_result(URL, valid=False)]
        if fails_on_original and binarizer == zxingcpp.Binarizer.LocalAverage:
            return [_result(URL, valid=False)]
        return [_result(URL)]

    _fake_zxing(monkeypatch, answer)
    rescues = _fake_rescue(monkeypatch, PAYLOAD)

    read = read_invoice_qr(_canvas(*CANVAS))

    assert (read.status, read.quads) == ("decoded", ())
    assert read.hit is not None
    assert read.hit.reading.document_url == URL
    assert rescues == []


def test_helper_opencv_error_reports_unreadable_and_exits_zero(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """BR-E01, R-2.1: an OpenCV error while reading a photo is an unreadable result, exit 0."""

    def explode(_data: bytes, _max_px: int) -> np.ndarray:
        raise cv2.error("boom")

    monkeypatch.setattr(helper, "limit_resources", lambda: None)
    monkeypatch.setattr(helper, "load_gray", explode)
    _feed_stdin(monkeypatch, b"not an image")

    exit_code = helper.main(_argv())

    assert exit_code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["error"] == "unreadable"
    assert payload["reading"] is None


def test_helper_load_gray_memory_error_reports_unreadable_and_exits_zero(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """R-2.1, BR-E01: a photo decode that runs out of memory answers unreadable, exit 0."""

    def explode(_data: bytes, _max_px: int) -> np.ndarray:
        raise MemoryError

    monkeypatch.setattr(helper, "limit_resources", lambda: None)
    monkeypatch.setattr(helper, "load_gray", explode)
    _feed_stdin(monkeypatch, b"not an image")

    exit_code = helper.main(_argv())

    assert exit_code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload.pop("passes") == []
    assert payload.pop("ms") >= 0
    assert payload == helper._unreadable(ocr=False)


def test_helper_read_text_memory_error_reports_unreadable_and_exits_zero(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """R-2.1, BR-E01: an OCR allocation failure answers unreadable, exit 0."""

    def explode(_image: np.ndarray, _ocr: object, **_overrides: object) -> None:
        raise MemoryError

    monkeypatch.setattr(helper, "limit_resources", lambda: None)
    monkeypatch.setattr(helper, "load_gray", lambda _data, _max_px: _canvas(*CANVAS))
    monkeypatch.setattr(helper, "read_text", explode)
    _feed_stdin(monkeypatch, b"not an image")

    exit_code = helper.main(_argv())

    assert exit_code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload.pop("passes")
    assert payload.pop("ms") >= 0
    assert payload == helper._unreadable(ocr=False, qr="not_found")


def test_helper_read_text_memory_error_keeps_the_qr_reading(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """R-2.1, BR-E01: an OCR allocation failure on a QR photo still answers the QR reading."""

    def explode(_image: np.ndarray, _ocr: object, **_overrides: object) -> None:
        raise MemoryError

    canvas = _paste(_canvas(*CANVAS), _code(PAYLOAD), 100, 100)
    monkeypatch.setattr(helper, "limit_resources", lambda: None)
    monkeypatch.setattr(helper, "load_gray", lambda _data, _max_px: canvas)
    monkeypatch.setattr(helper, "read_text", explode)
    _feed_stdin(monkeypatch, b"not an image")

    assert helper.main(_argv()) == 0

    payload = json.loads(capsys.readouterr().out)
    assert payload["error"] is None
    assert payload["ocr"] is False
    reading = reading_from_json(payload["reading"])
    assert reading.value(QR_ISSUER) == SYNTHETIC_RUC
    assert without_hints(reading) == EXPECTED


def test_helper_reads_a_qr_photo_from_stdin(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """D158: a synthetic QR photo fed on stdin prints the same payload as a path input did."""
    canvas = _paste(_canvas(*CANVAS), _code(PAYLOAD), 100, 100)
    encoded, buffer = cv2.imencode(".png", canvas)
    assert encoded
    _feed_stdin(monkeypatch, buffer.tobytes())
    monkeypatch.setattr(helper, "limit_resources", lambda: None)

    assert helper.main(_argv()) == 0

    payload = json.loads(capsys.readouterr().out)
    assert payload["error"] is None
    reading = reading_from_json(payload["reading"])
    assert reading.value(QR_ISSUER) == SYNTHETIC_RUC
    assert without_hints(reading) == EXPECTED


def test_helper_stdin_over_the_byte_cap_is_unreadable(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """D158: an input of max_bytes + 1 bytes prints the unreadable payload and exits 0."""
    _feed_stdin(monkeypatch, b"x" * (SMALL_MAX_BYTES + 1))
    monkeypatch.setattr(helper, "limit_resources", lambda: None)

    assert helper.main(_argv(max_bytes=SMALL_MAX_BYTES)) == 0

    assert json.loads(capsys.readouterr().out) == helper._unreadable(ocr=False)


def test_variant_and_decoder_names_are_the_closed_sets() -> None:
    """R-9.16: variants() yields exactly the QrVariant names and the decoders are the closed set."""
    gray = np.zeros((40, 40), dtype=np.uint8)

    yielded = {name for name, _image in variants(gray)}

    assert yielded == set(get_args(QrVariant))
    assert {ZXING_DECODER, OPENCV_DECODER, RESCUE_DECODER} == set(get_args(QrDecoder))


@pytest.mark.parametrize("type_", [QrVariant | None, QrDecoder | None])
def test_unknown_variant_or_decoder_name_is_rejected(type_: object) -> None:
    """R-9.16: a variant or decoder name outside the closed set fails validation."""
    with pytest.raises(ValidationError):
        TypeAdapter(type_).validate_python("other")


FAILED_READ = QrRead(None, "checksum_failed", ())


def _run_helper(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    data: bytes,
    *extra: str,
) -> dict[str, object]:
    """Run the helper on ``data`` and return the object it printed."""
    monkeypatch.setattr(helper, "limit_resources", lambda: None)
    _feed_stdin(monkeypatch, data)
    assert helper.main([*_argv(), *extra]) == 0
    return json.loads(capsys.readouterr().out)


def _png(image: np.ndarray) -> bytes:
    return cv2.imencode(".png", image)[1].tobytes()


def _raise(error: Exception) -> Callable[..., None]:
    def explode(*_args: object, **_kwargs: object) -> None:
        raise error

    return explode


@pytest.fixture
def no_ocr_text(monkeypatch: pytest.MonkeyPatch) -> None:
    """OCR returns nothing."""
    monkeypatch.setattr(helper, "read_text", lambda *_args, **_kwargs: None)


@pytest.fixture
def failed_code(monkeypatch: pytest.MonkeyPatch) -> None:
    """The QR search finds only a code that fails its checksum."""
    monkeypatch.setattr(helper, "read_invoice_qr", lambda _gray: FAILED_READ)


@pytest.mark.usefixtures("no_ocr_text")
@pytest.mark.parametrize(
    ("image", "status"),
    [
        (_paste(_canvas(*CANVAS), _code(PAYLOAD), 100, 100), "decoded"),
        (_canvas(*CANVAS), "not_found"),
    ],
    ids=["qr_photo", "blank_photo"],
)
def test_helper_photo_reports_the_qr_status(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    image: np.ndarray,
    status: str,
) -> None:
    """R-2.1, R-9.16: every photo result says how the QR search ended."""
    assert _run_helper(monkeypatch, capsys, _png(image))["qr"] == status


@pytest.mark.usefixtures("no_ocr_text", "failed_code")
def test_helper_failed_code_with_nothing_read_is_reported(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """R-2.1, BR-E01: a located code with nothing read is unreadable and says why."""
    result = _run_helper(monkeypatch, capsys, _png(_canvas(*CANVAS)))

    assert (result["error"], result["qr"]) == ("unreadable", "checksum_failed")


@pytest.mark.usefixtures("failed_code")
def test_helper_error_after_the_qr_read_keeps_its_status(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """R-2.1, BR-E01: a later OpenCV error does not lose what the QR search found."""
    monkeypatch.setattr(helper, "deskew", _raise(cv2.error("boom")))

    result = _run_helper(monkeypatch, capsys, _png(_canvas(*CANVAS)))

    assert (result["error"], result["qr"]) == ("unreadable", "checksum_failed")


@pytest.mark.usefixtures("failed_code")
@pytest.mark.parametrize(
    ("name", "error"),
    [("preprocess", cv2.error("boom")), ("read_text", MemoryError())],
    ids=["preprocess", "read_text"],
)
def test_helper_pdf_error_after_the_qr_read_keeps_its_status(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    name: str,
    error: Exception,
) -> None:
    """R-2.15, BR-E01: a PDF with no text layer reports the status already read."""
    monkeypatch.setattr(helper, "open_pdf", lambda *_args: SimpleNamespace(close=lambda: None))
    monkeypatch.setattr(helper, "document_text", lambda _document: "")
    monkeypatch.setattr(helper, "page_text", lambda _document: "")
    monkeypatch.setattr(helper, "render_gray", lambda *_args: _canvas(*CANVAS))
    monkeypatch.setattr(helper, name, _raise(error))

    result = _run_helper(monkeypatch, capsys, b"%PDF", "pdf", "2", "40")

    assert (result["error"], result["qr"]) == ("unreadable", "checksum_failed")


def test_helper_unreadable_bytes_report_no_qr_status(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """R-9.16: an image that does not decode was never searched."""
    result = _run_helper(monkeypatch, capsys, b"not an image")

    assert (result["error"], result["qr"]) == ("unreadable", None)


def test_helper_too_many_pages_reports_no_qr_status(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """BR-E07: a PDF over the page cap was never searched."""
    monkeypatch.setattr(helper, "open_pdf", _raise(TooManyPages()))

    result = _run_helper(monkeypatch, capsys, b"%PDF", "pdf", "2", "40")

    assert (result["error"], result["qr"]) == ("too_many_pages", None)


FIELDS_URL = (
    "https://unlisted.example/consulta?doc_type=01&doc_serie=F001&doc_number=15160"
    "&issue_date=2026-11-13&total=49,90"
)


def _fake_rescue(
    monkeypatch: pytest.MonkeyPatch, text: str | None, deadlines: list[float] | None = None
) -> list[list[list[list[float]]]]:
    """Make the rescue answer ``text``; record the quads (and deadline) of each call."""
    calls: list[list[list[list[float]]]] = []

    def rescue(_gray: np.ndarray, quads: Sequence[np.ndarray], *, deadline: float) -> str | None:
        calls.append([quad.tolist() for quad in quads])
        if deadlines is not None:
            deadlines.append(deadline)
        return text

    monkeypatch.setattr(qr, "rescue_qr", rescue)
    return calls


def _fail_checksum(monkeypatch: pytest.MonkeyPatch, *texts: str) -> None:
    """Make zxing read ``texts`` and also locate a code that fails its checksum."""
    failed = _result(PAYLOAD, valid=False, corners=OTHER_CORNERS)
    results = [*(_result(text) for text in texts), failed]
    _fake_zxing(monkeypatch, lambda _image, _binarizer: results)


def test_read_invoice_qr_rescued_text_is_the_hit(monkeypatch: pytest.MonkeyPatch) -> None:
    """R-2.1: a text the rescue reads is the hit."""
    _fail_checksum(monkeypatch)
    calls = _fake_rescue(monkeypatch, PAYLOAD)

    read = read_invoice_qr(_canvas(*CANVAS))

    assert read.status == "decoded"
    assert read.hit is not None
    assert (read.hit.reading, read.hit.decoder, read.hit.variant) == (EXPECTED, "rescue", "original")
    assert len(calls) == 1


def test_read_invoice_qr_rescue_gets_its_time_budget(monkeypatch: pytest.MonkeyPatch) -> None:
    """R-2.1: the rescue has ``RESCUE_S`` from now."""
    _fail_checksum(monkeypatch)
    deadlines: list[float] = []
    _fake_rescue(monkeypatch, PAYLOAD, deadlines)
    before = time.monotonic()

    read_invoice_qr(_canvas(*CANVAS))

    assert before + qr.RESCUE_S <= deadlines[0] <= time.monotonic() + qr.RESCUE_S


def test_read_invoice_qr_rescued_unlisted_url_stays_inferred(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """R-2.1, D217: a rescued URL is trusted no more than any other."""
    _fail_checksum(monkeypatch)
    _fake_rescue(monkeypatch, FIELDS_URL)

    read = read_invoice_qr(_canvas(*CANVAS))

    assert read.hit is not None
    trusted = with_url_trust(read.hit.reading, ["listed.example"])
    assert trusted.fields
    assert {field.flag for field in trusted.fields.values()} == {"inferred"}


@pytest.mark.parametrize("text", [None, NOT_A_PAYLOAD], ids=["no_text", "not_sunat"])
def test_read_invoice_qr_failed_rescue_stays_checksum_failed(
    monkeypatch: pytest.MonkeyPatch, text: str | None
) -> None:
    """R-2.1: a rescue that yields nothing usable changes nothing."""
    _fail_checksum(monkeypatch)
    _fake_rescue(monkeypatch, text)

    read = read_invoice_qr(_canvas(*CANVAS))

    assert (read.hit, read.status) == (None, "checksum_failed")


@pytest.mark.parametrize(
    "results",
    [
        [_result(PAYLOAD), _result(PAYLOAD, valid=False)],
        [],
    ],
    ids=["decoded", "not_located"],
)
def test_read_invoice_qr_rescue_is_not_called(
    monkeypatch: pytest.MonkeyPatch, results: list[SimpleNamespace]
) -> None:
    """R-2.1: nothing to rescue, so no rescue."""
    _fake_zxing(monkeypatch, lambda _image, _binarizer: results)
    _opencv_calls(monkeypatch)
    calls = _fake_rescue(monkeypatch, PAYLOAD)

    read_invoice_qr(_canvas(*CANVAS))

    assert calls == []


def test_read_invoice_qr_failure_off_the_original_is_rescued(monkeypatch: pytest.MonkeyPatch) -> None:
    """R-2.1: a code located on another variant only is rescued from its place on the photo (D252)."""
    _fake_zxing(monkeypatch, _fails_on_upscaled_2x)
    calls = _fake_rescue(monkeypatch, PAYLOAD)

    read = read_invoice_qr(_canvas(*CANVAS))

    assert read.status == "decoded"
    assert read.hit is not None
    assert (read.hit.reading, read.hit.decoder, read.hit.variant) == (EXPECTED, "rescue", "original")
    assert calls == [[[[x / 2, y / 2] for x, y in CORNERS]]]


def test_read_invoice_qr_rescue_gets_every_position_original_first(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """R-2.1: each variant's failure reaches the rescue as a position on the photo (D252)."""

    def answer(image: np.ndarray, binarizer: zxingcpp.Binarizer) -> list[SimpleNamespace]:
        upright, turned = image[0, 0] == MARK, image[-1, -1] == MARK
        if (upright or turned) and binarizer == zxingcpp.Binarizer.LocalAverage:
            return [_result(PAYLOAD, valid=False)]
        return []

    _fake_zxing(monkeypatch, answer)
    calls = _fake_rescue(monkeypatch, PAYLOAD)

    read_invoice_qr(_marked_canvas())

    height, width = CANVAS
    on_rotated_180 = [[width - 1 - x, height - 1 - y] for x, y in CORNERS]
    assert calls == [[[list(point) for point in CORNERS], on_rotated_180]]


def test_read_invoice_qr_kept_url_limits_the_rescue_to_the_original(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """R-2.1, R-2.8: once a URL was kept, a failure on another variant may be the URL's own (D252)."""

    def answer(image: np.ndarray, binarizer: zxingcpp.Binarizer) -> list[SimpleNamespace]:
        if binarizer != zxingcpp.Binarizer.LocalAverage:
            return []
        failed = _result(PAYLOAD, valid=False, corners=OTHER_CORNERS)
        if _is_upscaled_2x(image):
            return [failed]
        return [_result(URL), failed] if image[0, 0] == MARK else []

    _fake_zxing(monkeypatch, answer)
    calls = _fake_rescue(monkeypatch, PAYLOAD)

    read_invoice_qr(_marked_canvas())

    assert calls == [[[list(point) for point in OTHER_CORNERS]]]


def test_read_invoice_qr_rescued_payload_replaces_a_bare_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """R-2.1, R-2.8: a rescued payload with fields replaces a URL with none."""
    _fail_checksum(monkeypatch, URL)
    calls = _fake_rescue(monkeypatch, PAYLOAD)

    read = read_invoice_qr(_canvas(*CANVAS))

    assert read.hit is not None
    assert (read.hit.reading, read.hit.decoder) == (EXPECTED, "rescue")
    assert len(calls) == 1


@pytest.mark.parametrize(
    ("found", "decoder", "status"),
    [((), "rescue", "decoded"), ((URL,), "zxing", "checksum_failed")],
    ids=["no_earlier_hit", "earlier_url_stays"],
)
def test_read_invoice_qr_rescued_bare_url_only_fills_a_gap(
    monkeypatch: pytest.MonkeyPatch, found: tuple[str, ...], decoder: str, status: str
) -> None:
    """R-2.1, R-2.8: a rescued URL with no fields is kept only when there is no hit."""
    _fail_checksum(monkeypatch, *found)
    _fake_rescue(monkeypatch, "https://example.com/rescued")

    read = read_invoice_qr(_canvas(*CANVAS))

    assert read.hit is not None
    assert (read.hit.decoder, read.status) == (decoder, status)
