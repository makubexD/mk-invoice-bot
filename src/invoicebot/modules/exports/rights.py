"""Who may do what to an operation (R-E2): one predicate for every screen and button.

The Ventas actions are ``sales.api.may_change``'s to answer, and the representative's one
confirmation belongs to the gate (R-E5).
"""

from __future__ import annotations

from typing import Literal

from invoicebot.modules.exports import ids

#: ``work`` is seeing every operation and doing any step that is not named here.
Action = Literal["work", "confirm", "cancel", "see_collected"]


def allowed(areas: frozenset[str], action: Action) -> bool:
    """Whether ``areas`` allow ``action``: the admin everything, ``embarques`` only the work."""
    return "admin" in areas or (action == "work" and ids.AREA in areas)
