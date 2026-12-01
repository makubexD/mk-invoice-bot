"""The catalog's description normaliser."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from invoicebot.modules.catalog.normalize import fold, load_dictionary, normalize

_DICTIONARY = load_dictionary(None)


@pytest.mark.parametrize(
    ("raw", "key", "size", "pack"),
    [
        ("PANETON D'ONOFRIO 900GR CJ X 6", "DONOFRIO PANETON 900 G X6", "900 G", 6),
        ("Panetón 900 g caja x6", "PANETON 900 G X6", "900 G", 6),
        ("INCA KOLA 500ML PQ X 12", "INCA KOLA 500 ML X12", "500 ML", 12),
        ("Inca Kola 500 ml paquete x12", "INCA KOLA 500 ML X12", "500 ML", 12),
        ("Inca Kola 500 ml caja x24", "INCA KOLA 500 ML X24", "500 ML", 24),
        ("FANTA KOLA INGLESA X 2.25 LT X 6 UN", "FANTA INGLESA KOLA 2.25 L X6", "2.25 L", 6),
        ("Kola inglesa 2,25 L x6", "INGLESA KOLA 2.25 L X6", "2.25 L", 6),
        ("Kola Inglesa 2.25 L · caja x6", "INGLESA KOLA 2.25 L X6", "2.25 L", 6),
        ("Agua San Luis 1.5ML", "AGUA LUIS SAN 1.5 L", "1.5 L", None),
        ("GASEOSA COCA COLA 3LTS", "COCA COLA 3 L", "3 L", None),
        ("Turrón 450 g", "TURRON 450 G", "450 G", None),
        ("turron 450", "450 TURRON", None, None),
        ("X 6", "X6", None, 6),
    ],
)
def test_normalize_gives_key_size_and_pack(raw: str, key: str, size: str | None, pack: int | None) -> None:
    """R-C13: a description becomes a merge key, with size and pack apart."""
    result = normalize(raw, _DICTIONARY)

    assert (result.key, result.size, result.pack) == (key, size, pack)


def test_pack_alone_has_no_brand_tokens() -> None:
    """R-C13: a description that is only a pack has no brand-item tokens."""
    result = normalize("X 6", _DICTIONARY)

    assert (result.tokens, result.pack) == ((), 6)


def test_dictionary_file_replaces_the_default(tmp_path: Path) -> None:
    """R-C13: the filler words come from the dictionary file that is named."""
    path = tmp_path / "dictionary.yaml"
    path.write_text(
        "units: {L: [L, LT, LTS, LITRO, LITROS], ML: [ML], G: [G, GR, GRS, GRAMO, GRAMOS],"
        " KG: [KG, KGS, KILO, KILOS]}\n"
        "pack_words: [CJ, CAJA, CAJAS, PQ, PAQ, PAQUETE, FARDO, PACK, DISPLAY, BOLSA]\n"
        "filler: [GASEOSA, UN, UND, UNID, UNIDAD, UNIDADES, DE, X, AGUA]\n",
        encoding="utf-8",
    )

    result = normalize("Agua San Luis 1.5ML", load_dictionary(path))

    assert result.key == "LUIS SAN 1.5 L"


def test_fold_drops_accents_and_case() -> None:
    """R-C4: search text is compared without accents and case."""
    assert fold("Panetón ÑANDÚ") == "paneton nandu"


def test_dictionary_without_units_is_refused(tmp_path: Path) -> None:
    """R-C13: a dictionary without units is refused, naming the file."""
    path = tmp_path / "no-units.yaml"
    path.write_text("pack_words: [CJ]\nfiller: [UN]\n", encoding="utf-8")

    with pytest.raises(ValueError, match=re.escape(str(path))):
        load_dictionary(path)
