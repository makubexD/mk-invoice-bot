"""Who may do what in the catalog, by the areas a person holds (R-C18)."""

from collections.abc import Set as AbstractSet
from typing import Literal, get_args

Action = Literal[
    "view_suppliers",
    "view_products",
    "view_prices",
    "view_customers",
    "add_supplier",
    "edit_supplier",
    "edit_bank",
    "add_customer",
    "edit_customer",
    "add_contact",
    "add_branch",
    "add_product",
    "edit_product",
    "add_price",
    "merge",
    "hide",
    "categories",
    "doubts",
    "add_vendor",
    "view_payees",
    "pick_categories",
    "view_bank",
    "set_net_weight",
    "restore",
    "edit_vendor_email",
]

#: What only ``gastos`` and the admin do: the expenses module's way into the catalog (E-D046).
_EXPENSES_ONLY: frozenset[Action] = frozenset({"add_vendor", "view_payees", "pick_categories"})

_RIGHTS: dict[str, frozenset[Action]] = {
    "admin": frozenset(get_args(Action)),
    # Everything the cleanup needs; the bank account stays the admin's (R-C18).
    # The invoice address of a payee decides what registers by itself: the admin's alone (E-D888).
    "catalogo": frozenset(get_args(Action)) - {"edit_bank", "edit_vendor_email"} - _EXPENSES_ONLY,
    "gastos": _EXPENSES_ONLY,
    "compras": frozenset(
        {
            "view_suppliers",
            "view_products",
            "view_prices",
            "view_bank",
            "add_supplier",
            "edit_supplier",
            "add_contact",
            "add_branch",
            "add_product",
            "edit_product",
            "add_price",
        }
    ),
    "ventas": frozenset({"view_products", "view_customers", "add_customer", "edit_customer", "add_product"}),
    # Where goods load and what the export invoice must say; no price, account or payee (R-E6, R-E24).
    "embarques": frozenset({"view_suppliers", "view_products", "view_customers", "set_net_weight"}),
    # Read-only list with cost prices for a partner collaborator; nothing that writes (R-PD3).
    "colaborador": frozenset({"view_suppliers", "view_products", "view_prices"}),
}


class CatalogDenied(Exception):
    """The caller's areas do not allow a catalog action."""

    def __init__(self, action: Action) -> None:
        super().__init__(action)
        self.action = action


def allowed(areas: AbstractSet[str], action: Action) -> bool:
    """Return whether any of ``areas`` allows ``action``."""
    return any(action in _RIGHTS.get(area, frozenset()) for area in areas)


def require(areas: AbstractSet[str], action: Action) -> None:
    """Check that ``areas`` allow ``action``.

    Raises:
        CatalogDenied: when none of the areas allows it.
    """
    if not allowed(areas, action):
        raise CatalogDenied(action)
