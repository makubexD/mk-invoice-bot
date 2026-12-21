"""Area access from the capture role and the grants (R-K11)."""

from __future__ import annotations

import pytest

from invoicebot.channels.base import SenderRole
from invoicebot.kernel.access import areas_for, may_revoke
from invoicebot.kernel.registry import AREA_TITLES, AREAS


@pytest.mark.parametrize("role", ["owner", "admin"])
def test_areas_for_owner_or_admin_without_grants_gets_every_area(role: SenderRole) -> None:
    """R-K11 the owner and config admins hold every area with no grant rows, except colaborador (R-PD1)."""
    assert areas_for(role, frozenset()) == frozenset(AREAS) - {"colaborador"}


def test_areas_for_owner_or_admin_never_holds_colaborador() -> None:
    """R-PD1 the owner and config admins never hold colaborador, and still hold every other area."""
    for role in ("owner", "admin"):
        areas = areas_for(role, frozenset())
        assert "colaborador" not in areas
        assert areas == frozenset(AREAS) - {"colaborador"}
        assert "contenedor" in areas
    assert areas_for("sender", frozenset({"colaborador"})) == frozenset({"colaborador"})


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
        ("admin", "gastos", False),
        ("sender", "gastos", True),
        ("owner", "colaborador", True),
        ("sender", "colaborador", True),
    ],
)
def test_may_revoke_protects_every_area_of_owner_and_admins(
    target_role: SenderRole, area: str, expected: bool
) -> None:
    """R-K11 the owner and config admins always hold every area; a sender's grants can be revoked."""
    assert may_revoke(target_role, area) is expected


def test_gastos_is_a_business_area_everyone_in_charge_holds() -> None:
    """R-G1 the owner and admins hold gastos, a sender holds it when granted, and it is titled "Gastos"."""
    assert "gastos" in areas_for("owner", frozenset())
    assert "gastos" in areas_for("admin", frozenset())
    assert areas_for("sender", frozenset({"gastos"})) == frozenset({"gastos"})
    assert AREA_TITLES["gastos"] == "Gastos"
    assert [a for a in AREAS if a not in {"admin", "catalogo"}] == [
        "ventas",
        "compras",
        "embarques",
        "gastos",
        "recibos",
        "contenedor",
        "colaborador",
    ]
