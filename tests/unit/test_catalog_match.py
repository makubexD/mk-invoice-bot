"""The matcher: exact, alias, new product and doubts."""

from __future__ import annotations

import pytest

from invoicebot.modules.catalog.match import Candidate, DoubtCandidate, Match, match, similarity
from invoicebot.modules.catalog.normalize import MergeKey, load_dictionary, normalize
from invoicebot.modules.catalog.settings import CatalogSettings

_DICTIONARY = load_dictionary(None)
_DEFAULTS = CatalogSettings()
_HIGH_THRESHOLDS = CatalogSettings(alias_threshold=0.95, doubt_threshold=0.9)


def _key(raw: str) -> MergeKey:
    return normalize(raw, _DICTIONARY)


def _candidate(product_id: int, raw: str) -> Candidate:
    return Candidate(product_id, _key(raw))


# Product ids 1 to 7 are the plan's P1 to P7.
_PRODUCTS = tuple(
    _candidate(product_id, raw)
    for product_id, raw in enumerate(
        (
            "INCA KOLA 500ML PQ X 12",
            "Kola Inglesa 2.25 L · caja x6",
            "Galleta Casino Menta 43 g x6",
            "Aceite Primor 1 L x12",
            "Panetón 900 g caja x6",
            "Chocolate Sublime 30 g x24",
            "Azúcar rubia 1 kg",
        ),
        start=1,
    )
)


def _match(
    raw: str, candidates: tuple[Candidate, ...] = _PRODUCTS, settings: CatalogSettings = _DEFAULTS
) -> Match:
    return match(_key(raw), candidates, settings)


def _doubt_only(*doubts: DoubtCandidate) -> Match:
    """A ``new`` answer whose score is its first doubt's."""
    return Match("new", None, doubts[0].score, doubts)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Inca Kola 500 ml paquete x12", Match("exact", 1, 1.0, ())),
        ("Kola Inglés 2.25 L x6", Match("alias", 2, 0.9767, ())),
        ("FANTA KOLA INGLESA X 2.25 LT X 6 UN", _doubt_only(DoubtCandidate(2, 0.88, "similar"))),
        ("Inca Kola 500 ml caja x24", _doubt_only(DoubtCandidate(1, 0.95, "pack"))),
        ("Panetón 1 kg caja x6", _doubt_only(DoubtCandidate(5, 0.8387, "size"))),
        ("Galleta Casino Fresa 43 g x6", _doubt_only(DoubtCandidate(3, 0.7857, "similar"))),
        ("Aceite Primor Clásico 1 L x12", _doubt_only(DoubtCandidate(4, 0.84, "similar"))),
        ("Aceite Primor Oro 1 L x12", _doubt_only(DoubtCandidate(4, 0.913, "similar"))),
        ("Chocolate Sublime Blanco 30 g x24", _doubt_only(DoubtCandidate(6, 0.8814, "similar"))),
        ("PANETON D'ONOFRIO 900GR CJ X 6", _doubt_only(DoubtCandidate(5, 0.7805, "similar"))),
    ],
)
def test_description_against_the_catalog(raw: str, expected: Match) -> None:
    """R-C14: exact key, alias, or a new product with the doubts the admin must answer."""
    assert _match(raw) == expected


def test_unrelated_description_is_a_new_product_without_doubts() -> None:
    """R-C14: below the doubt band the description is a new product."""
    result = _match("Arroz Costeño 1 kg")

    assert (result.kind, result.product_id, result.doubts) == ("new", None, ())


def test_description_without_brand_item_words_matches_nothing() -> None:
    """R-C14: a size or pack alone never matches, and nothing is scored."""
    assert _match("X 6") == Match("new", None, 0.0, ())


def test_description_without_brand_item_words_matches_its_own_exact_key() -> None:
    """R-C14: a size-only name is not fuzzy-matched, but the same key again is the same product, not a new one."""
    assert _match("1 kg", (_candidate(9, "1 KG"),)) == Match("exact", 9, 1.0, ())
    assert _match("1 kg", (_candidate(9, "2 KG"),)) == Match("new", None, 0.0, ())


def test_a_name_that_normalises_to_nothing_never_matches() -> None:
    """R-C14: punctuation only has an empty key; two such names are not one product."""
    assert _match("!!", (_candidate(9, "!!"),)) == Match("new", None, 0.0, ())


def test_empty_catalog_gives_a_new_product() -> None:
    """R-C14: with no candidates the best score is 0.0."""
    assert _match("Arroz Costeño 1 kg", ()) == Match("new", None, 0.0, ())


def test_similarity_is_the_rounded_token_sort_ratio_of_the_keys() -> None:
    """R-C14: the score runs from 0 to 1 and has four places."""
    assert similarity(_key("Kola Inglés 2.25 L x6"), _key("Kola Inglesa 2.25 L x6")) == 0.9767


@pytest.mark.parametrize(
    ("raw", "best_score"),
    [("Galleta Casino Fresa 43 g x6", 0.7857), ("Chocolate Sublime Blanco 30 g x24", 0.8814)],
)
def test_score_below_a_raised_doubt_band_is_no_doubt(raw: str, best_score: float) -> None:
    """R-C14: the doubt band is a setting, and it holds for strict-subset words too."""
    assert _match(raw, settings=_HIGH_THRESHOLDS) == Match("new", None, best_score, ())


def test_raised_alias_threshold_keeps_the_doubt() -> None:
    """R-C14: the alias threshold does not move the doubt band."""
    settings = CatalogSettings(alias_threshold=0.99, doubt_threshold=0.7)

    result = _match("Aceite Primor Clásico 1 L x12", settings=settings)

    assert result == _doubt_only(DoubtCandidate(4, 0.84, "similar"))


def test_exact_key_of_a_second_alias_is_exact() -> None:
    """R-C14: any alias of a product can give the exact match."""
    candidates = (*_PRODUCTS, _candidate(3, "GALLETA CASINO FRESA 43GR X6"))

    assert _match("Galleta Casino Fresa 43 g x6", candidates) == Match("exact", 3, 1.0, ())


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Inca Kola 500 ml paquete x12", Match("exact", 1, 1.0, ())),
        ("Kola Inglés 2.25 L x6", Match("alias", 2, 0.9767, ())),
    ],
)
def test_lowest_product_id_wins_a_tie(raw: str, expected: Match) -> None:
    """R-C14: equal exact or alias matches go to the lowest product id, in any candidate order."""
    copies = (_candidate(9, "INCA KOLA 500ML PQ X 12"), _candidate(8, "Kola Inglesa 2.25 L x6"))

    assert _match(raw, (*copies, *reversed(_PRODUCTS))) == expected


def test_equal_doubts_are_listed_in_id_order() -> None:
    """R-C14: two products with the same score are two doubts, lowest id first."""
    candidates = (_candidate(8, "Aceite Primor 1 L x12"), *reversed(_PRODUCTS))

    result = _match("Aceite Primor Clásico 1 L x12", candidates)

    assert result == _doubt_only(DoubtCandidate(4, 0.84, "similar"), DoubtCandidate(8, 0.84, "similar"))


def test_only_the_three_best_doubts_are_kept() -> None:
    """R-C14: of five products in the doubt band, the three highest, by score and then id."""
    candidates = tuple(
        _candidate(product_id, f"Galleta Casino Menta 43 g x{pack}")
        for product_id, pack in ((11, 1200), (12, 120), (15, 12), (14, 60), (13, 24))
    )

    result = _match("Galleta Casino Menta 43 g x6", candidates)

    assert result == _doubt_only(
        DoubtCandidate(14, 0.9825, "pack"),
        DoubtCandidate(13, 0.9474, "pack"),
        DoubtCandidate(15, 0.9474, "pack"),
    )


def test_a_size_difference_never_gives_an_alias() -> None:
    """R-C14: another size is another product, even above the alias threshold."""
    result = _match("Chocolate Sublime 35 g x24")

    assert result == _doubt_only(DoubtCandidate(6, 0.9615, "size"))


def test_a_product_with_two_aliases_is_one_doubt() -> None:
    """R-C14: a product counts once, with its best alias's score."""
    candidates = (
        _candidate(1, "Galleta Casino Menta 43 g x120"),
        _candidate(1, "Galleta Casino Menta 43 g x12"),
    )

    result = _match("Galleta Casino Menta 43 g x6", candidates)

    assert result == _doubt_only(DoubtCandidate(1, 0.9474, "pack"))


def test_any_alias_with_subset_words_blocks_the_alias() -> None:
    """R-C14: the subset guard looks at every alias of the product, not only the best-scoring one."""
    candidates = (_candidate(2, "Kola Inglesa 2.25 L x6"), _candidate(2, "Kola 2.25 L x6"))

    result = _match("Kola Inglés 2.25 L x6", candidates)

    assert result == _doubt_only(DoubtCandidate(2, 0.9767, "similar"))


def test_size_and_pack_come_from_the_best_scoring_alias() -> None:
    """R-C14: a weak alias with the same pack does not lend it to a strong alias with another pack."""
    candidates = (
        _candidate(2, "Bebida Amarilla 2.25 L x6"),
        _candidate(2, "Kola Inglesa 2.25 L x12"),
    )

    result = _match("Kola Inglés 2.25 L x6", candidates)

    assert result == _doubt_only(DoubtCandidate(2, 0.9091, "pack"))


@pytest.mark.parametrize(
    ("aliases", "expected"),
    [
        (
            ("Aceite Primor 1 L x13", "Aceite Primor 2 L x12"),
            _doubt_only(DoubtCandidate(4, 0.9524, "pack")),
        ),
        (
            ("Aceite Primor 1 L x13", "Aceite Primer 1 L x12"),
            _doubt_only(DoubtCandidate(4, 0.9524, "similar")),
        ),
    ],
)
def test_equally_scored_aliases_give_one_answer_in_any_order(
    aliases: tuple[str, str], expected: Match
) -> None:
    """R-C14: between equal aliases, the one that agrees on size, then pack, speaks for the product."""
    candidates = tuple(_candidate(4, raw) for raw in aliases)

    assert _match("Aceite Primor 1 L x12", candidates) == expected
    assert _match("Aceite Primor 1 L x12", candidates[::-1]) == expected


def test_oil_and_water_are_never_an_alias() -> None:
    """R-C14 E-D058: each key has a word the other lacks (Aceite, Agua), so a high score is only a doubt."""
    candidates = (_candidate(1, "Atún Florida Filete Grande en Aceite 170 g x48"),)

    assert _match("Atún Florida Filete Grande en Agua 170 g x48", candidates) == _doubt_only(
        DoubtCandidate(1, 0.9111, "similar")
    )
    assert _match("Agua Primor 1 L x12") == _doubt_only(DoubtCandidate(4, 0.8, "similar"))


def test_another_flavor_is_never_an_alias() -> None:
    """R-C14 E-D058: a different flavor word on each side is a doubt, not an alias."""
    assert _match("Galleta Casino Maní 43 g x6") == _doubt_only(DoubtCandidate(3, 0.9091, "similar"))


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Kola Inglés 2.25 L x6", Match("alias", 2, 0.9767, ())),
        ("Galleta Casino Mentas 43 g x6", Match("alias", 3, 0.9825, ())),
    ],
)
def test_a_misspelt_or_plural_word_is_still_an_alias(raw: str, expected: Match) -> None:
    """R-C14 E-D058: a close word on the other side (>= word_threshold) does not block an alias."""
    assert _match(raw) == expected


def test_a_misspelt_brand_below_the_word_threshold_is_a_doubt() -> None:
    """R-C14 E-D058: PRIMER is 0.83 from PRIMOR: it blocks the alias until word_threshold is lower."""
    assert _match("Aceite Primer 1 L x12") == _doubt_only(DoubtCandidate(4, 0.9524, "similar"))
    assert _match("Aceite Primer 1 L x12", settings=CatalogSettings(word_threshold=0.8)) == Match(
        "alias", 4, 0.9524, ()
    )


def test_own_words_below_a_raised_doubt_band_give_no_doubt() -> None:
    """R-C14 E-D058: a blocked alias below doubt_threshold is no doubt either."""
    settings = CatalogSettings(alias_threshold=0.97, doubt_threshold=0.95)

    assert _match("Galleta Casino Maní 43 g x6", settings=settings) == Match("new", None, 0.9091, ())


def test_one_alias_with_own_words_blocks_the_product() -> None:
    """R-C14 E-D058: a far alias blocks the product even when another alias is a close match (fails safe)."""
    candidates = (
        _candidate(2, "Kola Inglesa 2.25 L · caja x6"),
        _candidate(2, "Kola Rubia 2.25 L · caja x6"),
    )

    result = _match("Kola Inglés 2.25 L x6", candidates)

    assert result.kind == "new"
    assert [doubt.product_id for doubt in result.doubts] == [2]


def test_first_load_alias_grade_candidate_is_a_new_product_with_a_first_load_doubt() -> None:
    """R-C14, E-D051: with first_load a name an alias would absorb becomes a doubt, not an alias."""
    result = match(_key("Kola Inglés 2.25 L x6"), _PRODUCTS, _DEFAULTS, first_load=True)

    assert result == _doubt_only(DoubtCandidate(2, 0.9767, "first_load"))


def test_alias_grade_candidate_without_first_load_is_still_an_alias() -> None:
    """R-C14: typed text keeps the alias answer."""
    assert _match("Kola Inglés 2.25 L x6") == Match("alias", 2, 0.9767, ())


def test_first_load_exact_key_is_exact_without_a_doubt() -> None:
    """R-C14: an exact key is unchanged by first_load."""
    result = match(_key("Inca Kola 500 ml paquete x12"), _PRODUCTS, _DEFAULTS, first_load=True)

    assert result == Match("exact", 1, 1.0, ())


@pytest.mark.parametrize(
    ("raw", "doubt"),
    [
        ("FANTA KOLA INGLESA X 2.25 LT X 6 UN", DoubtCandidate(2, 0.88, "similar")),
        ("Panetón 1 kg caja x6", DoubtCandidate(5, 0.8387, "size")),
    ],
)
def test_first_load_keeps_other_doubt_reasons(raw: str, doubt: DoubtCandidate) -> None:
    """R-C14: a similar or other-size candidate gives the same doubt in both modes."""
    expected = _doubt_only(doubt)

    assert match(_key(raw), _PRODUCTS, _DEFAULTS, first_load=True) == expected
    assert _match(raw) == expected
