"""Rescue a bent QR that zxing located but could not check (R-2.1, D247, D252).

Each position the code was located at is tried. The symbol is warped to a square from its corners,
a thin-plate spline through its finder and alignment patterns undoes the bend, the module grid is
then locked tile by tile on the edge energy, and each sampled clean symbol is decoded. Versions are
tried, not assumed: only a text whose checksum holds, from a symbol of the version tried, is
returned. ``cv2`` and ``zxingcpp`` live here, so this module runs in the helper process only.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from itertools import product
from typing import Final, cast

import cv2
import numpy as np
import zxingcpp

#: Working pixels per module of the straightened symbol.
MODULE_PX: Final = 8
#: Quiet modules kept around the straightened symbol.
QUIET_MODULES: Final = 4
#: Versions are tried only when their module is this many pixels on the photo.
MIN_MODULE_PX: Final = 3.0
MAX_MODULE_PX: Final = 12.0
#: The version most SUNAT codes are near.
TYPICAL_VERSION: Final = 12
#: The located positions are searched this many at a time (D252).
QUAD_GROUP: Final = 3
#: Versions this near the typical one are tried on every position of a group before its other
#: versions (D252).
LIKELY_SPREAD: Final = 1
#: A pattern counts when the template scores at least this. The spline needs this many, or every
#: pattern of a version that has fewer (versions 2 to 6 have four).
MIN_PATTERN_SCORE: Final = 0.35
MIN_POINTS: Final = 6
#: Tile sizes, in modules, of the phase lock, and the whole-module offsets tried with each.
PHASE_TILES: Final = (10, 6)
PHASE_OFFSETS: Final = (0, -1, 1)
#: How much darker than its surroundings a module's core is to be read as black, tried in turn.
BIASES: Final = (5, 0, 12, -6)
#: Ridge added to the spline's kernel so near-coincident points do not make it singular.
SPLINE_RIDGE: Final = 1e-3
#: ``QRCode`` would also match Micro QR, which a bad mesh can fake.
FORMATS = zxingcpp.BarcodeFormats((zxingcpp.BarcodeFormat.QRCodeModel2,))


@dataclass(frozen=True)
class _Canon:
    """A symbol of ``modules`` straightened by the spline, with its blurs for sampling."""

    image: np.ndarray
    local: np.ndarray
    core: np.ndarray
    modules: int


@dataclass(frozen=True)
class _Shifts:
    """Sub-module shifts, in pixels, at the tile centres ``centres`` (in modules)."""

    centres: np.ndarray
    dx: np.ndarray
    dy: np.ndarray


def rescue_qr(
    gray: np.ndarray,
    quads: Sequence[np.ndarray],
    *,
    deadline: float,
    clock: Callable[[], float] = time.monotonic,
) -> str | None:
    """Return the text of the bent code located at ``quads`` in ``gray``, or ``None``.

    Args:
        gray: The grayscale photo the quads are on.
        quads: The positions the code was located at, each 4 x 2 float32: top left, top right,
            bottom right, bottom left. Positions a pixel apart can differ in what they read.
        deadline: The ``clock`` value after which the search gives up. It is checked between
            steps (a version's setup, a phase lock, the decodes of one shift), so the search
            overruns by one such step at most.
        clock: The time source.
    """

    def is_late() -> bool:
        return clock() > deadline

    # shortcut: the first text read wins, so a second bent code that is not the invoice's can be
    # read first and end the search (D252, known limit).
    for quad, version in _tries(quads):
        if is_late():
            return None
        if (text := _attempt(gray, quad, version, is_late)) is not None:
            return text
    return None


def _tries(quads: Sequence[np.ndarray]) -> Iterator[tuple[np.ndarray, int]]:
    """Yield each ``(quad, version)`` to try, the quads in groups of ``QUAD_GROUP``.

    A group's typical versions come first, then its other versions, then the next group. Every
    quad first would use up the time before a small code's version is tried; one quad at a time
    would miss the code its neighbour reads. A code too small for the typical versions has none
    to try first, so it goes straight to its own (D252).
    """
    for start in range(0, len(quads), QUAD_GROUP):
        group = [(quad, _candidate_versions(quad)) for quad in quads[start : start + QUAD_GROUP]]
        for typical in (True, False):
            for quad, versions in group:
                yield from ((quad, version) for version in versions if _is_typical(version) is typical)


def _is_typical(version: int) -> bool:
    """Say whether ``version`` is one most SUNAT codes have."""
    return abs(version - TYPICAL_VERSION) <= LIKELY_SPREAD


def _attempt(gray: np.ndarray, quad: np.ndarray, version: int, is_late: Callable[[], bool]) -> str | None:
    """Return what one try reads; a quad OpenCV or the spline cannot work with reads nothing."""
    try:
        return _try_version(gray, quad, version, is_late)
    except (np.linalg.LinAlgError, cv2.error, MemoryError):
        return None


def _candidate_versions(corners: np.ndarray) -> list[int]:
    """Return the versions whose module size fits the code's width, in the order to try them.

    The typical ones come first. The others go smallest first: a plain SUNAT payload makes a
    small code, and a small version is quick to try (D252).
    """
    width = float(np.linalg.norm(corners[1] - corners[0]))
    fitting = [v for v in range(2, 41) if MIN_MODULE_PX <= width / (17 + 4 * v) <= MAX_MODULE_PX]
    typical = sorted(filter(_is_typical, fitting), key=lambda v: abs(v - TYPICAL_VERSION))
    return [*typical, *(v for v in fitting if not _is_typical(v))]


def _try_version(
    gray: np.ndarray, corners: np.ndarray, version: int, is_late: Callable[[], bool]
) -> str | None:
    """Return the text read when the code is taken to be of ``version``, or ``None``."""
    canon = _canonical(gray, corners, version)
    if canon is None:
        return None
    for shifts in _shift_fields(canon, is_late):
        if is_late():
            return None
        if (text := _decode(_samples(canon, shifts), version)) is not None:
            return text
    return None


def _canonical(gray: np.ndarray, corners: np.ndarray, version: int) -> _Canon | None:
    """Straighten the code by its finder and alignment patterns, or ``None`` with too few."""
    modules = 17 + 4 * version
    side = (modules + 2 * QUIET_MODULES) * MODULE_PX
    far = QUIET_MODULES + modules
    square = np.array(
        [[QUIET_MODULES, QUIET_MODULES], [far, QUIET_MODULES], [far, far], [QUIET_MODULES, far]],
        dtype=np.float32,
    )
    matrix = cv2.getPerspectiveTransform(corners, square * MODULE_PX)
    flat = cv2.warpPerspective(gray, matrix, (side, side), flags=cv2.INTER_CUBIC, borderValue=255)
    ideal, found = _control_points(cv2.GaussianBlur(flat, (0, 0), MODULE_PX / 5), version)
    if len(ideal) < min(MIN_POINTS, len(_alignment_positions(version)) ** 2):
        return None
    image = _unbend(flat, _spline(np.array(ideal, np.float64), np.array(found, np.float64)), modules)
    return _Canon(
        image=image,
        local=cv2.blur(image, (MODULE_PX * 9, MODULE_PX * 9)).astype(np.int32),
        core=cv2.blur(image, (MODULE_PX // 2, MODULE_PX // 2)).astype(np.int32),
        modules=modules,
    )


def _control_points(
    flat: np.ndarray, version: int
) -> tuple[list[tuple[float, float]], list[tuple[int, int]]]:
    """Return where each pattern should be (in modules) and where it was found (in pixels)."""
    modules = 17 + 4 * version
    finders = [(3.5, 3.5), (modules - 3.5, 3.5), (3.5, modules - 3.5)]
    positions = _alignment_positions(version)
    alignments = [
        (a + 0.5, b + 0.5) for a, b in product(positions, positions) if not _under_finder(a, b, modules)
    ]
    ideal: list[tuple[float, float]] = []
    found: list[tuple[int, int]] = []
    for size, centres in ((7, finders), (5, alignments)):
        template = _template(size)
        for x, y in centres:
            centre = ((x + QUIET_MODULES) * MODULE_PX, (y + QUIET_MODULES) * MODULE_PX)
            if (hit := _find(flat, template, centre)) is not None:
                ideal.append((x, y))
                found.append(hit)
    return ideal, found


def _alignment_positions(version: int) -> list[int]:
    """Return the module rows (and columns) of the alignment patterns of ``version``."""
    if version < 2:
        return []
    modules = 17 + 4 * version
    count = version // 7 + 2
    step = 26 if version == 32 else (version * 4 + count * 2 + 1) // (count * 2 - 2) * 2
    return [6, *sorted(modules - 7 - i * step for i in range(count - 1))]


def _under_finder(a: int, b: int, modules: int) -> bool:
    """Say whether an alignment position falls on one of the three finder patterns."""
    return (a < 9 and b < 9) or (a < 9 and b > modules - 10) or (a > modules - 10 and b < 9)


def _template(size: int) -> np.ndarray:
    """Return the finder (size 7) or alignment (size 5) pattern at the working scale."""
    pattern = np.full((size, size), 255, np.uint8)
    pattern[0, :] = pattern[-1, :] = pattern[:, 0] = pattern[:, -1] = 0
    if size == 7:
        pattern[2:5, 2:5] = 0
    else:
        pattern[2, 2] = 0
    return cv2.resize(pattern, (size * MODULE_PX, size * MODULE_PX), interpolation=cv2.INTER_NEAREST)


def _find(image: np.ndarray, template: np.ndarray, centre: tuple[float, float]) -> tuple[int, int] | None:
    """Return the best match of ``template`` within three modules of ``centre``, if good enough."""
    half = template.shape[0] // 2
    reach = 3 * MODULE_PX + half
    left, top = int(centre[0] - reach), int(centre[1] - reach)
    right, bottom = int(centre[0] + reach), int(centre[1] + reach)
    if left < 0 or top < 0 or right > image.shape[1] or bottom > image.shape[0]:
        return None
    scores = cv2.matchTemplate(image[top:bottom, left:right], template, cv2.TM_CCOEFF_NORMED)
    _, score, _, best = cv2.minMaxLoc(scores)
    if score < MIN_PATTERN_SCORE:
        return None
    return left + best[0] + half, top + best[1] + half


def _spline(ideal: np.ndarray, found: np.ndarray) -> Callable[[np.ndarray], np.ndarray]:
    """Return the thin-plate spline that maps the ``ideal`` points onto the ``found`` ones."""
    count = len(ideal)

    def kernel(points: np.ndarray) -> np.ndarray:
        distance = np.linalg.norm(points[:, None] - ideal[None], axis=2)
        return np.where(distance > 0, distance * distance * np.log(distance + 1e-9), 0)

    affine = np.hstack([np.ones((count, 1)), ideal])
    system = np.zeros((count + 3, count + 3))
    system[:count, :count] = kernel(ideal) + SPLINE_RIDGE * np.eye(count)
    system[:count, count:] = affine
    system[count:, :count] = affine.T
    weights = np.linalg.solve(system, np.vstack([found, np.zeros((3, 2))]))

    def transform(points: np.ndarray) -> np.ndarray:
        rest = np.hstack([np.ones((len(points), 1)), points])
        mapped: np.ndarray = kernel(points) @ weights[:count] + rest @ weights[count:]
        return mapped

    return transform


def _unbend(flat: np.ndarray, spline: Callable[[np.ndarray], np.ndarray], modules: int) -> np.ndarray:
    """Return ``flat`` resampled so that each module lands on its grid cell."""
    side = flat.shape[0]
    # The spline is evaluated on module corners only and interpolated between them.
    steps = np.arange(-QUIET_MODULES, modules + QUIET_MODULES + 1, dtype=np.float64)
    x, y = np.meshgrid(steps, steps)
    corners = spline(np.stack([x.ravel(), y.ravel()], axis=1)).reshape((*x.shape, 2))
    maps = corners.astype(np.float32)
    map_x = cv2.resize(maps[..., 0], (side, side), interpolation=cv2.INTER_LINEAR)
    map_y = cv2.resize(maps[..., 1], (side, side), interpolation=cv2.INTER_LINEAR)
    return cv2.remap(flat, map_x, map_y, cv2.INTER_CUBIC, borderValue=255)


def _shift_fields(canon: _Canon, is_late: Callable[[], bool]) -> Iterator[_Shifts]:
    """Yield the plain spline, then each phase lock with each whole-module offset."""
    still = np.zeros((2, 2), np.float32)
    yield _Shifts(np.array([0, canon.modules], np.float32), still, still)
    for tile in PHASE_TILES:
        if is_late():
            return
        phase = _phase_lock(canon, tile)
        for x, y in product(PHASE_OFFSETS, PHASE_OFFSETS):
            yield _Shifts(phase.centres, phase.dx + x * MODULE_PX, phase.dy + y * MODULE_PX)


def _phase_lock(canon: _Canon, tile: int) -> _Shifts:
    """Find per tile the sub-module shift that puts the edge energy on the grid lines."""
    smooth = cv2.GaussianBlur(canon.image, (0, 0), 1.0).astype(np.float32)
    edges_x = np.abs(cv2.Sobel(smooth, cv2.CV_32F, 1, 0, ksize=3))
    edges_y = np.abs(cv2.Sobel(smooth, cv2.CV_32F, 0, 1, ksize=3))
    last = canon.modules - tile
    starts = list(range(0, last + 1, tile // 2))
    if starts[-1] != last:
        starts.append(last)
    dx = np.zeros((len(starts), len(starts)), np.float32)
    dy = dx.copy()
    span = tile * MODULE_PX
    for (row, top), (column, left) in product(enumerate(starts), enumerate(starts)):
        y, x = (top + QUIET_MODULES) * MODULE_PX, (left + QUIET_MODULES) * MODULE_PX
        dx[row, column] = _shift(edges_x[y : y + span, x : x + span].sum(axis=0))
        dy[row, column] = _shift(edges_y[y : y + span, x : x + span].sum(axis=1))
    centres = np.array(starts, np.float32) + tile / 2
    return _Shifts(centres, _unwrap(dx, 1), _unwrap(dy, 0))


def _shift(profile: np.ndarray) -> int:
    """Return where the module boundaries are in ``profile``, as a shift within half a module."""
    peak = int(np.argmax(profile.reshape(-1, MODULE_PX).sum(axis=0)))
    return peak if peak < MODULE_PX / 2 else peak - MODULE_PX


def _unwrap(shifts: np.ndarray, axis: int) -> np.ndarray:
    """Make the wrapped shifts continuous: along ``axis``, then line up the lines with each other."""
    continuous = np.unwrap(shifts, period=MODULE_PX, axis=axis)
    lead = np.take(continuous, 0, axis=axis)
    continuous = continuous + np.expand_dims(np.unwrap(lead, period=MODULE_PX) - lead, axis)
    # Anchor on the whole-module offset that keeps the mean closest to zero.
    return (continuous - MODULE_PX * np.round(continuous.mean() / MODULE_PX)).astype(np.float32)


def _samples(canon: _Canon, shifts: _Shifts) -> Iterator[np.ndarray]:
    """Yield the clean symbol sampled at the shifted module centres, once per bias."""
    at = np.arange(canon.modules) + 0.5

    def spread(grid: np.ndarray) -> np.ndarray:
        rows = np.stack([np.interp(at, shifts.centres, row) for row in grid])
        return np.stack([np.interp(at, shifts.centres, column) for column in rows.T], axis=1)

    x, y = np.meshgrid(at, at)
    last = canon.image.shape[0] - 1
    columns = np.clip(((x + QUIET_MODULES) * MODULE_PX + spread(shifts.dx)).round(), 0, last)
    rows = np.clip(((y + QUIET_MODULES) * MODULE_PX + spread(shifts.dy)).round(), 0, last)
    picked = rows.astype(int), columns.astype(int)
    for bias in BIASES:
        dark = canon.core[picked] < canon.local[picked] - bias
        symbol = np.full((canon.modules + 8, canon.modules + 8), 255, np.uint8)
        symbol[4:-4, 4:-4] = np.where(dark, 0, 255)
        yield cv2.resize(symbol, None, fx=6, fy=6, interpolation=cv2.INTER_NEAREST)


def _decode(images: Iterator[np.ndarray], version: int) -> str | None:
    """Return the first checked text of a symbol of ``version`` among ``images``."""
    for image in images:
        for result in zxingcpp.read_barcodes(image, formats=FORMATS):
            if result.valid and cast("dict[str, str]", result.extra).get("Version") == str(version):
                return result.text
    return None
