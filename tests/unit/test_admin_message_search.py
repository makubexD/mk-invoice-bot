"""The search of Admin → Mensajes (admin spec R-A9)."""

from datetime import UTC, datetime

import pytest

from invoicebot.kernel.text_store import StoredText
from invoicebot.kernel.texts import Catalog, LiveTexts
from invoicebot.modules.admin.message_search import search


def _texts() -> LiveTexts:
    return LiveTexts(
        [
            Catalog("AD-", {"AD-012": "Envía este enlace.", "AD-011": "Y mucho más.", "AD-019": "Otro."}),
            Catalog("K-", {"K-001": "Algo falló."}),
        ]
    )


@pytest.mark.parametrize(
    ("query", "found"),
    [
        ("ENLACE", ["AD-012"]),
        ("mas", ["AD-011"]),
        ("ad-012", ["AD-012"]),
        ("AD-01", ["AD-011", "AD-012", "AD-019"]),
        ("o", ["AD-011", "AD-019", "K-001"]),
        ("zanahoria", []),
        ("   ", []),
    ],
)
def test_search_ignores_case_and_accents(query: str, found: list[str]) -> None:
    """R-A9: words and codes are found; an exact code finds only itself."""
    assert search(_texts(), query) == found


def test_search_looks_in_the_effective_text() -> None:
    """R-A9: a changed text is found by what it says now."""
    texts = _texts()
    texts.put(StoredText("AD-012", "Manda este link.", "admin", datetime(2026, 12, 7, tzinfo=UTC)))
    assert search(texts, "link") == ["AD-012"]
    assert search(texts, "enlace") == []
