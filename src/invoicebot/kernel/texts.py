"""Text catalogs: build, merge and check the Spanish texts a person sees (R-K5)."""

from __future__ import annotations

import logging
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path

from invoicebot.kernel.text_check import LABEL, MESSAGE, TextKind, check_edit
from invoicebot.kernel.text_store import StoredText

_RESERVED_PREFIX = "BR-"

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Catalog:
    """One module's texts, all ids starting with its own prefix."""

    prefix: str
    entries: Mapping[str, str]
    #: The area name "Por área" shows (admin spec R-A10).
    title: str = ""
    #: Only the ids that are not a ``MESSAGE``.
    kinds: Mapping[str, TextKind] = field(default_factory=dict)
    #: Placeholder to its meaning and an example, keyed ``name``, or ``<id>.name`` where one text differs.
    samples: Mapping[str, tuple[str, str]] = field(default_factory=dict)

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


class LiveTexts(Mapping[str, str]):
    """Every ERP text as it is sent now: the stored one when it is in use, else the default (R-A3).

    One instance is shared by every reader, so a change shows in the next message (E-D167).
    """

    def __init__(self, catalogs: Iterable[Catalog]) -> None:
        """Merge ``catalogs``; no stored text is in use until ``load`` or ``put``."""
        self.catalogs = tuple(catalogs)
        self._defaults = merge(self.catalogs)
        self._catalog_of = {text_id: catalog for catalog in self.catalogs for text_id in catalog.entries}
        self._changes: dict[str, StoredText] = {}

    def __getitem__(self, text_id: str) -> str:
        """Return the effective text of ``text_id``."""
        change = self._changes.get(text_id)
        return self._defaults[text_id] if change is None else change.body

    def __iter__(self) -> Iterator[str]:
        """Iterate over the ids in catalog order."""
        return iter(self._defaults)

    def __len__(self) -> int:
        """Return how many texts there are."""
        return len(self._defaults)

    def default(self, text_id: str) -> str:
        """Return the in-code text of ``text_id``."""
        return self._defaults[text_id]

    def kind(self, text_id: str) -> TextKind:
        """Return the limits of ``text_id``."""
        return self._catalog_of[text_id].kinds.get(text_id, MESSAGE)

    def sample(self, text_id: str, name: str) -> tuple[str, str]:
        """Return the meaning and the example of placeholder ``name`` in ``text_id`` (R-A14)."""
        samples = self._catalog_of[text_id].samples
        return samples.get(f"{text_id}.{name}") or samples[name]

    def other_labels(self, text_id: str) -> list[str]:
        """Return the effective texts of the other labels in the catalog of ``text_id``."""
        kinds = self._catalog_of[text_id].kinds
        return [self[other] for other, kind in kinds.items() if kind == LABEL and other != text_id]

    def change_of(self, text_id: str) -> StoredText | None:
        """Return the stored text in use for ``text_id``, if any."""
        return self._changes.get(text_id)

    def changed(self) -> list[str]:
        """Return the ids with a stored text in use, in catalog order."""
        return [text_id for text_id in self._defaults if text_id in self._changes]

    def load(self, rows: Iterable[StoredText]) -> None:
        """Use every stored row that still passes today's checks; log the ids of the others (R-A7)."""
        self._changes.clear()
        unused: list[str] = []
        for row in rows:
            if row.text_id in self._defaults and self._passes(row):
                self._changes[row.text_id] = row
            else:
                unused.append(row.text_id)
        # Judged once every row is in: a deploy may have given another label the same words.
        # And again after each drop, whose restored default may be what another stored label says.
        while clashing := [text_id for text_id in self._changes if self._clashes(text_id)]:
            for text_id in clashing:
                del self._changes[text_id]
            unused += clashing
        if unused:
            logger.warning("stored_texts_unused", extra={"text_ids": sorted(unused)})

    def put(self, row: StoredText) -> None:
        """Use ``row``, which the caller has already checked."""
        self._changes[row.text_id] = row

    def drop(self, text_id: str) -> None:
        """Return ``text_id`` to its default."""
        self._changes.pop(text_id, None)

    def _passes(self, row: StoredText) -> bool:
        return check_edit(self._defaults[row.text_id], row.body, self.kind(row.text_id)) is None

    def _clashes(self, text_id: str) -> bool:
        if self.kind(text_id) != LABEL:
            return False
        return self[text_id].casefold() in {label.casefold() for label in self.other_labels(text_id)}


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
