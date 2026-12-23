"""Match a misread buyer to a RUC a routing rule names, by a near RUC and its name (D213, D216)."""

from __future__ import annotations

import math
from collections.abc import Iterator, Mapping
from dataclasses import replace
from difflib import SequenceMatcher
from itertools import combinations, product

from invoicebot.extract.fields import (
    BUYER_NAME,
    RUC_DOCUMENT_TYPE,
    RUC_LENGTH,
    UNCHECKED_BUYER_RUC,
    Field,
    Reading,
    Source,
)
from invoicebot.extract.padron import MIN_BUYER_NAME_RATIO, squash_name
from invoicebot.ruc import is_valid_ruc

MAX_BUYER_RUC_DIGIT_DIFFS = 3
#: How far the owner's name ratio must beat every padrón neighbour's to skip BR-R04 (D216).
MIN_NAME_MARGIN = 0.3
#: Fewest characters a squashed padrón name needs to be compared at all, so an empty one never matches.
MIN_EXPECTED_NAME_CHARS = 3
_DIGITS = "0123456789"


def _is_ruc_shaped(value: str) -> bool:
    return len(value) == RUC_LENGTH and value.isascii() and value.isdigit()


def _digit_diffs(ruc: str, read_ruc: str) -> int | None:
    """Return how many digits two RUC-shaped values differ in, or ``None`` when one is not RUC-shaped."""
    if not _is_ruc_shaped(ruc) or not _is_ruc_shaped(read_ruc):
        return None
    return sum(a != b for a, b in zip(ruc, read_ruc, strict=True))


def is_near_ruc(ruc: str, read_ruc: str) -> bool:
    """Return whether ``read_ruc`` can be a misread of ``ruc``: at most ``MAX_BUYER_RUC_DIGIT_DIFFS`` off."""
    diffs = _digit_diffs(ruc, read_ruc)
    return diffs is not None and diffs <= MAX_BUYER_RUC_DIGIT_DIFFS


def _raw_ratio(expected_name: str, read_name: str) -> float | None:
    """Return how close ``read_name`` is to a padrón name, or ``None`` when that name is too short."""
    expected = squash_name(expected_name)
    if len(expected) < MIN_EXPECTED_NAME_CHARS:
        return None
    return SequenceMatcher(None, squash_name(read_name)[: len(expected)], expected).ratio()


def _name_ratio(ruc: str, expected_name: str, read_ruc: str, read_name: str) -> float | None:
    """Return the name ratio of a near-RUC match, or ``None`` when it is no match."""
    diffs = _digit_diffs(ruc, read_ruc)
    if diffs is None or diffs > MAX_BUYER_RUC_DIGIT_DIFFS:
        return None
    ratio = _raw_ratio(expected_name, read_name)
    return ratio if ratio is not None and ratio >= MIN_BUYER_NAME_RATIO else None


def _replaced(read_ruc: str, positions: tuple[int, ...]) -> Iterator[str]:
    """Yield ``read_ruc`` with every digit at ``positions`` changed to each other digit."""
    choices = [[digit for digit in _DIGITS if digit != read_ruc[at]] for at in positions]
    for digits in product(*choices):
        chars = list(read_ruc)
        for at, digit in zip(positions, digits, strict=True):
            chars[at] = digit
        yield "".join(chars)


def neighbour_rucs(read_ruc: str, max_diffs: int) -> list[str]:
    """Return every valid RUC within ``max_diffs`` digits of ``read_ruc``, itself excluded, sorted (D216).

    At ``MAX_BUYER_RUC_DIGIT_DIFFS`` this is about 12,000 RUCs out of about 125,000
    candidates, a few tenths of a second of CPU. Raises ValueError when ``read_ruc`` is not
    11 digits or ``max_diffs`` is outside 0 to ``MAX_BUYER_RUC_DIGIT_DIFFS``.
    """
    if not _is_ruc_shaped(read_ruc):
        raise ValueError(f"a RUC has {RUC_LENGTH} digits, got {len(read_ruc)} characters")
    if not 0 <= max_diffs <= MAX_BUYER_RUC_DIGIT_DIFFS:
        raise ValueError(f"max_diffs must be 0 to {MAX_BUYER_RUC_DIGIT_DIFFS}, got {max_diffs}")
    return sorted(
        candidate
        for count in range(1, max_diffs + 1)
        for positions in combinations(range(RUC_LENGTH), count)
        for candidate in _replaced(read_ruc, positions)
        if is_valid_ruc(candidate)
    )


def own_match_distance(reading: Reading, own_ruc: str) -> int | None:
    """Return the digits between the unchecked buyer RUC and ``own_ruc`` when they are near (D216).

    ``None`` when the reading already has a buyer, has no unchecked buyer RUC, or the hint is
    more than ``MAX_BUYER_RUC_DIGIT_DIFFS`` digits away, so the caller fetches no neighbours.
    """
    hint = reading.fields.get(UNCHECKED_BUYER_RUC)
    if reading.value("num_doc_adq") is not None or hint is None:
        return None
    diffs = _digit_diffs(own_ruc, hint.value)
    return diffs if diffs is not None and diffs <= MAX_BUYER_RUC_DIGIT_DIFFS else None


def _beats_neighbours(ratio: float, read_name: str, neighbour_names: Mapping[str, str]) -> bool:
    """Return whether ``ratio`` beats the best neighbour name ratio by ``MIN_NAME_MARGIN`` (D216).

    A margin exactly ``MIN_NAME_MARGIN`` counts, float rounding included.
    """
    ratios = (_raw_ratio(name, read_name) for name in neighbour_names.values())
    best = max((value for value in ratios if value is not None), default=0.0)
    margin = ratio - best
    return margin >= MIN_NAME_MARGIN or math.isclose(margin, MIN_NAME_MARGIN)


def match_buyer(
    reading: Reading,
    names_by_ruc: Mapping[str, str],
    own_ruc: str,
    neighbour_names: Mapping[str, str],
) -> Reading:
    """Return ``reading`` with the buyer inferred when exactly one routing RUC matches.

    A routing RUC matches when it is within ``MAX_BUYER_RUC_DIGIT_DIFFS`` digits of the
    unchecked buyer RUC and the read name is similar to its razón social; the issuer's own RUC
    never matches. The result is ``inferred``, keeps the hint's source and drops both hints (D213).
    When the match is ``own_ruc``, ``neighbour_names`` holds the padrón names of the valid RUCs
    as near the hint; ``own_ruc`` and the issuer among them are ignored. When the owner's name
    ratio beats the best of them by ``MIN_NAME_MARGIN``, the source is ``padron`` and the
    confidence is the ratio, which skips BR-R04 (D216). With a buyer already read, a missing
    hint, or zero or several matches, ``reading`` is returned unchanged.
    """
    ruc_hint = reading.fields.get(UNCHECKED_BUYER_RUC)
    name_hint = reading.fields.get(BUYER_NAME)
    if reading.value("num_doc_adq") is not None or ruc_hint is None or name_hint is None:
        return reading
    issuer = reading.value("ruc_emisor")
    ratios = {
        ruc: ratio
        for ruc, name in names_by_ruc.items()
        if ruc != issuer and (ratio := _name_ratio(ruc, name, ruc_hint.value, name_hint.value)) is not None
    }
    if len(ratios) != 1:
        return reading
    ((matched, ratio),) = ratios.items()
    source: Source = ruc_hint.source
    confidence = min(ruc_hint.confidence, name_hint.confidence)
    neighbours = {ruc: name for ruc, name in neighbour_names.items() if ruc not in (own_ruc, issuer)}
    if matched == own_ruc and _beats_neighbours(ratio, name_hint.value, neighbours):
        source, confidence = "padron", ratio
    fields = {k: v for k, v in reading.fields.items() if k not in (UNCHECKED_BUYER_RUC, BUYER_NAME)}
    fields["num_doc_adq"] = Field(matched, source, confidence, "inferred")
    fields["tipo_doc_adq"] = Field(RUC_DOCUMENT_TYPE, source, confidence, "inferred")
    return replace(reading, fields=fields)
