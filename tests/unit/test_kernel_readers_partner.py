"""The owner's partner texts reach the owner and config admins (R-PD1)."""

from __future__ import annotations

import pytest

from invoicebot.channels.base import SenderRole
from invoicebot.kernel.access import areas_for
from invoicebot.kernel.readers import Reader


def _reader(role: SenderRole, areas: frozenset[str]) -> Reader:
    return Reader(role, areas, True, {"PD-": "colaborador"}, {}, {})


@pytest.mark.parametrize("rule_id", ["PD-070", "PD-090"])
def test_owner_reads_the_partner_owner_texts(rule_id: str) -> None:
    """R-PD1 the owner reads PD-070 and PD-090 without holding colaborador."""
    reader = _reader("owner", areas_for("owner", frozenset()))
    assert reader.may_read(rule_id, []) is True


def test_owner_does_not_read_the_partner_desk() -> None:
    """R-PD1 the owner does not hold colaborador, so the desk text PD-010 is not for them."""
    reader = _reader("owner", areas_for("owner", frozenset()))
    assert reader.may_read("PD-010", []) is False


def test_admin_reads_the_partner_owner_texts() -> None:
    """R-PD1 a config admin reads the partner owner text PD-090."""
    reader = _reader("admin", areas_for("admin", frozenset()))
    assert reader.may_read("PD-090", []) is True


def test_colaborador_only_does_not_read_the_partner_owner_texts() -> None:
    """R-PD1 a reader holding only colaborador may not read PD-090."""
    reader = _reader("sender", frozenset({"colaborador"}))
    assert reader.may_read("PD-090", []) is False


def test_colaborador_only_reads_the_owner_only_refusal() -> None:
    """R-PD2 a collaborator who pressed a foreign record still gets PD-070."""
    reader = _reader("sender", frozenset({"colaborador"}))
    assert reader.may_read("PD-070", []) is True
