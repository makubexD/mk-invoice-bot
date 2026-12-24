"""Decode a SUNAT invoice QR from a photo (S3.3, R-2.1, D78).

zxing (QR and PDF417) tries every image variant from :func:`invoicebot.extract.image.variants`
with both binarizers first; OpenCV's built-in detector, which adds no dependency, runs over them
only when zxing gave neither a SUNAT payload nor a code that failed its checksum (D247). The text
of a failed code is never read; its bent image is rescued within ``RESCUE_S``, from every position
it was located at, on any variant, mapped back to the photo (D252). A failure on a code also read
on the same variant is ignored, and one on another variant counts, and is rescued, only while no
URL was kept.
A code that decodes but is not a SUNAT payload is skipped; a URL is
kept only when no variant yields a data payload (R-2.8).
``cv2`` and ``zxingcpp`` are imported at module top because lint forbids imports inside
functions; the ``heavy-in-helper-only`` contract keeps this module in the helper process.
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Final, cast

import cv2
import numpy as np
import zxingcpp

from invoicebot.extract.fields import Reading
from invoicebot.extract.image import to_original, variants
from invoicebot.extract.names import QrDecoder, QrStatus, QrVariant
from invoicebot.extract.qr_payload import parse_qr_payload
from invoicebot.extract.qr_rescue import rescue_qr

ZXING_DECODER: Final[QrDecoder] = "zxing"
OPENCV_DECODER: Final[QrDecoder] = "opencv"
RESCUE_DECODER: Final[QrDecoder] = "rescue"
#: How long the rescue of a bent code may search (D247).
RESCUE_S: Final = 2.0
ZXING_FORMATS = zxingcpp.BarcodeFormats((zxingcpp.BarcodeFormat.QRCode, zxingcpp.BarcodeFormat.PDF417))
ZXING_BINARIZERS: Final = (zxingcpp.Binarizer.LocalAverage, zxingcpp.Binarizer.GlobalHistogram)
ORIGINAL_VARIANT: Final[QrVariant] = "original"


@dataclass(frozen=True)
class QrHit:
    """The first invoice QR that decoded, with the variant and decoder that found it."""

    reading: Reading
    variant: QrVariant
    decoder: QrDecoder


@dataclass(frozen=True)
class QrRead:
    """What the search for a QR found.

    ``quads`` locates on the photo a code that failed its checksum: one 4 x 2 float32 (top left,
    top right, bottom right, bottom left) per position it was located at, those of the original
    variant first. It is empty when there is nothing to rescue.
    """

    hit: QrHit | None
    status: QrStatus
    quads: tuple[np.ndarray, ...]


@dataclass
class _Search:
    """What a search has seen so far without finding a data payload.

    ``failed_original`` and ``failed_elsewhere`` hold, as quads on the photo, the codes that failed
    their checksum on the original variant and on the others.
    """

    url_hit: QrHit | None = None
    failed_original: list[np.ndarray] = field(default_factory=list)
    failed_elsewhere: list[np.ndarray] = field(default_factory=list)

    def keep_url(self, hit: QrHit) -> None:
        """Keep the first URL hit, preferring one that carries invoice fields."""
        if self.url_hit is None or (hit.reading.fields and not self.url_hit.reading.fields):
            self.url_hit = hit

    def has_payload(self) -> bool:
        """Say whether the URL kept is a SUNAT payload, one with invoice fields."""
        return self.url_hit is not None and bool(self.url_hit.reading.fields)

    def keep_failure(self, variant: QrVariant, position: zxingcpp.Position, shape: tuple[int, int]) -> None:
        """Note a QR code that failed its checksum on ``variant`` of a photo of ``shape``."""
        quad = to_original(variant, _quad(position), shape)
        kept = self.failed_original if variant == ORIGINAL_VARIANT else self.failed_elsewhere
        kept.append(quad)

    def has_failure(self) -> bool:
        """Say whether a code was located that no read accounts for."""
        return bool(self.failed_original) or (bool(self.failed_elsewhere) and self.url_hit is None)

    def quads(self) -> tuple[np.ndarray, ...]:
        """Return where to rescue from: a failure off the original may be the kept URL's own."""
        if self.url_hit is not None:
            return tuple(self.failed_original)
        return (*self.failed_original, *self.failed_elsewhere)

    def result(self) -> QrRead:
        """Return the read for a search that found no data payload."""
        if self.has_failure() and not self.has_payload():
            return QrRead(self.url_hit, "checksum_failed", self.quads())
        return QrRead(self.url_hit, "not_found" if self.url_hit is None else "decoded", ())


def read_invoice_qr(gray: np.ndarray) -> QrRead:
    """Return the first SUNAT reading found across the variants, and how the search ended.

    A URL hit is returned only when no variant carried a data payload (R-2.8).
    """
    search = _Search()
    data_hit = _search_zxing(gray, search)
    if data_hit is None and not search.has_failure() and not search.has_payload():
        data_hit = _search_opencv(gray, search)
    if data_hit is not None:
        return QrRead(data_hit, "decoded", ())
    return _rescued(gray, search.result())


def _rescued(gray: np.ndarray, read: QrRead) -> QrRead:
    """Return ``read``, or the hit the rescue finds for its code that failed its checksum.

    Every position shares the one ``RESCUE_S``. A rescued URL with no invoice fields replaces
    nothing: a URL hit already found stays.
    """
    if read.status != "checksum_failed" or not read.quads:
        return read
    text = rescue_qr(gray, read.quads, deadline=time.monotonic() + RESCUE_S)
    reading = None if text is None else parse_qr_payload(text)
    if reading is None or (not reading.fields and read.hit is not None):
        return read
    return QrRead(QrHit(reading, ORIGINAL_VARIANT, RESCUE_DECODER), "decoded", ())


def _search_zxing(gray: np.ndarray, search: _Search) -> QrHit | None:
    """Return zxing's first data payload, noting URLs and failed codes in ``search``."""
    for variant_name, image in variants(gray):
        variant = cast(QrVariant, variant_name)
        failed: list[zxingcpp.Position] = []
        read: list[zxingcpp.Position] = []
        for result in _zxing_results(image):
            if not result.valid:
                if result.format == zxingcpp.BarcodeFormat.QRCode:
                    failed.append(result.position)
                continue
            read.append(result.position)
            if (hit := _data_hit(result.text, variant, ZXING_DECODER, search)) is not None:
                return hit
        for position in failed:
            if not any(_covers(other, position) for other in read):
                search.keep_failure(variant, position, (gray.shape[0], gray.shape[1]))
    return None


def _quad(position: zxingcpp.Position) -> np.ndarray:
    """Return the four corners of ``position``: top left, then clockwise."""
    points = (position.top_left, position.top_right, position.bottom_right, position.bottom_left)
    return np.array([(point.x, point.y) for point in points], dtype=np.float32)


def _covers(read: zxingcpp.Position, failed: zxingcpp.Position) -> bool:
    """Say whether the centre of ``failed`` lies on the code at ``read``: the same symbol."""
    x, y = _quad(failed).mean(axis=0)
    return cv2.pointPolygonTest(_quad(read), (float(x), float(y)), False) >= 0


def _search_opencv(gray: np.ndarray, search: _Search) -> QrHit | None:
    """Return OpenCV's first data payload, noting URLs in ``search``."""
    detector = cv2.QRCodeDetector()
    for variant_name, image in variants(gray):
        variant = cast(QrVariant, variant_name)
        for text in _decode_opencv(detector, image):
            if (hit := _data_hit(text, variant, OPENCV_DECODER, search)) is not None:
                return hit
    return None


def _data_hit(text: str, variant: QrVariant, decoder: QrDecoder, search: _Search) -> QrHit | None:
    """Return the hit for a data payload; keep a URL payload in ``search`` instead."""
    reading = parse_qr_payload(text)
    if reading is None:
        return None
    hit = QrHit(reading=reading, variant=variant, decoder=decoder)
    if reading.document_url is None:
        return hit
    search.keep_url(hit)
    return None


def _zxing_results(image: np.ndarray) -> Iterator[zxingcpp.Barcode]:
    """Yield what zxing locates in ``image``, errors included, one binarizer at a time."""
    for binarizer in ZXING_BINARIZERS:
        yield from zxingcpp.read_barcodes(
            image, formats=ZXING_FORMATS, binarizer=binarizer, return_errors=True
        )


def _decode_opencv(detector: cv2.QRCodeDetector, image: np.ndarray) -> tuple[str, ...]:
    """Return the texts OpenCV's detector reads from ``image``; a decode error skips it."""
    try:
        found, texts, *_ = detector.detectAndDecodeMulti(image)
    except cv2.error:
        return ()
    if not found:
        return ()
    return tuple(text for text in texts if text)
