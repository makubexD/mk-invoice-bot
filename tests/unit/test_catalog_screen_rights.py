"""Every catalog screen asks for its right before it does anything (R-C18)."""

from types import SimpleNamespace
from typing import cast

import pytest

from invoicebot.modules.catalog import api as _api  # noqa: F401  # registers the screens
from invoicebot.modules.catalog import handler
from invoicebot.modules.catalog.rights import Action, CatalogDenied, allowed

_TABLES = {"screen": handler.SCREENS, "step": handler.STEPS}


def _each(action: Action, **names: str) -> list[tuple[str, str, Action]]:
    return [(kind, name, action) for kind, listed in names.items() for name in listed.split()]


EXPECTED = [
    # screens_contacts
    *_each("view_suppliers", screen="contacts branches"),
    *_each("add_contact", screen="newcontact conrole", step="con_name con_role con_role_typed con_reach"),
    *_each(
        "add_branch",
        screen="newbranch brsvc branexo",
        step="br_name br_address br_services br_anexo",
    ),
    # screens_suppliers
    *_each(
        "add_supplier",
        screen="newsupplier suppick supkeep supdrop supname supother supcat",
        step="sup_ruc sup_pick_ruc sup_flagged sup_name sup_categories",
    ),
    *_each("view_suppliers", screen="supplier", step="sup_card"),
    *_each("view_prices", screen="supprices"),
    *_each(
        "edit_supplier",
        screen="supedit supemail supterms supcur supcats",
        step="sup_edit_name sup_email sup_currency sup_terms",
    ),
    *_each(
        "edit_bank",
        screen="supbank supbankcur",
        step="sup_bank_name sup_bank_account sup_bank_currency",
    ),
]


async def _press(kind: str, name: str, areas: frozenset[str]) -> None:
    ctx = cast(handler.CatalogContext, SimpleNamespace(areas=areas))
    await _TABLES[kind][name](ctx, None, "")  # type: ignore[arg-type]  # refused before the message is read


@pytest.mark.parametrize(("kind", "name", "action"), EXPECTED)
async def test_screen_declares_its_right(kind: str, name: str, action: Action) -> None:
    """R-C18: the registration records the right and refuses a caller with no area."""
    assert handler.NEEDS[(kind, name)] == action
    with pytest.raises(CatalogDenied) as denied:
        await _press(kind, name, frozenset())
    assert denied.value.action == action


async def test_ventas_cannot_add_a_contact() -> None:
    """R-C18: an area that does not hold the right is refused, not only no area at all."""
    with pytest.raises(CatalogDenied):
        await _press("screen", "newcontact", frozenset({"ventas"}))


def test_only_the_admin_edits_a_bank_account() -> None:
    """R-C18: ``compras`` edits a supplier but not its bank account."""
    assert allowed(frozenset({"compras"}), "edit_supplier")
    assert not allowed(frozenset({"compras"}), "edit_bank")
    assert allowed(frozenset({"admin"}), "edit_bank")
