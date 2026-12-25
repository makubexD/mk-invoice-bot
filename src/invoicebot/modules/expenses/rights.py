"""Who may do what with an expense (R-G23): the owner's area ``admin`` and ``gastos`` with its cover rules."""

from __future__ import annotations

from collections.abc import Collection
from typing import Literal

Action = Literal["create", "view", "change", "cancel", "change_category", "income"]

_ADMIN = "admin"
#: A customer's payment writes its money-in row with this area alone (E-D154).
_SALES = "ventas"
AREA = "gastos"
_SHARED_ACTIONS = ("view", "change")
#: What the bot acts with when the work is the owner's: the owner's right to change any expense.
OWNER_AREAS = frozenset({_ADMIN})


class ExpensesDenied(Exception):
    """The person may not do ``action``."""

    def __init__(self, action: Action) -> None:
        super().__init__(f"not allowed: {action}")
        self.action = action


def allowed(
    areas: Collection[str],
    action: Action,
    *,
    person: str,
    created_by: str | None = None,
    covered: Collection[str] = frozenset(),
) -> bool:
    """Say whether ``person``, holding ``areas``, may do ``action`` on an expense created by ``created_by``.

    ``covered`` are the people whose work the person covers now: they may view and change what those
    people created, but not cancel it or change its category.
    """
    if _ADMIN in areas:
        return True
    if action == "income":
        return _SALES in areas
    if AREA not in areas:
        return False
    if action == "create":
        return True
    if action in _SHARED_ACTIONS:
        return created_by == person or (created_by is not None and created_by in covered)
    return created_by == person


def require(
    areas: Collection[str],
    action: Action,
    *,
    person: str,
    created_by: str | None = None,
    covered: Collection[str] = frozenset(),
) -> None:
    """Raise ``ExpensesDenied`` unless ``allowed``."""
    if not allowed(areas, action, person=person, created_by=created_by, covered=covered):
        raise ExpensesDenied(action)
