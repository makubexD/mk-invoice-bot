"""What an embarque's invoices and credit notes add up to (R-E25).

Here because two readers need the one rule: Embarques' invoice step and the results' sale.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from decimal import Decimal
from typing import Protocol

NOTE = "credit_note"


class Filed(Protocol):
    """One filed invoice or credit note; ``id`` grows with the order of filing."""

    @property
    def id(self) -> int: ...
    @property
    def kind(self) -> str: ...
    @property
    def doc(self) -> str | None: ...


def counted[F: Filed](filed: Sequence[F]) -> list[F]:
    """The files that are documents: those with a number, and a note or a correction still to number.

    ``filed`` is oldest first. An invoice that was never numbered, and was followed by another file,
    was a try.
    """
    first_note = next((f.id for f in filed if f.kind == NOTE), None)
    newest = filed[-1].id if filed else None
    return [
        f
        for f in filed
        if f.doc is not None
        or f.kind == NOTE
        or (f.id == newest and first_note is not None and f.id > first_note)
    ]


def _key(doc: str) -> str:
    """One number however its zeros are written: ``E001-00000012`` is ``E001-12``."""
    serie, _, number = doc.partition("-")
    return f"{serie}-{number.lstrip('0')}"


def net_of(filed: Iterable[tuple[str, str, Decimal]]) -> Decimal:
    """Invoices less credit notes, from ``(kind, number, total)``, oldest first.

    A document filed twice counts once, with what its newest file says. A document with no number yet
    (``doc`` empty) has nothing to match on, so each such file counts on its own.
    """
    newest: dict[tuple[str, str | int], Decimal] = {}
    for position, (kind, doc, total) in enumerate(filed):
        newest[(kind, _key(doc) if doc else position)] = total
    return sum((-total if kind == NOTE else total for (kind, _), total in newest.items()), Decimal(0))
