"""Extract helper process: read one invoice photo or PDF from stdin and print one JSON line (D78, D122).

The extract handler starts this module as ``python -m invoicebot.extract <max_px> <max_bytes>
<engine> <lang> <psm> <timeout_s> <rules_path> <review_threshold> <igv_rates>``, where
``review_threshold`` is a float in [0, 1] and ``igv_rates`` is a comma-separated list of decimals in
[0, 1] (D216), optionally followed by
``<kind> <max_pdf_pages> <pdf_min_text_chars>`` where ``kind`` is ``photo`` or ``pdf``. With no
trailing arguments the input is a photo, which keeps the original call working. The file's bytes
arrive on stdin and the helper never opens a path under the data root (D158). It loads the
input once, reads its SUNAT QR, reads its text and parses the fields with the configured rules,
then merges both readings (D81). A photo whose first read misses a required field, or holds one
the QR does not give below the review threshold, is read again on the plain deskewed photo, then
on that photo upscaled, then on the upscaled photo in block mode, then on a crop of the receipt,
within the OCR budget (D198, D216). One still missing a required field is last read on the deskewed
photo turned a little each way, which only fills what is missing (D249).
A text-layer PDF is parsed directly and its fields carry the
``pdf`` source; a PDF without enough text is rendered on page 1 and read as a photo (R-2.15).
It writes exactly one JSON object to stdout: ``{"reading": {...} | null, "variant": ...,
"decoder": ..., "qr": null | "decoded" | "checksum_failed" | "not_found", "ocr": bool,
"error": null | "unreadable" | "too_many_pages"}``, where ``ocr``
says whether Tesseract returned text and ``qr`` is how the search for a QR ended (D247), ``null``
when no page was searched or the search itself failed. A photo's result also holds ``"ms"``, the time
of the whole read, and ``"passes"``, one entry per OCR read in order:
``{"psm", "size", "ms", "fields"}``, with no
name the OCR read (R-2.16). A PDF page read by OCR also holds ``"passes"``, with its one read (D277).
OpenCV, Tesseract, zxing and pypdfium2 live here and are
released when the process exits (D78). Nothing else is printed: stderr is discarded by the
handler because it could carry decoded text (R-9.16). A rules file that cannot be read exits
non-zero, so the caller raises and the queue retries. The process caps its own address space,
CPU time and file writes before it decodes anything, and an input above the byte cap prints the
same "unreadable" result as an undecodable image. An OpenCV error while reading the image, or an
unreadable PDF, is reported the same way, as an unreadable input (BR-E01).
"""

from __future__ import annotations

import json
import math
import resource
import sys
import time
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, replace
from decimal import Decimal, InvalidOperation
from functools import partial
from pathlib import Path
from typing import Any

import cv2
import numpy as np
import yaml
from pypdfium2 import PdfDocument

from invoicebot.config.models import Ocr
from invoicebot.extract.corroborate import corroborate
from invoicebot.extract.fields import FULL_CONFIDENCE, REQUIRED, Reading, reading_to_json, without_hints
from invoicebot.extract.image import ImageUnreadable, crop_receipt, load_gray
from invoicebot.extract.merge import SERIE_NUMERO, best_of_reads, merge, qr_corroborated, same_value
from invoicebot.extract.names import QrStatus
from invoicebot.extract.ocr import WHITE_PIXEL, OcrText, binarize, deskew, preprocess, read_text
from invoicebot.extract.ocr_parse import parse_ocr
from invoicebot.extract.parsing_rules import ParsingRules, load_rules
from invoicebot.extract.pdf import TooManyPages, document_pages, open_pdf, render_gray, text_to_ocr
from invoicebot.extract.qr import QrRead, read_invoice_qr
from invoicebot.extract.qr_payload import with_url_trust
from invoicebot.extract.url_strip import STRIP_TIMEOUT_S, find_anchor, read_url_strip

#: Exit code for a bad invocation or an unreadable rules file; the handler retries these (R-9.4).
EXIT_FAILURE = 1
#: Pixel cap, byte cap, OCR engine, language, PSM, timeout, rules path, review threshold and IGV rates.
ARGUMENT_COUNT = 9
#: Optional input kind, PDF page cap and text-layer threshold after those arguments (D122).
OPTIONAL_ARGUMENT_COUNT = 3
DEFAULT_INPUT_KIND = "photo"
PDF_INPUT_KIND = "pdf"
INPUT_KINDS = frozenset({DEFAULT_INPUT_KIND, PDF_INPUT_KIND})
#: Values stored for the PDF options when the older photo-only invocation omits them.
UNUSED_PDF_OPTION = 0
#: The helper's value for "there is no reading to return" (BR-E01).
UNREADABLE = "unreadable"
#: The helper's value for "the PDF has too many pages" (BR-E07, R-2.15).
TOO_MANY_PAGES = "too_many_pages"
#: Seconds of OCR budget below which a retry read is not started (D198).
MIN_RETRY_S = 1.0
#: The upscaled plain retry scales the deskewed photo by this factor, capped so its long side stays within
#: ``UPSCALE_MAX_SIDE`` pixels (D198).
UPSCALE_FACTOR = 2.0
UPSCALE_MAX_SIDE = 4000
#: The page segmentation mode of the block-mode retry read of the upscaled photo; it reads the page as one
#: uniform block of text, which can catch what the configured mode splits wrongly (D198).
RETRY_PSM = 6
#: The angle of the two tilted reads, which turn the deskewed photo this much each way (D249).
TILT_DEGREES = 2.0
#: A retry read goes on while exactly one of these is read: the amounts are half read (D224). With
#: neither, the ticket likely prints no breakdown and the retries stay as before.
RETRY_AMOUNTS = ("base", "igv")
#: Address space one decode may use (R-9.1). OpenCV maps about 1.5 GiB for its bundled
#: codecs before it decodes one pixel, and its thread pool reserves more per core, so a
#: 512 MiB cap makes every decode fail to allocate. This value leaves headroom over the
#: measured peak while still stopping a runaway allocation.
MAX_ADDRESS_SPACE_BYTES = 3 * 1024 * 1024 * 1024
#: CPU seconds the helper may burn before the kernel ends it (R-9.2).
MAX_CPU_SECONDS = 60
#: The helper writes to stdout only; a file write means something is wrong (R-9.2).
MAX_FILE_BYTES = 0


@dataclass(frozen=True)
class _Options:
    """The validated argv of one helper run (D122)."""

    max_px: int
    max_bytes: int
    ocr: Ocr
    rules: ParsingRules
    review_threshold: float
    igv_rates: tuple[Decimal, ...]
    kind: str
    max_pdf_pages: int
    pdf_min_text_chars: int


def limit_resources() -> None:
    """Cap address space, CPU time and file writes before any byte is decoded (R-9.1, R-9.2)."""
    resource.setrlimit(resource.RLIMIT_AS, (MAX_ADDRESS_SPACE_BYTES, MAX_ADDRESS_SPACE_BYTES))
    resource.setrlimit(resource.RLIMIT_CPU, (MAX_CPU_SECONDS, MAX_CPU_SECONDS))
    resource.setrlimit(resource.RLIMIT_FSIZE, (MAX_FILE_BYTES, MAX_FILE_BYTES))


def main(argv: list[str] | None = None) -> int:
    """Read the input from stdin and print the helper result (R-2.1, R-2.15, D158)."""
    # Single-threaded cv2: a preexec_fn after fork must not meet a lock held by a cv2 worker
    # thread, or the child deadlocks (R-9.2).
    cv2.setNumThreads(0)
    limit_resources()
    args = sys.argv[1:] if argv is None else argv
    options = _parse_arguments(args)
    if options is None:
        return EXIT_FAILURE
    # One byte past the cap is enough to tell an oversized input from one that fits.
    data = sys.stdin.buffer.read(options.max_bytes + 1)
    if len(data) > options.max_bytes:
        _emit(_unreadable(ocr=False))
        return 0
    _emit(_read_invoice(data, options))
    return 0


def _parse_arguments(args: list[str]) -> _Options | None:
    """Return ``args`` as options, or ``None`` when they are not a valid invocation."""
    trailing = _trailing_options(args)
    if trailing is None:
        return None
    kind, max_pdf_pages, pdf_min_text_chars = trailing
    try:
        max_px = int(args[0])
        max_bytes = int(args[1])
        ocr_cfg = Ocr(engine=args[2], lang=args[3], psm=int(args[4]), timeout_s=int(args[5]))
        rules = load_rules(Path(args[6]))
        review_threshold = _unit_float(args[7])
        igv_rates = _igv_rates(args[8])
    except (OSError, ValueError, InvalidOperation, yaml.YAMLError):
        return None
    return _Options(
        max_px=max_px,
        max_bytes=max_bytes,
        ocr=ocr_cfg,
        rules=rules,
        review_threshold=review_threshold,
        igv_rates=igv_rates,
        kind=kind,
        max_pdf_pages=max_pdf_pages,
        pdf_min_text_chars=pdf_min_text_chars,
    )


def _unit_float(text: str) -> float:
    """Return ``text`` as a finite float in [0, 1], or raise ``ValueError`` (D216)."""
    value = float(text)
    if not math.isfinite(value) or not 0 <= value <= 1:
        raise ValueError("value outside [0, 1]")
    return value


def _igv_rates(text: str) -> tuple[Decimal, ...]:
    """Return the comma-separated finite decimals in [0, 1], at least one (D216)."""
    rates = tuple(Decimal(part) for part in text.split(","))
    if not all(rate.is_finite() and 0 <= rate <= 1 for rate in rates):
        raise ValueError("rate outside [0, 1]")
    return rates


def _trailing_options(args: list[str]) -> tuple[str, int, int] | None:
    """Return the input kind and PDF caps, defaulting to a photo when they are absent (D122)."""
    if len(args) == ARGUMENT_COUNT:
        return DEFAULT_INPUT_KIND, UNUSED_PDF_OPTION, UNUSED_PDF_OPTION
    if len(args) != ARGUMENT_COUNT + OPTIONAL_ARGUMENT_COUNT:
        return None
    kind = args[ARGUMENT_COUNT]
    try:
        max_pdf_pages = int(args[ARGUMENT_COUNT + 1])
        pdf_min_text_chars = int(args[ARGUMENT_COUNT + 2])
    except ValueError:
        return None
    if kind not in INPUT_KINDS or max_pdf_pages < 1 or pdf_min_text_chars < 0:
        return None
    return kind, max_pdf_pages, pdf_min_text_chars


def _read_invoice(data: bytes, options: _Options) -> dict[str, Any]:
    """Read the input as a photo or a PDF and return the helper result (R-2.1, R-2.15)."""
    if options.kind == PDF_INPUT_KIND:
        return _read_pdf(data, options)
    return _read_photo(
        data, options.max_px, options.ocr, options.rules, options.review_threshold, options.igv_rates
    )


def _read_photo(
    data: bytes,
    max_px: int,
    ocr_cfg: Ocr,
    rules: ParsingRules,
    review_threshold: float,
    igv_rates: Sequence[Decimal],
) -> dict[str, Any]:
    """Read one photo from its bytes and return the helper result (R-2.1, R-2.13, D198).

    The result also holds the passes and the time of the read (R-2.16).
    """
    started = time.monotonic()
    read_started = time.perf_counter()
    passes: list[dict[str, Any]] = []
    read: QrRead | None = None
    try:
        gray = load_gray(data, max_px)
        read = read_invoice_qr(gray)
        straight = deskew(gray)
        processed = binarize(straight)
    except (ImageUnreadable, cv2.error, MemoryError):
        failed = _unreadable(ocr=False, qr=None if read is None else read.status)
        return {**failed, "passes": passes, "ms": _elapsed_ms(read_started)}
    hit = read.hit
    first_started = time.perf_counter()
    try:
        text = read_text(processed, ocr_cfg)
        ocr_reading = None if text is None else parse_ocr(text, rules).reading
    except MemoryError:
        # OCR ran out of memory: keep any QR reading, as when OCR does not run (BR-E01).
        text, ocr_reading = None, None
    passes.append(_pass_record(processed, None, first_started, ocr_reading))
    qr_reading = None if hit is None else with_url_trust(hit.reading, rules.qr_url_hosts)
    read_image = _recording(partial(_read_candidate, ocr_cfg=ocr_cfg, rules=rules), passes)
    deadline = started + ocr_cfg.timeout_s - STRIP_TIMEOUT_S
    text, ocr_reading, source = _retries(
        _candidates(gray, straight),
        read_image,
        deadline,
        (text, ocr_reading, straight),
        qr_reading,
        partial(_needs_retry, qr=qr_reading, threshold=review_threshold, rates=igv_rates),
    )
    ocr_reading = _fill_from_tilted(ocr_reading, straight, read_image, deadline, qr_reading)
    if text is not None and ocr_reading is not None and ocr_reading.printed_url is None:
        source, text, ocr_reading = _gray_anchor_read(
            source, straight, text, read_image, rules, ocr_reading, deadline
        )
        if ocr_reading.printed_url is None:
            ocr_reading = _with_url_strip(source, text, ocr_cfg, rules, ocr_reading)
    reading = corroborate(merge(ocr_reading, qr_reading), igv_rates)
    payload = _payload(reading, read, ocr_ran=text is not None)
    return {**payload, "passes": passes, "ms": _elapsed_ms(read_started)}


def _elapsed_ms(started: float) -> int:
    """Return the milliseconds since the ``time.perf_counter`` value ``started``."""
    return int((time.perf_counter() - started) * 1000)


def _pass_record(
    image: np.ndarray, psm: int | None, started: float, reading: Reading | None
) -> dict[str, Any]:
    """Return the record of one OCR read of ``image``, with no name the OCR read (R-2.16)."""
    height, width = image.shape[:2]
    fields = {} if reading is None else reading_to_json(without_hints(reading))["fields"]
    return {"psm": psm, "size": [width, height], "ms": _elapsed_ms(started), "fields": fields}


def _missing_count(ocr: Reading | None, qr: Reading | None) -> int:
    """Return how many required fields the OCR and QR readings together lack (D198).

    A field the QR reading has is not missing; no reading at all lacks every field.
    """
    return len(merge(ocr, qr).missing_required())


def _trusted_qr_names(qr: Reading | None, ocr: Reading) -> frozenset[str]:
    """Return the names of the QR fields that decide their value for ``ocr`` (D217, D227).

    Those are the QR fields not flagged inferred, and none when ``ocr`` contradicts the QR, since
    ``merge`` then keeps the OCR values and another read may still give the right one.
    """
    if qr is None or not qr_corroborated(ocr, qr):
        return frozenset()
    return frozenset(name for name, field in qr.fields.items() if field.flag != "inferred")


def _doubtful_count(reading: Reading | None, qr: Reading | None, threshold: float) -> int:
    """Return how many required fields of ``reading`` outside the trusted QR ones are doubtful (D216).

    A field a trusted QR field gives is never doubtful, whatever its OCR confidence; a field the
    reading lacks is missing, not doubtful.
    """
    if reading is None:
        return 0
    qr_names = _trusted_qr_names(qr, reading)
    return sum(
        1
        for name in REQUIRED
        if name not in qr_names and name in reading.fields and reading.fields[name].confidence < threshold
    )


#: One retry read: the image to read, its deskewed image and the PSM to read it with
#: (``None`` is the configured one).
_Candidate = tuple[np.ndarray, np.ndarray, int | None]


def _crop_candidates(gray: np.ndarray) -> Iterator[_Candidate]:
    """Yield the (image to read, deskewed image, psm) candidates of the receipt crop of ``gray`` (D198).

    Nothing is yielded when the crop finds no receipt (it keeps the shape of ``gray``) or fails.
    The binarized crop comes first, then the deskewed crop as it is.
    """
    try:
        crop = crop_receipt(gray)
        if crop.shape == gray.shape:
            return
        straight = deskew(crop)
    except (cv2.error, MemoryError):
        return
    try:
        binarized = binarize(straight)
    except (cv2.error, MemoryError):
        pass
    else:
        yield binarized, straight, None
    yield straight, straight, None


def _upscaled_candidates(straight: np.ndarray) -> Iterator[_Candidate]:
    """Yield ``straight`` upscaled twice, or nothing when it cannot grow (D198).

    The first candidate uses the configured PSM and the second ``RETRY_PSM``; the photo is resized once.

    The factor is ``UPSCALE_FACTOR``, capped so the long side stays within ``UPSCALE_MAX_SIDE``; a
    factor of 1 or less, or a failed resize, yields nothing.
    """
    height, width = straight.shape[:2]
    factor = min(UPSCALE_FACTOR, UPSCALE_MAX_SIDE / max(height, width))
    if factor <= 1:
        return
    size = (round(width * factor), round(height * factor))
    try:
        upscaled = cv2.resize(straight, size, interpolation=cv2.INTER_CUBIC)
    except (cv2.error, MemoryError):
        return
    # The upscaled image is its own deskewed image: the strip re-read needs the read's coordinates.
    yield upscaled, upscaled, None
    yield upscaled, upscaled, RETRY_PSM


def _tilted_candidates(straight: np.ndarray) -> Iterator[_Candidate]:
    """Yield ``straight`` turned by ``TILT_DEGREES`` each way about its centre, white outside (D249).

    A view that cannot be built is skipped.
    """
    # shortcut: the angle was measured on one photo and gained nothing on altered copies of it, and the
    # turn cuts a few pixels at the edges. The kept live set says whether these views stay.
    height, width = straight.shape[:2]
    for angle in (TILT_DEGREES, -TILT_DEGREES):
        try:
            turn = cv2.getRotationMatrix2D((width / 2, height / 2), angle, 1.0)
            tilted = cv2.warpAffine(
                straight, turn, (width, height), flags=cv2.INTER_CUBIC, borderValue=WHITE_PIXEL
            )
        except (cv2.error, MemoryError):
            continue
        # The turned image is its own deskewed image, as the upscaled one is.
        yield tilted, tilted, None


def _candidates(gray: np.ndarray, straight: np.ndarray) -> Iterator[_Candidate]:
    """Yield the (image to read, deskewed image, psm) candidates to retry, in order, lazily (D198).

    The plain deskewed photo comes first, then the upscaled one, then the upscaled one in block
    mode, then the crop; the last three are only computed when they are asked for.
    """
    yield straight, straight, None
    yield from _upscaled_candidates(straight)
    yield from _crop_candidates(gray)


def _read_candidate(
    image: np.ndarray, left: float, psm: int | None, *, ocr_cfg: Ocr, rules: ParsingRules
) -> tuple[OcrText | None, Reading | None] | None:
    """Return the text and reading of ``image`` read in ``left`` seconds, or ``None`` on failure.

    ``psm`` is the page segmentation mode; ``None`` is the configured one (D198).
    """
    try:
        text = read_text(image, ocr_cfg, timeout_s=left, psm=psm)
        return text, None if text is None else parse_ocr(text, rules).reading
    except (cv2.error, MemoryError):
        return None


#: Reads an image within the given seconds and PSM: ``_read_candidate`` bound to its config.
_CandidateReader = Callable[[np.ndarray, float, int | None], tuple[OcrText | None, Reading | None] | None]


def _recording(read_image: _CandidateReader, passes: list[dict[str, Any]]) -> _CandidateReader:
    """Return ``read_image`` adding the record of each read to ``passes`` (R-2.16)."""

    def read(image: np.ndarray, left: float, psm: int | None) -> tuple[OcrText | None, Reading | None] | None:
        started = time.perf_counter()
        result = read_image(image, left, psm)
        passes.append(_pass_record(image, psm, started, None if result is None else result[1]))
        return result

    return read


def _left(deadline: float) -> float:
    """Return the seconds left before the monotonic time ``deadline`` (D198)."""
    return deadline - time.monotonic()


def _retries(
    candidates: Iterator[_Candidate],
    read_image: _CandidateReader,
    deadline: float,
    first: tuple[OcrText | None, Reading | None, np.ndarray],
    qr_reading: Reading | None,
    needs_retry: Callable[[Reading | None], bool],
) -> tuple[OcrText | None, Reading | None, np.ndarray]:
    """Return the best of ``first`` and the ``candidates`` reads, with the deskewed image it came from (D216).

    While the filled reading, merged with ``qr_reading``, misses a required field or holds one
    outside the QR's trusted fields below the review threshold once corroborated (D217), the candidates run in
    order, each only with at least ``MIN_RETRY_S`` left before ``deadline`` (the retry budget's
    end, which keeps ``STRIP_TIMEOUT_S`` for the strip re-read that follows) and with only that
    time. The best has the fewest missing required fields once merged with ``qr_reading``, a tie
    keeping the earlier reading; the reading kept is the OCR one, unmerged, with each field taking
    its best pass among the reads (D212), and the retries stop once ``needs_retry`` no longer holds:
    nothing missing or doubtful and the amounts not half read (D224). ``first`` carries the deskewed image it
    came from; the image returned is the best read's.
    """
    best = first
    reads = [] if first[1] is None else [first[1]]
    # Time is checked before a candidate is built, so a skipped crop is never made, and again after,
    # so the time the build took is not handed to the read.
    while needs_retry(_filled(best[1], reads, qr_reading)) and _left(deadline) >= MIN_RETRY_S:
        candidate = next(candidates, None)
        left = _left(deadline)
        if candidate is None or left < MIN_RETRY_S:
            break
        read = read_image(candidate[0], left, candidate[2])
        if read is None:
            continue
        if read[1] is not None:
            reads.append(read[1])
        if _missing_count(read[1], qr_reading) < _missing_count(best[1], qr_reading):
            best = (*read, candidate[1])
    return best[0], _filled(best[1], reads, qr_reading), best[2]


def _needs_retry(
    filled: Reading | None, *, qr: Reading | None, threshold: float, rates: Sequence[Decimal]
) -> bool:
    """Return whether ``filled`` misses a field, has one below the review threshold or half its amounts.

    The checks use the corroborated reading; a derived base or igv counts as present, and a reading with
    neither base nor igv is not half read (D224).
    """
    judged = None if filled is None else corroborate(merge(filled, qr), rates)
    # shortcut: a ticket whose other member can never be derived (an unread charge, an exonerated part) spends
    # the whole retry budget here; the budget caps it, and stopping on an unchanged retry is not measured yet.
    half_read = judged is not None and sum(judged.amount(name) is not None for name in RETRY_AMOUNTS) == 1
    return _missing_count(filled, qr) > 0 or _doubtful_count(judged, qr, threshold) > 0 or half_read


def _filled(best: Reading | None, reads: list[Reading], qr: Reading | None) -> Reading | None:
    """Return ``best`` with each field no trusted ``qr`` field gives taken from its best read (D200, D212).

    With no ``best`` there is nothing to improve and ``None`` is returned.
    """
    if best is None:
        return None
    return best_of_reads(best, [read for read in reads if read is not best], _trusted_qr_names(qr, best))


def _with_views(reading: Reading, views: Sequence[Reading], qr: Reading | None) -> Reading:
    """Return ``reading`` with the required fields it lacks, as ``best_of_reads`` takes them from ``views``.

    No value ``reading`` holds changes. Neither ``serie``, ``numero`` nor ``tipo`` is added when the
    views would give another ``serie`` or ``numero`` than one already read (D199, D227, D249).
    """
    merged = best_of_reads(reading, views, _trusted_qr_names(qr, reading))
    # A field the QR gives is not missing, trusted or not: adding it could make the QR win over a value read.
    current = merge(reading, qr)
    lacking = current.missing_required()
    names = {name for name in lacking if name not in reading.fields and name in merged.fields}
    if any(
        name in current.fields
        and name in merged.fields
        and not same_value(name, current.fields[name].value, merged.fields[name].value)
        for name in SERIE_NUMERO
    ):
        names -= {*SERIE_NUMERO, "tipo"}
    return replace(reading, fields={**reading.fields, **{name: merged.fields[name] for name in names}})


def _fill_from_tilted(
    reading: Reading | None,
    straight: np.ndarray,
    read_image: _CandidateReader,
    deadline: float,
    qr_reading: Reading | None,
) -> Reading | None:
    """Return ``reading`` with the required fields it still lacks filled from the tilted views (D249).

    A view is read only while a field is missing and ``MIN_RETRY_S`` is left before ``deadline``. These
    reads never replace a value, give the URL or move the strip re-read to their image.
    """
    if reading is None:
        return None
    views = _tilted_candidates(straight)
    reads: list[Reading] = []
    filled = reading
    while _missing_count(filled, qr_reading) > 0 and _left(deadline) >= MIN_RETRY_S:
        view = next(views, None)
        left = _left(deadline)
        if view is None or left < MIN_RETRY_S:
            break
        read = read_image(view[0], left, view[2])
        if read is not None and read[1] is not None:
            reads.append(read[1])
            filled = _with_views(reading, reads, qr_reading)
    return filled


def _gray_anchor_read(  # noqa: PLR0913 - the image, its text, the reading and the clock travel together
    source: np.ndarray,
    straight: np.ndarray,
    text: OcrText,
    read_image: _CandidateReader,
    rules: ParsingRules,
    reading: Reading,
    deadline: float,
) -> tuple[np.ndarray, OcrText, Reading]:
    """Read the plain deskewed gray image once more when ``text`` holds no consult anchor (D191).

    The binarized read can break the line with the printed address (a real ticket gave
    ``ESTE DOCUMENTO E`` and a garbled address), while the gray read keeps it. The pass runs only
    when no anchor was found and at least ``MIN_RETRY_S`` is left before ``deadline``, with that
    time as its limit; ``read_image`` records it. Its printed address is kept when it has one, and
    its text and image replace the others for the strip read.
    """
    if find_anchor(text, rules.anchor_pattern) is not None:
        return source, text, reading
    left = _left(deadline)
    if left < MIN_RETRY_S:
        return source, text, reading
    read = read_image(straight, left, None)
    if read is None or read[0] is None or find_anchor(read[0], rules.anchor_pattern) is None:
        return source, text, reading
    printed = None if read[1] is None else read[1].printed_url
    return straight, read[0], reading if printed is None else replace(reading, printed_url=printed)


def _with_url_strip(
    straight: np.ndarray,
    text: OcrText,
    ocr_cfg: Ocr,
    rules: ParsingRules,
    reading: Reading,
) -> Reading:
    """Return ``reading`` with the strip under the consult anchor re-read, or unchanged (D191)."""
    try:
        strip = read_url_strip(straight, text, rules, ocr_cfg)
    except (MemoryError, cv2.error):
        return reading
    return reading if strip is None else replace(reading, url_strip=strip)


def _read_pdf(data: bytes, options: _Options) -> dict[str, Any]:
    """Read a PDF from its text layer (all pages) or, failing that, its page-1 render (R-2.15, D122, D272)."""
    try:
        document = open_pdf(data, options.max_pdf_pages)
    except TooManyPages:
        return _too_many_pages()
    except (ValueError, MemoryError):
        return _unreadable(ocr=False)
    try:
        return _pdf_payload(document, options)
    except MemoryError:
        return _unreadable(ocr=False)
    finally:
        document.close()


def _pdf_payload(document: PdfDocument, options: _Options) -> dict[str, Any]:
    """Merge the page-1 QR with the text layer or its render's OCR, then corroborate (R-2.15, D122, D216)."""
    try:
        pages = document_pages(document)
        gray = render_gray(document, options.max_px)
        read = read_invoice_qr(gray)
    except (ValueError, cv2.error):
        return _unreadable(ocr=False)
    try:
        return _pdf_page(pages, gray, read, options)
    except MemoryError:
        return _unreadable(ocr=False, qr=read.status)


def _pdf_page(pages: list[str], gray: np.ndarray, read: QrRead, options: _Options) -> dict[str, Any]:
    """Return the result for page 1 once its QR has been searched for (R-2.15).

    A page read by OCR also reports that one read in ``passes``, so its RUCs can be compared (D277).
    """
    qr_reading = None if read.hit is None else with_url_trust(read.hit.reading, options.rules.qr_url_hosts)
    if _non_space_chars(pages[0]) >= options.pdf_min_text_chars:
        reading = corroborate(merge(_pdf_reading(pages, options.rules), qr_reading), options.igv_rates)
        return _payload(reading, read, ocr_ran=False)
    try:
        processed = preprocess(gray)
    except cv2.error:
        return _unreadable(ocr=False, qr=read.status)
    started = time.perf_counter()
    text = read_text(processed, options.ocr)
    ocr_reading = None if text is None else parse_ocr(text, options.rules).reading
    passes = [_pass_record(processed, None, started, ocr_reading)]
    reading = corroborate(merge(ocr_reading, qr_reading), options.igv_rates)
    return {**_payload(reading, read, ocr_ran=text is not None), "passes": passes}


LOW_TOTAL_SLACK = Decimal("0.05")


def _pdf_reading(pages: list[str], rules: ParsingRules) -> Reading:
    """Parse a text layer and mark every field it yields as read from the page (D122, R-2.15, D272).

    Page 1 is read on its own; the pages after it only fill the amounts (when page 1 has no total) and the
    printed address page 1 did not give, so an attached sheet cannot supply a serie, a date or a RUC.
    """
    reading = _parse_layer(pages[0], rules)
    if len(pages) > 1:
        # amounts come from the later pages only when page 1 gave no total (D272)
        whole = _parse_layer("\n".join(pages), rules)
        extra = {
            name: field
            for name, field in whole.fields.items()
            if name in rules.amount_patterns and "total" not in reading.fields
        }
        reading = Reading(
            fields={**extra, **reading.fields},
            document_url=reading.document_url,
            printed_url=reading.printed_url or whole.printed_url,
        )
    return _without_low_total(reading)


def _without_low_total(reading: Reading) -> Reading:
    """Return ``reading`` without a ``total`` below its own ``base`` + ``igv`` - ``discounts``: a misread."""
    total, base, igv = (reading.amount(name) for name in ("total", "base", "igv"))
    discounts = reading.amount("discounts") or Decimal(0)
    if total is None or base is None or igv is None or total >= base + igv - discounts - LOW_TOTAL_SLACK:
        return reading
    return replace(reading, fields={n: f for n, f in reading.fields.items() if n != "total"})


def _parse_layer(text: str, rules: ParsingRules) -> Reading:
    """Parse one text layer into a reading whose fields are all from the page."""
    reading = parse_ocr(text_to_ocr(text), rules).reading
    fields = {
        name: replace(field, source="pdf", confidence=FULL_CONFIDENCE)
        for name, field in reading.fields.items()
    }
    return Reading(fields=fields, document_url=reading.document_url, printed_url=reading.printed_url)


def _non_space_chars(text: str) -> int:
    """Return how many characters of ``text`` are not whitespace (R-2.15)."""
    return sum(1 for char in text if not char.isspace())


def _payload(reading: Reading, read: QrRead, *, ocr_ran: bool) -> dict[str, Any]:
    """Return the helper's result object for ``reading`` and its QR search (R-2.1, R-2.15)."""
    if not reading.fields:
        return _unreadable(ocr=ocr_ran, qr=read.status)
    hit = read.hit
    return {
        "reading": reading_to_json(reading),
        "variant": None if hit is None else hit.variant,
        "decoder": None if hit is None else hit.decoder,
        "qr": read.status,
        "ocr": ocr_ran,
        "error": None,
    }


def _unreadable(*, ocr: bool, qr: QrStatus | None = None) -> dict[str, Any]:
    """Return the result for an input where neither reader found a field."""
    return {
        "reading": None,
        "variant": None,
        "decoder": None,
        "qr": qr,
        "ocr": ocr,
        "error": UNREADABLE,
    }


def _too_many_pages() -> dict[str, Any]:
    """Return the result for a PDF over the page cap (BR-E07, R-2.15)."""
    return {
        "reading": None,
        "variant": None,
        "decoder": None,
        "qr": None,
        "ocr": False,
        "error": TOO_MANY_PAGES,
    }


def _emit(payload: dict[str, Any]) -> None:
    """Write the result as the helper's one stdout line."""
    sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
    sys.stdout.flush()


if __name__ == "__main__":
    sys.exit(main())
