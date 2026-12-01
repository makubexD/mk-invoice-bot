"""Area access from the capture role and the grants (R-K11)."""

from __future__ import annotations

import pytest

from invoicebot.channels.base import SenderRole
from invoicebot.kernel.access import areas_for, may_revoke
from invoicebot.kernel.registry import AREAS


@pytest.mark.parametrize("role", ["owner", "admin"])
def test_areas_for_owner_or_admin_without_grants_gets_every_area(role: SenderRole) -> None:
    """R-K11 the owner and config admins hold every area with no grant rows."""
    assert areas_for(role, frozenset()) == frozenset(AREAS)


@pytest.mark.parametrize("granted", [frozenset({"ventas"}), frozenset()])
def test_areas_for_sender_gets_only_granted(granted: frozenset[str]) -> None:
    """R-K11 a sender holds exactly the areas granted to them."""
    assert areas_for("sender", granted) == granted


@pytest.mark.parametrize(
    ("target_role", "area", "expected"),
    [
        ("owner", "admin", False),
        ("admin", "admin", False),
        ("owner", "ventas", False),
        ("admin", "ventas", False),
        ("sender", "admin", True),
        ("sender", "ventas", True),
    ],
)
def test_may_revoke_protects_every_area_of_owner_and_admins(
    target_role: SenderRole, area: str, expected: bool
) -> None:
    """R-K11 the owner and config admins always hold every area; a sender's grants can be revoked."""
    assert may_revoke(target_role, area) is expected
