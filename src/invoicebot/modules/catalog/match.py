"""The matcher: which product, if any, a normalised description belongs to (R-C14, E-D058).

Pure: the caller loads the candidates and acts on the result.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final, Literal

from rapidfuzz import fuzz

from invoicebot.modules.catalog.normalize import MergeKey
from invoicebot.modules.catalog.settings import CatalogSettings

DoubtReason = Literal["size", "pack", "similar", "first_load"]

_RATIO_SCALE: Final = 100
_SCORE_PLACES: Final = 4
_MAX_DOUBTS: Final = 3


@dataclass(frozen=True)
class Candidate:
    """One normalised text of a product; a product has one candidate per alias."""

    product_id: int
    key: MergeKey


@dataclass(frozen=True)
class DoubtCandidate:
    """A product the description may belong to; the admin decides."""

    product_id: int
    score: float
    reason: DoubtReason


@dataclass(frozen=True)
class Match:
    """The matcher's answer.

    ``product_id`` is None for ``new``. A ``new`` answer's ``score`` is the best of any product, a doubt or
    not, and 0.0 when nothing was scored.
    """

    kind: Literal["exact", "alias", "new"]
    product_id: int | None
    score: float
    doubts: tuple[DoubtCandidate, ...]


@dataclass(frozen=True)
class _ScoredProduct:
    """A product against one key.

    ``score``, ``same_size`` and ``same_pack`` all describe its best-scoring alias; ``word_subset`` is true
    when any of its aliases is in a strict-subset relation with the key, and ``own_words`` is true when any
    of its aliases and the key each have a word with no close word in the other (E-D058).
    """

    product_id: int
    score: float
    same_size: bool
    same_pack: bool
    word_subset: bool
    own_words: bool


def similarity(a: MergeKey, b: MergeKey) -> float:
    """Return the token-sort ratio of the two merge keys, from 0 to 1."""
    return round(fuzz.token_sort_ratio(a.key, b.key, processor=None) / _RATIO_SCALE, _SCORE_PLACES)


def match(
    key: MergeKey,
    candidates: Sequence[Candidate],
    settings: CatalogSettings,
    *,
    first_load: bool = False,
) -> Match:
    """Match ``key`` against the candidates; their order never changes the answer.

    With ``first_load`` a product that would be an alias is not one: the answer is ``new`` and that
    product is a doubt with reason ``first_load``, so people decide whether two loaded names are one
    product (R-C14, E-D051). An exact key is unchanged.
    """
    if not key.key:
        return Match("new", None, 0.0, ())
    exact = [candidate.product_id for candidate in candidates if candidate.key.key == key.key]
    if exact:
        return Match("exact", min(exact), 1.0, ())
    if not key.tokens:  # a size or pack alone is never scored against other names
        return Match("new", None, 0.0, ())
    ranked = _rank_products(key, candidates, settings.word_threshold)
    if not first_load:
        for product in ranked:
            if _can_be_alias(product, settings.alias_threshold):
                return Match("alias", product.product_id, product.score, ())
    best_score = ranked[0].score if ranked else 0.0
    return Match("new", None, best_score, _doubts(ranked, settings, first_load=first_load))


def _rank_products(
    key: MergeKey, candidates: Sequence[Candidate], word_threshold: float
) -> list[_ScoredProduct]:
    """Score each product once, best first, then lowest id."""
    aliases: defaultdict[int, list[MergeKey]] = defaultdict(list)
    for candidate in candidates:
        aliases[candidate.product_id].append(candidate.key)
    products = [_score_product(key, product_id, keys, word_threshold) for product_id, keys in aliases.items()]
    return sorted(products, key=lambda product: (-product.score, product.product_id))


def _score_product(
    key: MergeKey, product_id: int, aliases: Sequence[MergeKey], word_threshold: float
) -> _ScoredProduct:
    # Between aliases with the same score, the one that agrees on size, then on pack, speaks for the product.
    score, same_size, same_pack = max(
        (similarity(key, alias), alias.size == key.size, alias.pack == key.pack) for alias in aliases
    )
    return _ScoredProduct(
        product_id=product_id,
        score=score,
        same_size=same_size,
        same_pack=same_pack,
        word_subset=any(_is_word_subset(key, alias) for alias in aliases),
        own_words=any(_has_own_words(key, alias, word_threshold) for alias in aliases),
    )


def _is_word_subset(a: MergeKey, b: MergeKey) -> bool:
    """Tell whether one key's brand-item words are a strict subset of the other's."""
    first, second = set(a.tokens), set(b.tokens)
    return first < second or second < first


def _has_own_words(a: MergeKey, b: MergeKey, word_threshold: float) -> bool:
    """Tell whether each key has a brand-item word with no close word in the other (E-D058)."""
    first, second = set(a.tokens) - set(b.tokens), set(b.tokens) - set(a.tokens)
    return _lacks(first, second, word_threshold) and _lacks(second, first, word_threshold)


def _lacks(words: set[str], others: set[str], word_threshold: float) -> bool:
    """Tell whether one of ``words`` has no word in ``others`` at least ``word_threshold`` close."""
    return any(
        all(fuzz.ratio(word, other, processor=None) / _RATIO_SCALE < word_threshold for other in others)
        for word in words
    )


def _can_be_alias(product: _ScoredProduct, threshold: float) -> bool:
    if product.word_subset or product.own_words:
        return False
    return product.same_size and product.same_pack and product.score >= threshold


def _doubts(
    ranked: Sequence[_ScoredProduct], settings: CatalogSettings, *, first_load: bool
) -> tuple[DoubtCandidate, ...]:
    doubts = [
        DoubtCandidate(
            product.product_id,
            product.score,
            "first_load"
            if first_load and _can_be_alias(product, settings.alias_threshold)
            else _reason(product),
        )
        for product in ranked
        if product.score >= settings.doubt_threshold
    ]
    return tuple(doubts[:_MAX_DOUBTS])


def _reason(product: _ScoredProduct) -> DoubtReason:
    if not product.same_size:
        return "size"
    if not product.same_pack:
        return "pack"
    return "similar"
