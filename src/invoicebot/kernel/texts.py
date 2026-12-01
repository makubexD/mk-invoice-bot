"""Text catalogs: build, merge and check the Spanish texts a person sees (R-K5)."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path

_RESERVED_PREFIX = "BR-"


@dataclass(frozen=True)
class Catalog:
    """One module's texts, all ids starting with its own prefix."""

    prefix: str
    entries: Mapping[str, str]

    def text(self, text_id: str, **values: object) -> str:
        """Return the text for ``text_id`` with its placeholders filled in."""
        return self.entries[text_id].format(**values)


def merge(catalogs: Iterable[Catalog]) -> dict[str, str]:
    """Merge catalogs, rejecting duplicate ids, foreign ids and the reserved ``BR-`` prefix."""
    merged: dict[str, str] = {}
    for catalog in catalogs:
        if catalog.prefix == _RESERVED_PREFIX:
            raise ValueError(f"the prefix {_RESERVED_PREFIX} is reserved for capture")
        for text_id, text in catalog.entries.items():
            if not text_id.startswith(catalog.prefix):
                raise ValueError(f"{text_id} does not start with its catalog prefix {catalog.prefix}")
            if text_id in merged:
                raise ValueError(f"duplicate text id {text_id}")
            merged[text_id] = text
    return merged


def spec_rows(path: Path, prefix: str) -> dict[str, str]:
    """Read the ``| <prefix>... | text |`` table rows of a spec file as id to text.

    A table cell cannot hold a line break, so the spec writes one as ``\\n``.
    """
    rows: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith(f"| {prefix}"):
            cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
            rows[cells[0]] = cells[1].replace("\\n", "\n")
    return rows
