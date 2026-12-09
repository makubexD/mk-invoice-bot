"""Who may do what to an operation (R-E2): one predicate for every screen and button.

The Ventas actions are ``sales.api.may_change``'s to answer, and the representative's one
confirmation belongs to the gate (R-E5).
"""

from __future__ import annotations

from typing import Literal

from invoicebot.modules.exports import ids
from invoicebot.modules.exports.settings import CollectedVisibleTo

#: ``work`` is seeing every operation and doing any step that is not named here.
#: ``issue`` is "Emitir" (R-E36).
Action = Literal["work", "confirm", "cancel", "accept", "approve", "issue"]


def sees_collected(areas: frozenset[str], visible_to: CollectedVisibleTo) -> bool:
    """Whether ``areas`` see the amount collected, as Ajustes says (E-D419)."""
    return "admin" in areas or (visible_to == ids.AREA and ids.AREA in areas)


def allowed(areas: frozenset[str], action: Action) -> bool:
    """Whether ``areas`` allow ``action``: the admin everything, ``embarques`` only the work."""
    return "admin" in areas or (action == "work" and ids.AREA in areas)
