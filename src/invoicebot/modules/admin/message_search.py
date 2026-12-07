"""Find a text by its code or by words of what it says (admin spec R-A9)."""

import unicodedata

from invoicebot.kernel.texts import LiveTexts


def _plain(text: str) -> str:
    """``text`` without case or accents."""
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(char for char in decomposed if not unicodedata.combining(char)).casefold()


def search(texts: LiveTexts, query: str) -> list[str]:
    """Return the ids matching ``query``, by catalog and then id; an exact id returns only itself."""
    wanted = _plain(query.strip())
    if not wanted:
        return []
    ids = [text_id for catalog in texts.catalogs for text_id in sorted(catalog.entries)]
    exact = [text_id for text_id in ids if _plain(text_id) == wanted]
    return exact or [
        text_id for text_id in ids if wanted in _plain(text_id) or wanted in _plain(texts[text_id])
    ]
