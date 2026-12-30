"""Which owner rows can be adopted, which hand folder a row names and whether a total fits its rows.

Pure rules for "Fila pendiente" (R-G70 to R-G73); nothing here reads the database or Drive.
"""

from __future__ import annotations

from collections.abc import Collection, Sequence
from decimal import Decimal
from typing import Literal

from invoicebot.kernel.storage import DriveItem
from invoicebot.modules.expenses import capture_pick, names
from invoicebot.modules.expenses.records import BookRow

_ADOPTABLE_ORIGINS = frozenset({"owner", "backfill"})


def adoptable(row: BookRow, *, with_document: bool = False) -> bool:
    """Say whether an owner's row may take documents through the bot (R-G70).

    It must be a present row of money out, with a date and one amount, tied to no expense, that carries the
    pending mark; with ``with_document`` a concept that already cites a document counts too ("Otra fila").
    """
    if (
        row.origin not in _ADOPTABLE_ORIGINS
        or row.kind != "expense"
        or row.expense_id is not None
        or row.state != "present"
        or row.row_date is None
        or (row.out_pen is None) == (row.out_usd is None)
    ):
        return False
    if names.WAITS_FOR_INVOICE.search(row.concept):
        return True
    parsed = names.parse_concept(row.concept)
    return with_document and parsed is not None and parsed.doc is not None


def payee_of(row: BookRow, labels: Collection[str] = ()) -> tuple[int | None, str | None]:
    """Return the number and the folded name a row's concept names, or ``(None, None)`` when it names none."""
    parsed = names.parse_concept(row.concept)
    if parsed is not None:
        key = names.folder_key(f"{names.nn_text(parsed.nn)}_{parsed.name}", labels)
        return key if key is not None else (None, None)
    words = names.fold_name(" ".join(names.HAND_PENDING_MARK.sub(" ", row.concept).split()))
    return (None, words or None)


def pick_folder(
    children: Sequence[DriveItem], nn: int | None, key: str, labels: Collection[str] = ()
) -> DriveItem | None:
    """Return the hand folder a row names: by number and name, else by name (R-G71).

    A folder with the row's number but another name is another vendor's, so it is never taken. Two folders
    that match give None, since nobody can tell which one is meant.
    """
    keyed = [(item, names.folder_key(item.name, labels)) for item in children if item.is_folder]
    for matches in (
        [item for item, found in keyed if found is not None and nn is not None and found == (nn, key)],
        [item for item, found in keyed if found is not None and found[1] == key],
    ):
        if matches:
            return matches[0] if len(matches) == 1 else None
    return None


def fit(
    total: Decimal, currency: str, rows: Sequence[BookRow], limit_percent: int
) -> Literal["exact", "over", "mismatch"]:
    """Say whether an invoice's total fits the rows that pay it (R-G73).

    ``exact``: the rows' sum in ``currency`` is the total. ``over``: one row above the total by at most the
    tip limit. Anything else, another currency included, is ``mismatch``.
    """
    amounts = [row.out_usd if currency == "USD" else row.out_pen for row in rows]
    if not rows or any(amount is None for amount in amounts):
        return "mismatch"
    paid = sum((a for a in amounts if a is not None), Decimal(0))
    if paid == total:
        return "exact"
    if len(rows) == 1 and total < paid <= capture_pick.ceiling(total, limit_percent):
        return "over"
    return "mismatch"
