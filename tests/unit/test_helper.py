"""Unit tests for the helper subprocess runner and the photo strip re-read (R-9.2, D191)."""

from __future__ import annotations

import json
import sys
import time
from collections.abc import Callable
from dataclasses import replace
from decimal import Decimal
from functools import partial
from itertools import chain, repeat
from pathlib import Path
from typing import Any

import cv2
import numpy as np
import pytest

from invoicebot.config.models import Ocr
from invoicebot.extract import __main__ as helper
from invoicebot.extract.fields import REQUIRED, Field, Flag, Reading
from invoicebot.extract.ocr import OcrText, OcrWord
from invoicebot.extract.ocr_parse import OcrReading
from invoicebot.extract.parsing_rules import ParsingRules, load_rules
from invoicebot.extract.qr import QrHit, QrRead
from invoicebot.helper import run_helper

#: Several times a pipe buffer, so the write blocks once the helper has gone.
LARGE_INPUT = b"x" * (4 * 1024 * 1024)
#: The exit code the early-exiting helper returns.
EARLY_EXIT_CODE = 3

ROOT = Path(__file__).resolve().parents[2]
RULES_PATH = ROOT / "config" / "parsing_rules.yaml"

#: Synthetic RUC from tests/synthetic_rucs.txt. No real RUC may appear here.
SYNTHETIC_RUC = "20000000001"
PRINTED_URL = "https://example.com/menu"
STRIP = "hitps.//portal.example"
CANVAS = (200, 600)
WHITE = 255
MAX_PX = 2000
THRESHOLD = 0.6
RATES = (Decimal("0.18"),)
OCR_CONFIG = Ocr(engine="tesseract", lang="spa", psm=6, timeout_s=5)
OCR_TEXT = OcrText(lines=((OcrWord(text="RUC", confidence=0.9),),))
NO_QR = QrRead(None, "not_found", ())


@pytest.fixture(scope="module")
def rules() -> ParsingRules:
    """Return the checked-in parsing rules."""
    return load_rules(RULES_PATH)


def _ocr_reading(printed_url: str | None = None) -> Reading:
    """Return the OCR reading of a photo with one field, optionally with a printed URL."""
    return Reading(
        fields={"ruc_emisor": Field(value=SYNTHETIC_RUC, source="ocr", confidence=0.9)},
        document_url=None,
        printed_url=printed_url,
    )


def _fake_ocr(monkeypatch: pytest.MonkeyPatch, reading: Reading) -> None:
    """Make the photo pass return ``reading`` without running Tesseract or the field rules."""
    monkeypatch.setattr(helper, "load_gray", lambda _data, _max_px: np.full(CANVAS, WHITE, dtype=np.uint8))
    monkeypatch.setattr(helper, "read_invoice_qr", lambda _gray: NO_QR)
    monkeypatch.setattr(helper, "read_text", lambda _image, _cfg, **_kwargs: OCR_TEXT)
    monkeypatch.setattr(helper, "parse_ocr", lambda _text, _rules: OcrReading(reading=reading))
    monkeypatch.setattr(helper, "find_anchor", lambda _text, _pattern: object())


def _tuning_argv(threshold: str, rates: str) -> list[str]:
    """Return a photo argv carrying the given review threshold and IGV rates (D216)."""
    return ["2000", "1000", "tesseract", "spa", "6", "5", str(RULES_PATH), threshold, rates]


def test_argv_with_threshold_and_rates_parses() -> None:
    """D216: a threshold and comma-separated rates reach the options."""
    options = helper._parse_arguments(_tuning_argv("0.8", "0.18,0.10"))

    assert options is not None
    assert options.review_threshold == 0.8
    assert options.igv_rates == (Decimal("0.18"), Decimal("0.10"))


@pytest.mark.parametrize("threshold", ["1.5", "-0.1", "x", "nan", "inf"])
def test_argv_with_a_bad_review_threshold_is_refused(threshold: str) -> None:
    """D216: a threshold outside [0, 1] or not a number is a bad invocation."""
    assert helper._parse_arguments(_tuning_argv(threshold, "0.18")) is None


@pytest.mark.parametrize("rates", ["", "0.18,x", "0.18,1.5", "nan", "0.18,"])
def test_argv_with_bad_igv_rates_is_refused(rates: str) -> None:
    """D216: empty, non-decimal or out-of-range rates are a bad invocation."""
    assert helper._parse_arguments(_tuning_argv("0.8", rates)) is None


async def test_helper_exiting_before_reading_its_input_raises_its_exit_code() -> None:
    """R-9.2: a helper that exits unread surfaces its exit code, not a broken pipe."""
    argv = [sys.executable, "-c", f"import sys; sys.exit({EARLY_EXIT_CODE})"]

    with pytest.raises(RuntimeError, match=f"exited with code {EARLY_EXIT_CODE}"):
        await run_helper(argv, LARGE_INPUT, {}, timeout_s=10, max_output_bytes=1024)


def test_photo_without_printed_url_keeps_the_re_read_strip(
    monkeypatch: pytest.MonkeyPatch, rules: ParsingRules
) -> None:
    """D191: a photo whose OCR has no printed URL carries the re-read strip in its payload."""
    _fake_ocr(monkeypatch, _ocr_reading())
    monkeypatch.setattr(helper, "read_url_strip", lambda _straight, _text, _rules, _cfg: STRIP)

    payload = helper._read_photo(b"photo", MAX_PX, OCR_CONFIG, rules, THRESHOLD, RATES)

    assert payload["reading"]["url_strip"] == STRIP


def test_photo_with_printed_url_does_not_re_read_the_strip(
    monkeypatch: pytest.MonkeyPatch, rules: ParsingRules
) -> None:
    """D191: a photo whose OCR already has a printed URL does not re-read the strip."""
    _fake_ocr(monkeypatch, _ocr_reading(printed_url=PRINTED_URL))

    def unexpected(*_args: object) -> str:
        raise AssertionError("read_url_strip must not run when the OCR has a printed URL")

    monkeypatch.setattr(helper, "read_url_strip", unexpected)

    payload = helper._read_photo(b"photo", MAX_PX, OCR_CONFIG, rules, THRESHOLD, RATES)

    assert payload["reading"]["printed_url"] == PRINTED_URL
    assert "url_strip" not in payload["reading"]


@pytest.mark.parametrize("error", [cv2.error("boom"), MemoryError()])
def test_photo_re_read_error_keeps_the_reading_without_a_strip(
    monkeypatch: pytest.MonkeyPatch, rules: ParsingRules, error: Exception
) -> None:
    """D191: a re-read that fails or runs out of memory keeps the reading, without a strip."""
    _fake_ocr(monkeypatch, _ocr_reading())

    def explode(*_args: object) -> str:
        raise error

    monkeypatch.setattr(helper, "read_url_strip", explode)

    payload = helper._read_photo(b"photo", MAX_PX, OCR_CONFIG, rules, THRESHOLD, RATES)

    assert "url_strip" not in payload["reading"]
    assert payload["reading"]["fields"]["ruc_emisor"]["value"] == SYNTHETIC_RUC


FULL_FIELDS = {name: Field(value="x", source="ocr", confidence=0.9) for name in REQUIRED}
SMALL = (100, 300)
UPSCALED = (400, 1200)


def _texts(count: int) -> list[OcrText]:
    """Return ``count`` distinct texts, so a fake parser can tell the reads apart."""
    return [OcrText(lines=((OcrWord(text=f"read{i}", confidence=0.9),),)) for i in range(count)]


def _reading_with(fields: dict[str, Field]) -> Reading:
    """Return a reading with ``fields`` and no URL."""
    return Reading(fields=fields, document_url=None, printed_url=None)


class _Spy:
    """Fake OCR that yields ``readings`` in order and records the reads and the crop calls."""

    def __init__(
        self, monkeypatch: pytest.MonkeyPatch, readings: list[Reading], *, crop_shape: tuple[int, int]
    ) -> None:
        self.calls: list[tuple[np.ndarray, float | None]] = []
        self.psms: list[int | None] = []
        self.crops = 0
        texts = _texts(len(readings))
        by_text = dict(zip(texts, readings, strict=True))
        queue = iter(texts)

        def fake_read(
            image: np.ndarray, _cfg: Ocr, *, timeout_s: float | None = None, psm: int | None = None
        ) -> OcrText:
            self.calls.append((image, timeout_s))
            self.psms.append(psm)
            return next(queue)

        def fake_crop(_gray: np.ndarray) -> np.ndarray:
            self.crops += 1
            return np.full(crop_shape, WHITE, dtype=np.uint8)

        monkeypatch.setattr(
            helper, "load_gray", lambda _data, _max_px: np.full(CANVAS, WHITE, dtype=np.uint8)
        )
        monkeypatch.setattr(helper, "read_invoice_qr", lambda _gray: NO_QR)
        monkeypatch.setattr(helper, "deskew", lambda image: image)
        monkeypatch.setattr(helper, "binarize", lambda image: np.zeros_like(image))
        monkeypatch.setattr(helper, "crop_receipt", fake_crop)
        monkeypatch.setattr(helper, "read_text", fake_read)
        # These tests count the reads of the retry loop: the extra gray anchor read has its own tests.
        monkeypatch.setattr(helper, "find_anchor", lambda _text, _pattern: object())
        monkeypatch.setattr(helper, "parse_ocr", lambda text, _rules: OcrReading(reading=by_text[text]))


def _fields(*names: str) -> Reading:
    """Return a reading with only the required fields ``names``."""
    return _reading_with({n: Field(value=n, source="ocr", confidence=0.9) for n in names})


def test_photo_first_read_with_every_required_field_runs_no_other_read(
    monkeypatch: pytest.MonkeyPatch, rules: ParsingRules
) -> None:
    """D198: a first read that has every required field runs no retry and never crops."""
    spy = _Spy(monkeypatch, [_reading_with(FULL_FIELDS), _reading_with({})], crop_shape=SMALL)

    helper._read_photo(b"photo", MAX_PX, OCR_CONFIG, rules, THRESHOLD, RATES)

    assert len(spy.calls) == 1
    assert spy.calls[0][1] is None
    assert spy.crops == 0


def test_photo_plain_full_read_that_completes_is_kept_without_cropping(
    monkeypatch: pytest.MonkeyPatch, rules: ParsingRules
) -> None:
    """D198: a plain read of the whole photo that has every required field ends the retries."""
    spy = _Spy(monkeypatch, [_reading_with({}), _reading_with(FULL_FIELDS)], crop_shape=SMALL)

    payload = helper._read_photo(b"photo", MAX_PX, OCR_CONFIG, rules, THRESHOLD, RATES)

    assert set(payload["reading"]["fields"]) == set(REQUIRED)
    assert len(spy.calls) == 2
    first_image, first_timeout = spy.calls[0]
    second_image, second_timeout = spy.calls[1]
    assert first_timeout is None
    assert second_timeout is not None
    assert second_timeout <= OCR_CONFIG.timeout_s
    assert not np.array_equal(first_image, second_image)
    assert spy.crops == 0


def test_photo_crop_read_is_the_fallback_when_the_full_reads_miss_fields(
    monkeypatch: pytest.MonkeyPatch, rules: ParsingRules
) -> None:
    """D198: with the plain, upscaled and block-mode reads incomplete, the binarized crop read is kept."""
    spy = _Spy(
        monkeypatch,
        [*[_reading_with({})] * 4, _reading_with(FULL_FIELDS)],
        crop_shape=SMALL,
    )

    payload = helper._read_photo(b"photo", MAX_PX, OCR_CONFIG, rules, THRESHOLD, RATES)

    assert set(payload["reading"]["fields"]) == set(REQUIRED)
    assert [image.shape for image, _ in spy.calls] == [CANVAS, CANVAS, UPSCALED, UPSCALED, SMALL]
    assert spy.crops == 1


def test_photo_crop_with_the_same_shape_adds_no_read(
    monkeypatch: pytest.MonkeyPatch, rules: ParsingRules
) -> None:
    """D198: a crop that keeps the photo's shape is no new candidate: no crop read."""
    spy = _Spy(monkeypatch, [_reading_with({})] * 6, crop_shape=CANVAS)

    helper._read_photo(b"photo", MAX_PX, OCR_CONFIG, rules, THRESHOLD, RATES)

    assert len(spy.calls) == 6
    assert spy.crops == 1


def test_photo_first_read_that_used_the_budget_runs_no_retry(
    monkeypatch: pytest.MonkeyPatch, rules: ParsingRules
) -> None:
    """D198: with less than MIN_RETRY_S left after the first read there is no retry and no crop."""
    spy = _Spy(monkeypatch, [_reading_with({}), _reading_with(FULL_FIELDS)], crop_shape=SMALL)
    ticks: Callable[[], float] = iter((0.0, *[OCR_CONFIG.timeout_s - 0.5] * 2)).__next__
    monkeypatch.setattr(helper.time, "monotonic", ticks)

    payload = helper._read_photo(b"photo", MAX_PX, OCR_CONFIG, rules, THRESHOLD, RATES)

    assert len(spy.calls) == 1
    assert spy.crops == 0
    assert payload["reading"] is None


def test_photo_tied_reads_keep_the_earlier_and_re_read_the_strip_on_its_image(
    monkeypatch: pytest.MonkeyPatch, rules: ParsingRules
) -> None:
    """D198, D200: ties keep the earlier reading, filled from the others, and the strip gets its image.

    The earlier reading's field comes first; ``serie`` and ``numero`` come from different reads, so
    neither is filled.
    """
    one, *others = sorted(REQUIRED)[:6]
    spy = _Spy(
        monkeypatch,
        [_fields(one), *(_fields(name) for name in others), _fields(), _fields()],
        crop_shape=SMALL,
    )
    strip_images: list[np.ndarray] = []

    def fake_strip(image: np.ndarray, *_args: object) -> str:
        strip_images.append(image)
        return STRIP

    monkeypatch.setattr(helper, "read_url_strip", fake_strip)

    payload = helper._read_photo(b"photo", MAX_PX, OCR_CONFIG, rules, THRESHOLD, RATES)

    assert len(spy.calls) == 8
    assert list(payload["reading"]["fields"]) == [one, "ruc_emisor", "tipo", "total"]
    assert [image.shape for image in strip_images] == [CANVAS]


def test_photo_better_crop_reading_re_reads_the_strip_on_the_crop(
    monkeypatch: pytest.MonkeyPatch, rules: ParsingRules
) -> None:
    """D198: when the crop reading is kept, the strip re-read gets the deskewed crop."""
    spy = _Spy(
        monkeypatch,
        [*[_fields()] * 4, _fields(sorted(REQUIRED)[0]), *[_fields()] * 3],
        crop_shape=SMALL,
    )
    strip_images: list[np.ndarray] = []

    def fake_strip(image: np.ndarray, *_args: object) -> str:
        strip_images.append(image)
        return STRIP

    monkeypatch.setattr(helper, "read_url_strip", fake_strip)

    helper._read_photo(b"photo", MAX_PX, OCR_CONFIG, rules, THRESHOLD, RATES)

    assert len(spy.calls) == 8
    assert [image.shape for image in strip_images] == [SMALL]


def test_photo_upscaled_read_that_completes_is_kept_and_the_strip_gets_the_upscaled_image(
    monkeypatch: pytest.MonkeyPatch, rules: ParsingRules
) -> None:
    """D198: a complete upscaled read is kept without cropping; the strip gets the upscaled image it read."""
    spy = _Spy(
        monkeypatch, [_reading_with({}), _reading_with({}), _reading_with(FULL_FIELDS)], crop_shape=SMALL
    )
    strip_images: list[np.ndarray] = []

    def fake_strip(image: np.ndarray, *_args: object) -> str:
        strip_images.append(image)
        return STRIP

    monkeypatch.setattr(helper, "read_url_strip", fake_strip)

    payload = helper._read_photo(b"photo", MAX_PX, OCR_CONFIG, rules, THRESHOLD, RATES)

    assert set(payload["reading"]["fields"]) == set(REQUIRED)
    assert len(spy.calls) == 3
    assert spy.calls[2][0].shape == (2 * CANVAS[0], 2 * CANVAS[1])
    assert spy.crops == 0
    assert [image.shape for image in strip_images] == [UPSCALED]


def test_photo_block_mode_read_of_the_upscaled_photo_is_kept_without_cropping(
    monkeypatch: pytest.MonkeyPatch, rules: ParsingRules
) -> None:
    """D198: with the first three reads incomplete, the block-mode read of the upscaled photo is kept."""
    spy = _Spy(monkeypatch, [*[_reading_with({})] * 3, _reading_with(FULL_FIELDS)], crop_shape=SMALL)

    payload = helper._read_photo(b"photo", MAX_PX, OCR_CONFIG, rules, THRESHOLD, RATES)

    assert set(payload["reading"]["fields"]) == set(REQUIRED)
    assert len(spy.calls) == 4
    assert spy.psms == [None, None, None, helper.RETRY_PSM]
    assert spy.calls[3][0] is spy.calls[2][0]
    assert spy.crops == 0


def _without(*names: str) -> Reading:
    """Return a reading with every required field except ``names``, each valued with its own name."""
    return _fields(*(name for name in REQUIRED if name not in names))


def test_photo_retries_fill_gaps_across_reads(monkeypatch: pytest.MonkeyPatch, rules: ParsingRules) -> None:
    """D200: #41's shape: the date comes from the fourth read, the number from the first."""
    first = _reading_with(
        {
            **_without("fecha_emision").fields,
            "serie": Field(value="first-serie", source="ocr", confidence=0.9),
        }
    )
    fourth = _reading_with(
        {
            **_without("serie", "numero").fields,
            "fecha_emision": Field(value="fourth-fecha", source="ocr", confidence=0.9),
        }
    )
    spy = _Spy(
        monkeypatch,
        [first, _fields("ruc_emisor", "tipo"), _fields("ruc_emisor", "tipo"), fourth],
        crop_shape=SMALL,
    )

    payload = helper._read_photo(b"photo", MAX_PX, OCR_CONFIG, rules, THRESHOLD, RATES)

    fields = payload["reading"]["fields"]
    assert set(fields) == set(REQUIRED)
    assert fields["fecha_emision"]["value"] == "fourth-fecha"
    assert fields["serie"]["value"] == "first-serie"
    assert len(spy.calls) == 4
    assert spy.crops == 0


def test_photo_retries_stop_once_the_fills_leave_nothing_missing(
    monkeypatch: pytest.MonkeyPatch, rules: ParsingRules
) -> None:
    """D200: two reads that each supply one gap complete the first read, so no fourth read runs."""
    spy = _Spy(
        monkeypatch,
        [_without("fecha_emision", "total"), _fields("total"), _fields("fecha_emision")],
        crop_shape=SMALL,
    )

    payload = helper._read_photo(b"photo", MAX_PX, OCR_CONFIG, rules, THRESHOLD, RATES)

    assert set(payload["reading"]["fields"]) == set(REQUIRED)
    assert len(spy.calls) == 3


def _with_numero(confidence: float) -> Reading:
    """Return a reading with every required field at 0.9 except número, at ``confidence``."""
    numero = Field(value="numero", source="ocr", confidence=confidence)
    return _reading_with({**FULL_FIELDS, "numero": numero})


def test_photo_doubtful_field_runs_the_next_candidates_and_a_later_read_wins_it(
    monkeypatch: pytest.MonkeyPatch, rules: ParsingRules
) -> None:
    """D216: a required field at 0.18 is retried; a later read with it at 0.9 wins that field."""
    spy = _Spy(monkeypatch, [_with_numero(0.18), _with_numero(0.3), _with_numero(0.9)], crop_shape=SMALL)

    payload = helper._read_photo(b"photo", MAX_PX, OCR_CONFIG, rules, THRESHOLD, RATES)

    assert len(spy.calls) == 3
    assert payload["reading"]["fields"]["numero"]["confidence"] == 0.9


def test_photo_first_read_at_or_above_the_threshold_runs_no_retry(
    monkeypatch: pytest.MonkeyPatch, rules: ParsingRules
) -> None:
    """D216: every required field at or above the threshold ends the reads after the first."""
    spy = _Spy(monkeypatch, [_with_numero(THRESHOLD), _reading_with({})], crop_shape=SMALL)

    helper._read_photo(b"photo", MAX_PX, OCR_CONFIG, rules, THRESHOLD, RATES)

    assert len(spy.calls) == 1
    assert spy.crops == 0


def test_photo_doubtful_field_the_qr_gives_runs_no_retry(
    monkeypatch: pytest.MonkeyPatch, rules: ParsingRules
) -> None:
    """D216: a field the QR gives does not trigger a retry, whatever its OCR confidence."""
    spy = _Spy(monkeypatch, [_with_numero(0.05), _reading_with({})], crop_shape=SMALL)
    _fake_qr(monkeypatch, "numero")

    helper._read_photo(b"photo", MAX_PX, OCR_CONFIG, rules, THRESHOLD, RATES)

    assert len(spy.calls) == 1


def test_photo_doubtful_field_retries_stop_at_the_budget(
    monkeypatch: pytest.MonkeyPatch, rules: ParsingRules
) -> None:
    """D216: a doubtful field gets no retry once less than MIN_RETRY_S of the budget is left."""
    spy = _Spy(monkeypatch, [_with_numero(0.18), _with_numero(0.9)], crop_shape=SMALL)
    spent = OCR_CONFIG.timeout_s - helper.STRIP_TIMEOUT_S - helper.MIN_RETRY_S / 2
    _clock(monkeypatch, 0.0, spent)

    payload = helper._read_photo(b"photo", MAX_PX, OCR_CONFIG, rules, THRESHOLD, RATES)

    assert len(spy.calls) == 1
    assert payload["reading"]["fields"]["numero"]["confidence"] == 0.18


def test_photo_field_no_read_has_stays_missing(monkeypatch: pytest.MonkeyPatch, rules: ParsingRules) -> None:
    """D200: with no read having fecha_emision, the payload lacks only that field."""
    spy = _Spy(monkeypatch, [_without("fecha_emision")] * 8, crop_shape=SMALL)

    payload = helper._read_photo(b"photo", MAX_PX, OCR_CONFIG, rules, THRESHOLD, RATES)

    assert set(payload["reading"]["fields"]) == set(REQUIRED) - {"fecha_emision"}
    assert len(spy.calls) == 8


@pytest.mark.parametrize(
    ("long_side", "expected_long_side"),
    [(3000, 4000), (4000, None), (5000, None)],
)
def test_upscaled_candidate_is_capped_at_the_maximum_side(
    long_side: int, expected_long_side: int | None
) -> None:
    """D198: a 3000 px photo is upscaled by 4000/3000; one of 4000 px or more gets no upscaled read."""
    straight = np.full((100, long_side), WHITE, dtype=np.uint8)

    candidates = list(helper._upscaled_candidates(straight))

    if expected_long_side is None:
        assert candidates == []
    else:
        (upscaled, deskewed, psm), (block, block_deskewed, block_psm) = candidates
        assert upscaled.shape == (round(100 * 4000 / 3000), expected_long_side)
        assert deskewed is upscaled
        assert psm is None
        assert block is upscaled
        assert block_deskewed is upscaled
        assert block_psm == helper.RETRY_PSM


def _fake_qr(monkeypatch: pytest.MonkeyPatch, *names: str) -> None:
    """Make the QR reading of the photo carry the required fields ``names``."""
    reading = Reading(
        fields={n: Field(value=n, source="qr", confidence=1.0) for n in names},
        document_url=None,
        printed_url=None,
    )
    hit = QrHit(reading=reading, variant="original", decoder="zxing")
    monkeypatch.setattr(helper, "read_invoice_qr", lambda _gray: QrRead(hit, "decoded", ()))


def test_photo_first_read_missing_only_what_the_qr_has_runs_no_retry(
    monkeypatch: pytest.MonkeyPatch, rules: ParsingRules
) -> None:
    """D198: a field the QR reading has is not missing, so the first read needs no retry."""
    others = sorted(set(REQUIRED) - {"ruc_emisor"})
    spy = _Spy(monkeypatch, [_fields(*others), _reading_with(FULL_FIELDS)], crop_shape=SMALL)
    _fake_qr(monkeypatch, "ruc_emisor")

    helper._read_photo(b"photo", MAX_PX, OCR_CONFIG, rules, THRESHOLD, RATES)

    assert len(spy.calls) == 1


def test_photo_retry_is_judged_with_the_qr_reading_and_the_ocr_one_is_kept(
    monkeypatch: pytest.MonkeyPatch, rules: ParsingRules
) -> None:
    """D198: with the QR having ruc_emisor, a first read missing it and total loses to a full read."""
    others = sorted(set(REQUIRED) - {"ruc_emisor", "total"})
    spy = _Spy(monkeypatch, [_fields(*others), _reading_with(FULL_FIELDS)], crop_shape=SMALL)
    _fake_qr(monkeypatch, "ruc_emisor")

    payload = helper._read_photo(b"photo", MAX_PX, OCR_CONFIG, rules, THRESHOLD, RATES)

    assert len(spy.calls) == 2
    assert payload["reading"]["fields"]["total"]["value"] == FULL_FIELDS["total"].value


def _clock(monkeypatch: pytest.MonkeyPatch, *ticks: float) -> None:
    """Make ``time.monotonic`` return ``ticks`` in order, then the last one forever."""
    monkeypatch.setattr(helper.time, "monotonic", chain(ticks, repeat(ticks[-1])).__next__)


def test_photo_retries_keep_the_strip_timeout_out_of_the_budget(
    monkeypatch: pytest.MonkeyPatch, rules: ParsingRules
) -> None:
    """D198: the retries leave STRIP_TIMEOUT_S of ocr.timeout_s for the strip re-read."""
    spy = _Spy(monkeypatch, [_reading_with({}), _reading_with(FULL_FIELDS)], crop_shape=SMALL)
    spent = OCR_CONFIG.timeout_s - helper.STRIP_TIMEOUT_S - helper.MIN_RETRY_S / 2
    _clock(monkeypatch, 0.0, spent)

    helper._read_photo(b"photo", MAX_PX, OCR_CONFIG, rules, THRESHOLD, RATES)

    assert len(spy.calls) == 1


def test_photo_candidate_build_time_is_not_handed_to_the_read(
    monkeypatch: pytest.MonkeyPatch, rules: ParsingRules
) -> None:
    """D198: time left is checked again once a candidate is built; a build that used it runs no read."""
    spy = _Spy(monkeypatch, [_reading_with({}), _reading_with(FULL_FIELDS)], crop_shape=SMALL)
    budget = OCR_CONFIG.timeout_s - helper.STRIP_TIMEOUT_S
    _clock(monkeypatch, 0.0, 0.0, budget - helper.MIN_RETRY_S / 2)

    helper._read_photo(b"photo", MAX_PX, OCR_CONFIG, rules, THRESHOLD, RATES)

    assert len(spy.calls) == 1


def test_photo_failed_crop_adds_no_read(monkeypatch: pytest.MonkeyPatch, rules: ParsingRules) -> None:
    """D198: a crop that raises cv2.error yields no candidate: no crop read."""
    spy = _Spy(monkeypatch, [_reading_with({})] * 6, crop_shape=SMALL)

    def explode(_gray: np.ndarray) -> np.ndarray:
        raise cv2.error("crop")

    monkeypatch.setattr(helper, "crop_receipt", explode)

    helper._read_photo(b"photo", MAX_PX, OCR_CONFIG, rules, THRESHOLD, RATES)

    assert len(spy.calls) == 6


def test_photo_crop_that_cannot_be_binarized_still_reads_the_plain_crop(
    monkeypatch: pytest.MonkeyPatch, rules: ParsingRules
) -> None:
    """D198: when binarizing the crop fails, the plain crop is still read and kept."""
    spy = _Spy(monkeypatch, [*[_reading_with({})] * 4, _reading_with(FULL_FIELDS)], crop_shape=SMALL)

    def binarize(image: np.ndarray) -> np.ndarray:
        if image.shape == SMALL:
            raise MemoryError
        return np.zeros_like(image)

    monkeypatch.setattr(helper, "binarize", binarize)

    payload = helper._read_photo(b"photo", MAX_PX, OCR_CONFIG, rules, THRESHOLD, RATES)

    assert set(payload["reading"]["fields"]) == set(REQUIRED)
    assert [image.shape for image, _ in spy.calls][-1] == SMALL
    assert len(spy.calls) == 5


def test_photo_retry_read_that_runs_out_of_memory_is_skipped(
    monkeypatch: pytest.MonkeyPatch, rules: ParsingRules
) -> None:
    """D198: a retry read raising MemoryError is skipped and the next candidate is read."""
    spy = _Spy(monkeypatch, [_reading_with({}), _reading_with(FULL_FIELDS)], crop_shape=SMALL)
    spy_read = helper.read_text
    reads = 0

    def flaky_read(image: np.ndarray, cfg: Ocr, **overrides: Any) -> OcrText:
        nonlocal reads
        reads += 1
        if reads == 2:
            raise MemoryError
        return spy_read(image, cfg, **overrides)

    monkeypatch.setattr(helper, "read_text", flaky_read)

    payload = helper._read_photo(b"photo", MAX_PX, OCR_CONFIG, rules, THRESHOLD, RATES)

    assert set(payload["reading"]["fields"]) == set(REQUIRED)
    assert reads == 3
    assert [image.shape for image, _ in spy.calls] == [CANVAS, UPSCALED]


DOUBTFUL = THRESHOLD - 0.1


def _amounts_reading(igv: str, *, without: str | None = None) -> Reading:
    """Return a reading with the amount trio at DOUBTFUL and the rest at 1.0, minus ``without``."""
    fields = {name: Field(value="x", source="ocr", confidence=1.0) for name in REQUIRED}
    fields["ruc_emisor"] = Field(value=SYNTHETIC_RUC, source="ocr", confidence=1.0)
    for name, value in (("total", "118.00"), ("base", "100.00"), ("igv", igv)):
        fields[name] = Field(value=value, source="ocr", confidence=DOUBTFUL)
    if without is not None:
        del fields[without]
    return _reading_with(fields)


def _run_retries(first: Reading, qr: Reading | None, candidate: Reading | None) -> tuple[int, Reading | None]:
    """Run `_retries` on ``first`` and ``qr``; return the candidate reads made and the reading kept.

    Each candidate read gives ``candidate`` (or nothing when it is ``None``).
    """
    calls: list[float] = []

    def read_image(
        _image: np.ndarray, left: float, _psm: int | None
    ) -> tuple[OcrText | None, Reading | None]:
        calls.append(left)
        return (None, None) if candidate is None else (OCR_TEXT, candidate)

    image = np.full(CANVAS, WHITE, dtype=np.uint8)
    candidates = iter([(image, image, None)] * 3)
    _text, kept, _image = helper._retries(
        candidates,
        read_image,
        time.monotonic() + 100,
        (OCR_TEXT, first, image),
        qr,
        partial(helper._needs_retry, qr=qr, threshold=THRESHOLD, rates=RATES),
    )
    return len(calls), kept


def _retry_calls(first: Reading) -> int:
    """Run `_retries` on ``first`` with no QR and return how many candidate reads it made."""
    return _run_retries(first, None, None)[0]


def test_retries_amounts_corroborated_by_the_rate_run_no_candidate_read() -> None:
    """D217: total, base and igv below the threshold but agreeing at 18% are confirmed, so no retry runs."""
    assert _retry_calls(_amounts_reading("18.00")) == 0


def test_retries_amounts_that_disagree_still_run_a_candidate_read() -> None:
    """D217: the same amounts with an igv that does not agree stay doubtful, so a retry runs."""
    assert _retry_calls(_amounts_reading("17.00")) >= 1


def test_retries_first_read_missing_a_required_field_runs_a_candidate_read() -> None:
    """D217: a first read missing ruc_emisor still retries, whatever the corroboration."""
    assert _retry_calls(_amounts_reading("18.00", without="ruc_emisor")) >= 1


def _sure_reading(**amounts: str) -> Reading:
    """Return a reading with every required field at 1.0 and the ``amounts`` given at 1.0."""
    fields = {name: Field(value="x", source="ocr", confidence=1.0) for name in REQUIRED}
    fields["ruc_emisor"] = Field(value=SYNTHETIC_RUC, source="ocr", confidence=1.0)
    for name, value in amounts.items():
        fields[name] = Field(value=value, source="ocr", confidence=1.0)
    return _reading_with(fields)


def test_retries_total_and_igv_off_every_rate_without_base_run_a_candidate_read() -> None:
    """D224: every required field sure, total and igv read, base missing and not derivable: a retry runs."""
    assert _retry_calls(_sure_reading(total="118.00", igv="5.00")) >= 1


def test_retries_total_igv_and_base_that_agree_run_no_candidate_read() -> None:
    """D224: the same reading with base read and the trio agreeing at 18% runs no retry."""
    assert _retry_calls(_sure_reading(total="118.00", igv="18.00", base="100.00")) == 0


def test_retries_without_base_and_igv_run_no_candidate_read() -> None:
    """D224: every required field sure and neither base nor igv read is not half read: no retry."""
    assert _retry_calls(_sure_reading(total="118.00")) == 0


def test_retries_qr_total_and_igv_that_derive_a_base_run_no_candidate_read() -> None:
    """D224: every required field sure, and a QR total and igv that derive a base at 18%: no retry."""
    qr_fields = {
        "total": Field(value="118.00", source="qr", confidence=1.0),
        "igv": Field(value="18.00", source="qr", confidence=1.0),
    }
    calls, _kept = _run_retries(_sure_reading(total="118.00"), _reading_with(qr_fields), None)
    assert calls == 0


QR_TOTAL = "46.50"
OCR_TOTAL = "45.50"


def _qr_total(confidence: float, flag: Flag | None) -> Reading:
    """Return a QR reading whose only field is ``total`` 46.50."""
    field = Field(value=QR_TOTAL, source="qr", confidence=confidence, flag=flag)
    return _reading_with({"total": field})


def _ocr_with_total(value: str, confidence: float) -> Reading:
    """Return an OCR reading with every required field at 1.0 and ``total`` as given."""
    fields = {name: Field(value="x", source="ocr", confidence=1.0) for name in REQUIRED}
    fields["ruc_emisor"] = Field(value=SYNTHETIC_RUC, source="ocr", confidence=1.0)
    fields["total"] = Field(value=value, source="ocr", confidence=confidence)
    return _reading_with(fields)


def test_retries_total_the_inferred_qr_disagrees_on_is_retried_and_the_better_read_wins() -> None:
    """D217: an inferred QR total does not decide the field: a doubtful OCR total is retried and replaced."""
    candidate = _ocr_with_total(QR_TOTAL, 0.95)

    calls, kept = _run_retries(_ocr_with_total(OCR_TOTAL, DOUBTFUL), _qr_total(0.9, "inferred"), candidate)

    assert calls == 1
    assert kept is not None
    assert kept.fields["total"].value == QR_TOTAL


def test_retries_total_the_trusted_qr_gives_runs_no_candidate_read() -> None:
    """D217, D227: a QR total that is not inferred, on a QR whose date matches, decides total: no retry."""
    qr = _qr_total(1.0, None)
    qr_fields = {**qr.fields, "fecha_emision": Field(value="x", source="qr", confidence=1.0)}
    candidate = _ocr_with_total(QR_TOTAL, 0.95)

    calls, _kept = _run_retries(_ocr_with_total(OCR_TOTAL, DOUBTFUL), _reading_with(qr_fields), candidate)

    assert calls == 0


def test_retries_total_a_qr_matched_only_by_ruc_disagrees_on_is_retried_and_the_better_read_wins() -> None:
    """D227: a QR agreeing only on the RUC does not decide total, so it is retried and replaced."""
    qr_fields = {
        "ruc_emisor": Field(value=SYNTHETIC_RUC, source="qr", confidence=1.0),
        "total": Field(value=QR_TOTAL, source="qr", confidence=1.0),
    }
    candidate = _ocr_with_total(QR_TOTAL, 0.95)

    calls, kept = _run_retries(_ocr_with_total(OCR_TOTAL, DOUBTFUL), _reading_with(qr_fields), candidate)

    assert calls >= 1
    assert kept is not None
    assert kept.fields["total"].value == QR_TOTAL


def test_retries_amounts_a_trusted_qr_total_confirms_run_no_candidate_read() -> None:
    """D217: a trusted QR total of 118.00 decides total; base and igv agree at 18%, so no retry."""
    first = _amounts_reading("18.00")
    qr = Reading(fields={"total": Field(value="118.00", source="qr", confidence=1.0)}, document_url=None)

    calls, _kept = _run_retries(first, qr, _amounts_reading("18.00"))

    assert calls == 0


QR_URL_PATH = "/consulta?doc_serie=F001"
OCR_SERIE = "F002"
QR_SERIE = "F001"


def _qr_read_on(host: str) -> QrRead:
    """A decoded read whose URL is on ``host``."""
    return QrRead(_qr_hit_on(host), "decoded", ())


def _qr_hit_on(host: str) -> Any:
    """Return a QR hit whose reading gives serie F001 and a document URL on ``host``."""
    reading = Reading(
        fields={"serie": Field(value=QR_SERIE, source="qr", confidence=1.0)},
        document_url=f"https://{host}{QR_URL_PATH}",
    )
    return QrHit(reading=reading, variant="original", decoder="zxing")


def _text_reading(source: str) -> Reading:
    """Return a reading with every required field at 0.9, ``serie`` F002, as read by ``source``."""
    fields = {name: Field(value="x", source=source, confidence=0.9) for name in REQUIRED}
    fields["serie"] = Field(value=OCR_SERIE, source=source, confidence=0.9)
    return _reading_with(fields)


URL_TRUST_CASES = [
    pytest.param("example.com", OCR_SERIE, "conflict", id="unlisted-host-keeps-the-text"),
    pytest.param("sy.ecomprobantes.pe", QR_SERIE, None, id="listed-host-wins"),
]


@pytest.mark.parametrize(("host", "value", "flag"), URL_TRUST_CASES)
def test_photo_qr_url_host_decides_whether_the_qr_beats_the_ocr(
    monkeypatch: pytest.MonkeyPatch, rules: ParsingRules, host: str, value: str, flag: str | None
) -> None:
    """D217: a QR URL on a host outside qr_url_hosts never overrides a different OCR value."""
    _fake_ocr(monkeypatch, _text_reading("ocr"))
    monkeypatch.setattr(helper, "read_url_strip", lambda *_args: None)
    monkeypatch.setattr(helper, "read_invoice_qr", lambda _gray: _qr_read_on(host))

    payload = helper._read_photo(b"photo", MAX_PX, OCR_CONFIG, rules, THRESHOLD, RATES)

    serie = payload["reading"]["fields"]["serie"]
    assert (serie["value"], serie["flag"]) == (value, flag)


@pytest.mark.parametrize(("host", "value", "flag"), URL_TRUST_CASES)
def test_pdf_qr_url_host_decides_whether_the_qr_beats_the_text_layer(
    monkeypatch: pytest.MonkeyPatch, rules: ParsingRules, host: str, value: str, flag: str | None
) -> None:
    """D217: a QR URL on a host outside qr_url_hosts never overrides a different PDF text value."""
    options = helper._Options(
        max_px=MAX_PX,
        max_bytes=1,
        ocr=OCR_CONFIG,
        rules=rules,
        review_threshold=THRESHOLD,
        igv_rates=RATES,
        kind="pdf",
        max_pdf_pages=1,
        pdf_min_text_chars=1,
    )
    monkeypatch.setattr(helper, "document_pages", lambda _document: ["layer text"])
    monkeypatch.setattr(helper, "render_gray", lambda _document, _max_px: np.full(CANVAS, WHITE, np.uint8))
    monkeypatch.setattr(helper, "read_invoice_qr", lambda _gray: _qr_read_on(host))
    monkeypatch.setattr(helper, "_pdf_reading", lambda _layer, _rules: _text_reading("pdf"))

    payload = helper._pdf_payload(object(), options)

    serie = payload["reading"]["fields"]["serie"]
    assert (serie["value"], serie["flag"]) == (value, flag)


def test_passes_hold_the_one_read_of_a_complete_first_read(
    monkeypatch: pytest.MonkeyPatch, rules: ParsingRules
) -> None:
    """R-2.16: a complete first read reports one pass with the fields read and its time."""
    _fake_ocr(monkeypatch, _reading_with(FULL_FIELDS))

    payload = helper._read_photo(b"photo", MAX_PX, OCR_CONFIG, rules, THRESHOLD, RATES)

    [only] = payload["passes"]
    assert only["fields"] == payload["reading"]["fields"]
    assert isinstance(only["ms"], int)
    assert isinstance(payload["ms"], int)


def test_passes_hold_every_retry_with_its_psm(monkeypatch: pytest.MonkeyPatch, rules: ParsingRules) -> None:
    """R-2.16: five empty reads then a full one report six passes in order."""
    _Spy(monkeypatch, [*[_reading_with({})] * 5, _reading_with(FULL_FIELDS)], crop_shape=SMALL)

    payload = helper._read_photo(b"photo", MAX_PX, OCR_CONFIG, rules, THRESHOLD, RATES)

    assert [entry["psm"] for entry in payload["passes"]] == [None, None, None, 6, None, None]
    assert payload["passes"][2]["size"] == [UPSCALED[1], UPSCALED[0]]


def test_passes_hold_no_name_the_ocr_read(monkeypatch: pytest.MonkeyPatch, rules: ParsingRules) -> None:
    """R-2.16: the issuer and buyer names OCR read are not in the passes."""
    hints = {
        name: Field(value=f"synthetic {name}", source="ocr", confidence=0.9)
        for name in ("nombre_emisor", "nombre_adq")
    }
    _fake_ocr(monkeypatch, _reading_with({**FULL_FIELDS, **hints}))

    payload = helper._read_photo(b"photo", MAX_PX, OCR_CONFIG, rules, THRESHOLD, RATES)

    assert "synthetic nombre" not in json.dumps(payload["passes"])


def test_a_scanned_pdf_reports_its_one_ocr_read(monkeypatch: pytest.MonkeyPatch, rules: ParsingRules) -> None:
    """BR-R04, D277: a PDF page read by OCR reports that read, so its RUCs can be compared."""
    _fake_ocr(monkeypatch, _reading_with(FULL_FIELDS))
    monkeypatch.setattr(helper, "document_pages", lambda _document: [""])
    monkeypatch.setattr(helper, "render_gray", lambda _document, _max_px: np.full(CANVAS, WHITE, np.uint8))
    options = helper._parse_arguments([*_tuning_argv("0.8", "0.18"), "pdf", "5", "40"])
    assert options is not None

    payload = helper._pdf_payload(object(), options)

    [only] = payload["passes"]
    assert only["fields"] == payload["reading"]["fields"]


def test_passes_are_not_reported_for_an_unreadable_pdf(
    monkeypatch: pytest.MonkeyPatch, rules: ParsingRules
) -> None:
    """R-2.16: a PDF that cannot be opened has no passes."""
    _fake_qr(monkeypatch)

    def unreadable(_data: bytes, _max_pages: int) -> Any:
        raise ValueError("synthetic")

    monkeypatch.setattr(helper, "open_pdf", unreadable)
    options = helper._parse_arguments([*_tuning_argv("0.8", "0.18"), "pdf", "5", "40"])
    assert options is not None

    assert "passes" not in helper._read_invoice(b"%PDF-", options)


def _refuse_warp(*_args: object, **_kwargs: object) -> np.ndarray:
    raise AssertionError("no tilted view may be built")


def test_photo_complete_first_read_builds_no_tilted_view(
    monkeypatch: pytest.MonkeyPatch, rules: ParsingRules
) -> None:
    """D249: a first read that is complete and sure never turns the photo."""
    _Spy(monkeypatch, [_reading_with(FULL_FIELDS)], crop_shape=SMALL)
    monkeypatch.setattr(helper.cv2, "warpAffine", _refuse_warp)

    payload = helper._read_photo(b"photo", MAX_PX, OCR_CONFIG, rules, THRESHOLD, RATES)

    assert set(payload["reading"]["fields"]) == set(REQUIRED)


def test_photo_tilted_views_are_read_last_and_positive_first(
    monkeypatch: pytest.MonkeyPatch, rules: ParsingRules
) -> None:
    """D249: the tilted views follow the crop reads, turned one way and then the other."""
    spy = _Spy(monkeypatch, [_reading_with({})] * 8, crop_shape=SMALL)
    angles: list[float] = []
    real_matrix = helper.cv2.getRotationMatrix2D

    def matrix(centre: tuple[float, float], angle: float, scale: float) -> np.ndarray:
        angles.append(angle)
        return real_matrix(centre, angle, scale)

    monkeypatch.setattr(helper.cv2, "getRotationMatrix2D", matrix)

    helper._read_photo(b"photo", MAX_PX, OCR_CONFIG, rules, THRESHOLD, RATES)

    shapes = [image.shape for image, _ in spy.calls]
    assert shapes == [CANVAS, CANVAS, UPSCALED, UPSCALED, SMALL, SMALL, CANVAS, CANVAS]
    assert spy.psms == [None, None, None, helper.RETRY_PSM, None, None, None, None]
    assert angles == [helper.TILT_DEGREES, -helper.TILT_DEGREES]


def test_photo_field_only_a_tilted_read_gives_is_filled(
    monkeypatch: pytest.MonkeyPatch, rules: ParsingRules
) -> None:
    """D249: a required field only a tilted view reads is in the result."""
    missing = _without("fecha_emision")
    _Spy(monkeypatch, [*[missing] * 6, _fields("fecha_emision"), missing], crop_shape=SMALL)

    payload = helper._read_photo(b"photo", MAX_PX, OCR_CONFIG, rules, THRESHOLD, RATES)

    assert payload["reading"]["fields"]["fecha_emision"]["value"] == "fecha_emision"


@pytest.mark.parametrize("name", ["total", "base", "service_charge"])
def test_photo_surer_tilted_read_replaces_no_value(
    monkeypatch: pytest.MonkeyPatch, rules: ParsingRules, name: str
) -> None:
    """D249: a tilted read, however sure, never replaces or flags a value an earlier read gave."""
    first = _with(name, "10.00", 0.8)
    tilted = _with(name, "20.00", 0.99)
    _Spy(monkeypatch, [*[first] * 6, tilted, tilted], crop_shape=SMALL)

    payload = helper._read_photo(b"photo", MAX_PX, OCR_CONFIG, rules, THRESHOLD, RATES)

    field = payload["reading"]["fields"][name]
    assert (field["value"], field.get("flag")) == ("10.00", None)


def test_photo_complete_tilted_read_fills_only_and_keeps_the_strip_image(
    monkeypatch: pytest.MonkeyPatch, rules: ParsingRules
) -> None:
    """D249: a tilted read with every field fills the gap, and the strip still gets the untilted photo."""
    buyer = Field(value="first-buyer", source="ocr", confidence=0.8)
    other = Field(value="tilted-buyer", source="ocr", confidence=0.99)
    missing = replace(
        _reading_with({**_without("serie", "numero").fields, "num_doc_adq": buyer}), printed_url="first-url"
    )
    tilted = replace(_reading_with({**FULL_FIELDS, "num_doc_adq": other}), printed_url="tilted-url")
    spy = _Spy(monkeypatch, [*[missing] * 6, tilted], crop_shape=SMALL)
    strip_images: list[np.ndarray] = []

    def fake_strip(image: np.ndarray, *_args: object) -> str:
        strip_images.append(image)
        return STRIP

    monkeypatch.setattr(helper, "read_url_strip", fake_strip)

    payload = helper._read_photo(b"photo", MAX_PX, OCR_CONFIG, rules, THRESHOLD, RATES)

    fields = payload["reading"]["fields"]
    assert (fields["serie"]["value"], fields["total"]["value"]) == ("x", "total")
    assert fields["num_doc_adq"]["value"] == "first-buyer"
    assert payload["reading"]["printed_url"] == "first-url"
    assert len(spy.calls) == 7
    assert strip_images == []  # the first read printed its URL, and no tilted read replaces that


@pytest.mark.parametrize(
    ("read", "taken"),
    [
        (("serie", "numero"), {"serie", "numero"}),
        (("serie",), set()),
    ],
)
def test_tilted_serie_and_numero_come_as_a_pair(read: tuple[str, ...], taken: set[str]) -> None:
    """D212, D249: half a pair from a tilted read is not taken."""
    reading = _without("serie", "numero")

    filled = helper._with_views(reading, [_fields(*read)], None)

    assert set(filled.fields) - set(reading.fields) == taken


def test_tilted_pair_that_contradicts_a_read_half_is_not_taken() -> None:
    """D212, D249: a tilted read with another ``serie`` gives neither ``numero`` nor ``tipo``."""
    reading = _without("numero", "tipo")
    other = Field(value="other-serie", source="ocr", confidence=0.99)
    read = _reading_with({**_fields("numero", "tipo").fields, "serie": other})

    assert helper._with_views(reading, [read], None) == reading


def _with(name: str, value: str, confidence: float) -> Reading:
    """Return a reading that misses ``fecha_emision``, so the views are read, with ``name`` as given."""
    field = Field(value=value, source="ocr", confidence=confidence)
    return _reading_with({**_without("fecha_emision").fields, name: field})


def test_tilted_views_keep_the_shape_with_white_corners() -> None:
    """D249: a turned dark photo keeps its shape and is white outside."""
    straight = np.zeros((100, 300), dtype=np.uint8)

    views = [image for image, _, _ in helper._tilted_candidates(straight)]

    assert [view.shape for view in views] == [straight.shape] * 2
    for view in views:
        assert [view[0, 0], view[0, -1], view[-1, 0], view[-1, -1]] == [WHITE] * 4


def test_tilted_view_that_fails_is_skipped(monkeypatch: pytest.MonkeyPatch) -> None:
    """D249: a warp that raises drops that view only."""
    straight = np.tile(np.arange(300, dtype=np.uint8), (100, 1))
    _, (second, _, _) = helper._tilted_candidates(straight)
    real_warp = helper.cv2.warpAffine
    failures = iter([True, False])

    def warp(*args: object, **kwargs: object) -> np.ndarray:
        if next(failures):
            raise cv2.error("warp")
        return real_warp(*args, **kwargs)

    monkeypatch.setattr(helper.cv2, "warpAffine", warp)

    views = [image for image, _, _ in helper._tilted_candidates(straight)]

    assert len(views) == 1
    assert np.array_equal(views[0], second)


def test_photo_budget_spent_after_the_crop_reads_no_tilted_view(
    monkeypatch: pytest.MonkeyPatch, rules: ParsingRules
) -> None:
    """D198, D249: with less than MIN_RETRY_S left after the crop reads, no tilted view is built."""
    spy = _Spy(monkeypatch, [_reading_with({})] * 8, crop_shape=SMALL)
    now = [0.0]
    read = helper.read_text

    def late_read(*args: object, **kwargs: object) -> OcrText | None:
        result = read(*args, **kwargs)
        if len(spy.calls) == 6:
            now[0] = OCR_CONFIG.timeout_s - 0.5
        return result

    monkeypatch.setattr(helper, "read_text", late_read)
    monkeypatch.setattr(helper.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(helper.cv2, "warpAffine", _refuse_warp)

    helper._read_photo(b"photo", MAX_PX, OCR_CONFIG, rules, THRESHOLD, RATES)

    assert len(spy.calls) == 6


@pytest.mark.parametrize(
    ("reading", "view", "added"),
    [
        (_without("tipo"), _fields("tipo"), set()),
        (_without("tipo"), _fields("tipo", "serie", "numero"), {"tipo"}),
        (
            _reading_with({**_without("ruc_emisor").fields, "num_doc_adq": _fields("tipo").fields["tipo"]}),
            _reading_with({"ruc_emisor": _fields("tipo").fields["tipo"]}),
            set(),
        ),
    ],
    ids=["tipo-without-serie", "tipo-with-serie", "issuer-is-the-buyer"],
)
def test_tilted_field_passes_the_merge_guards(reading: Reading, view: Reading, added: set[str]) -> None:
    """D199, D227, D249: a tilted read's ``tipo`` or issuer is taken only as another retry's would be."""
    filled = helper._with_views(reading, [view], None)

    assert set(filled.fields) - set(reading.fields) == added


def test_tilted_views_that_disagree_flag_the_value_they_filled() -> None:
    """D216, D249: two views giving different totals leave the filled ``total`` flagged."""
    reading = _without("total", "fecha_emision")
    views = [_with("total", "80.00", 0.9), _with("total", "50.00", 0.8)]

    total = helper._with_views(reading, views, None).fields["total"]

    assert (total.value, total.flag) == ("80.00", "conflict")


def test_tilted_read_adds_no_field_a_trusted_qr_gives() -> None:
    """D217, D249: a QR that gives ``total`` keeps deciding it."""
    reading = _without("total", "serie", "numero")
    qr = _reading_with({"total": Field(value="50.00", source="qr", confidence=1.0)})

    filled = helper._with_views(reading, [_with("total", "80.00", 0.99)], qr)

    assert "total" not in filled.fields


def test_tilted_read_adds_no_field_an_untrusted_qr_already_gives() -> None:
    """D210, D249: a tilted date cannot corroborate a contradicted QR into replacing the ``total`` read."""
    reading = _with("total", "80.00", 0.9)
    qr_date = Field(value="2026-01-02", source="qr", confidence=1.0)
    qr = _reading_with({"total": Field(value="50.00", source="qr", confidence=1.0), "fecha_emision": qr_date})
    view = _reading_with({"fecha_emision": Field(value="2026-01-02", source="ocr", confidence=0.9)})

    filled = helper._with_views(reading, [view], qr)

    assert "fecha_emision" not in filled.fields


def test_tilted_numero_is_not_paired_with_another_serie_of_an_untrusted_qr() -> None:
    """D212, D249: a view whose ``serie`` differs from the QR's gives neither half."""
    reading = _without("serie", "numero")
    qr = _reading_with(
        {
            "serie": Field(value="F001", source="qr", confidence=1.0),
            "total": Field(value="50.00", source="qr", confidence=1.0),
        }
    )
    view = _reading_with(
        {
            name: Field(value=value, source="ocr", confidence=0.9)
            for name, value in (("serie", "F002"), ("numero", "5"))
        }
    )

    filled = helper._with_views(reading, [view], qr)

    assert not {"serie", "numero"} & set(filled.fields)


def test_passes_hold_the_extra_gray_read_when_no_anchor_was_found(
    monkeypatch: pytest.MonkeyPatch, rules: ParsingRules
) -> None:
    """D191: a complete first read with no consult anchor runs and records one more gray read."""
    _fake_ocr(monkeypatch, _reading_with(FULL_FIELDS))
    monkeypatch.setattr(helper, "find_anchor", lambda _text, _pattern: None)

    payload = helper._read_photo(b"photo", MAX_PX, OCR_CONFIG, rules, THRESHOLD, RATES)

    assert len(payload["passes"]) == 2
