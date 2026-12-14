"""Find catalog records by part of a name, a legal name, a RUC or a product alias (R-C4)."""

import unicodedata
from collections.abc import Collection
from dataclasses import dataclass
from typing import Any, Final, Literal

from psycopg import AsyncConnection
from psycopg.rows import class_row

HitKind = Literal["supplier", "vendor", "customer", "product", "category"]

_MIN_LENGTH: Final = 2
_MAX_WORDS: Final = 8
PAGE_SIZE: Final = 9

# catalog_fold folds both sides, so a query is never folded differently from the stored text; it
# leaves LIKE's wildcards and escapes alone. The translate on top reads "ã" and "õ" as "a" and "o"
# (catalog_fold keeps them) and a decimal comma as a point, so "2.25" finds "2,25" and "Sao" finds "São".
# Words that fold alike count once.
# A record matches when no word is missing from all of its columns. A NULL column is read as '':
# with NULL, "NOT (... OR NULL)" would let any word through.
_SEARCH: Final = """
WITH words AS (
    SELECT translate(catalog_fold(typed.pattern), 'ãõ,', 'ao.') AS pattern
    FROM unnest(%(patterns)s::text[]) WITH ORDINALITY AS typed(pattern, position)
    GROUP BY 1
    ORDER BY min(typed.position)
    LIMIT %(max_words)s
),
hits AS (
    SELECT CASE s.kind WHEN 'supplier' THEN 1 WHEN 'vendor' THEN 2 ELSE 3 END AS rank, s.kind, s.id,
           s.short_name AS title, coalesce(s.legal_name, '') AS detail, s.sunat_estado, s.sunat_condicion
    FROM catalog_parties s
    WHERE s.hidden_at IS NULL AND NOT EXISTS (
        SELECT 1 FROM words w WHERE NOT (
            translate(catalog_fold(s.short_name), 'ãõ,', 'ao.') LIKE w.pattern
            OR translate(catalog_fold(coalesce(s.legal_name, '')), 'ãõ,', 'ao.') LIKE w.pattern
            OR coalesce(s.ruc, '') LIKE w.pattern
        )
    )
    UNION ALL
    SELECT 4, 'product', p.id, p.name, c.name, NULL, NULL
    FROM catalog_products p
    JOIN catalog_categories c ON c.id = p.category_id
    WHERE p.hidden_at IS NULL AND p.merged_into IS NULL AND NOT EXISTS (
        SELECT 1 FROM words w WHERE NOT (
            translate(catalog_fold(p.name), 'ãõ,', 'ao.') LIKE w.pattern
            OR EXISTS (
                SELECT 1 FROM catalog_aliases a
                WHERE a.product_id = p.id AND translate(catalog_fold(a.raw), 'ãõ,', 'ao.') LIKE w.pattern
            )
        )
    )
    UNION ALL
    SELECT 5, 'category', c.id, c.name, (
        SELECT count(*) FROM catalog_products p
        WHERE p.category_id = c.id AND p.hidden_at IS NULL AND p.merged_into IS NULL
    )::text, NULL, NULL
    FROM catalog_categories c
    JOIN catalog_groups g ON g.id = c.group_id
    WHERE c.hidden_at IS NULL AND g.hidden_at IS NULL AND g.purpose = 'catalog' AND NOT EXISTS (
        SELECT 1 FROM words w WHERE NOT (translate(catalog_fold(c.name), 'ãõ,', 'ao.') LIKE w.pattern)
    )
)
SELECT kind, id, title, detail, sunat_estado, sunat_condicion FROM hits
WHERE kind = ANY(%(kinds)s::text[])
ORDER BY rank, catalog_fold(title), id
OFFSET %(offset)s LIMIT %(limit)s
"""


@dataclass(frozen=True)
class Hit:
    """One found record.

    ``detail`` is a party's legal name ('' without one), a product's category or a category's
    number of products. ``sunat_estado`` and ``sunat_condicion`` are a party's, None otherwise.
    """

    kind: HitKind
    id: int
    title: str
    detail: str
    sunat_estado: str | None = None
    sunat_condicion: str | None = None


async def search(
    conn: AsyncConnection[Any],
    text: str,
    *,
    kinds: Collection[HitKind],
    offset: int = 0,
    limit: int = PAGE_SIZE,
) -> list[Hit]:
    """Return one page of the records of ``kinds`` that hold every word of ``text`` (R-C4).

    Case and the accents ``catalog_fold`` knows do not count, and the words may be in any order
    and in different columns of a record. Only the first 8 different words are looked for. Hidden
    and merged records never match. Ordered by kind (supplier, vendor, customer, product, category), then
    title. A text under 2 characters finds nothing.
    """
    # NFC is not a fold: an accent typed as a separate combining mark becomes the one stored.
    typed = unicodedata.normalize("NFC", text).strip()
    if len(typed) < _MIN_LENGTH:
        return []
    params = {
        "patterns": [_contains(word) for word in typed.split()],
        "max_words": _MAX_WORDS,
        "kinds": list(kinds),
        "offset": offset,
        "limit": limit,
    }
    async with conn.cursor(row_factory=class_row(Hit)) as cur:
        await cur.execute(_SEARCH, params)
        return await cur.fetchall()


def _contains(word: str) -> str:
    """Return the LIKE pattern for a text that holds ``word`` as written."""
    escaped = word.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"
