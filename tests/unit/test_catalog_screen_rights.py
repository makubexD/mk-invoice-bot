"""Every catalog screen asks for its right before it does anything (R-C18)."""

from types import SimpleNamespace
from typing import cast

import pytest

from invoicebot.modules.catalog import api as _api  # noqa: F401  # registers the screens
from invoicebot.modules.catalog import handler, ids
from invoicebot.modules.catalog.rights import Action, CatalogDenied, allowed

_TABLES = {"screen": handler.SCREENS, "step": handler.STEPS}


def _each(action: Action, **names: str) -> list[tuple[str, str, Action]]:
    return [(kind, name, action) for kind, listed in names.items() for name in listed.split()]


EXPECTED = [
    # the history screens, R-C27
    *_each("restore", screen="history recent version restore restoreok"),
    # screens_contacts
    *_each("view_suppliers", screen="contacts branches"),
    *_each("add_contact", screen="newcontact conrole", step="con_name con_role con_role_typed con_reach"),
    *_each(
        "add_branch",
        screen="newbranch brsvc branexo",
        step="br_name br_address br_services br_anexo",
    ),
    # screens_contact_edit
    *_each("view_suppliers", screen="conlist conone"),
    *_each("edit_supplier", screen="conedit"),
    *_each("hide", screen="condel conyes", step="con_confirm"),
    # screens_branch_edit
    *_each("view_suppliers", screen="brlist brone"),
    *_each("edit_supplier", screen="bredit"),
    *_each("hide", screen="brdel bryes", step="br_confirm"),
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
    # screens_customers
    *_each("view_customers", screen="customer", step="cus_card"),
    *_each(
        "edit_customer",
        screen="cusedit cusfield cusemails cusaddemail cusreps cusrep",
        step="cus_edit cus_reps",
    ),
    *_each(
        "add_customer",
        screen="newcustomer cuscountry cuscur",
        step="cus_name cus_tax cus_address cus_country cus_country_typed cus_currency cus_email",
    ),
    # screens_home
    *_each("view_suppliers", screen="suppliers", step="suppliers"),
    *_each("view_customers", screen="customers", step="customers"),
    *_each("view_products", screen="products", step="products"),
    # screens_products
    *_each("view_products", screen="product", step="prod_card"),
    *_each("edit_product", screen="prodrename produnits prodcategory", step="prod_rename"),
    *_each(
        "merge",
        screen="prodmerge prodfound prodother produnite",
        step="prod_merge_search prod_merge_confirm",
    ),
    *_each(
        "add_product",
        screen="newproduct create prodsearched prodcat prodbuy prodexport",
        step="prod_name prod_category prod_buy prod_export prod_export_typed prod_factor",
    ),
    # screens_names
    *_each(
        "merge",
        screen="prodnames prodpart prodsep prodalias aliasdel aliassplit",
        step="prod_separate prod_alias",
    ),
    # screens_prices
    *_each("view_prices", screen="prices", step="price_list"),
    *_each(
        "add_price",
        screen="pricenew pricesearch pricesup pricefix pricefixpage pricerow",
        step="price_supplier price_supplier_search price_amount price_fix_pick price_fix_amount",
    ),
    # screens_doubts, screens_categories, screens_hidden
    *_each("doubts", screen="doubts", step="doubts"),
    *_each(
        "categories",
        screen="categories category catnew catgroup catact catpick catyes cathidden catshow",
        step="cat_group cat_move cat_name cat_pick cat_rename cat_confirm",
    ),
    *_each("hide", screen="suphide cushide prodhide hidden", step="hide_confirm"),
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


def test_only_the_search_screens_ask_for_no_right() -> None:
    """R-C18: every registration has a right, except those ``api.search`` already filters."""
    registered = {(kind, name) for kind, table in _TABLES.items() for name in table}
    assert registered - set(handler.NEEDS) == {
        ("screen", ids.HOME),
        ("step", ids.HOME),
        ("screen", "similar"),
        ("screen", "exit"),
        # R-K46: "Volver" and the words typed at CA-104 check the right of the question they return to.
        ("screen", "back"),
        ("step", "search"),
    }


def test_a_registration_cannot_leave_the_right_out() -> None:
    """R-C18: forgetting the right is an error when the module is imported."""
    with pytest.raises(TypeError):
        handler.screen("x")  # type: ignore[call-arg]  # the missing argument is what is tested


async def test_ventas_cannot_add_a_contact() -> None:
    """R-C18: an area that does not hold the right is refused, not only no area at all."""
    with pytest.raises(CatalogDenied):
        await _press("screen", "newcontact", frozenset({"ventas"}))


def test_only_the_admin_edits_a_bank_account() -> None:
    """R-C18: ``compras`` edits a supplier but not its bank account."""
    assert allowed(frozenset({"compras"}), "edit_supplier")
    assert not allowed(frozenset({"compras"}), "edit_bank")
    assert allowed(frozenset({"admin"}), "edit_bank")


def test_ventas_may_add_a_product_but_not_rename_it() -> None:
    """R-C18: ``prodbuy`` asks for a right ``ventas`` holds, ``prodrename`` for one it does not."""
    assert allowed(frozenset({"ventas"}), handler.NEEDS[("screen", "prodbuy")])
    assert not allowed(frozenset({"ventas"}), handler.NEEDS[("screen", "prodrename")])


@pytest.mark.parametrize(
    ("area", "may"), [("admin", True), ("catalogo", True), ("compras", False), ("ventas", False)]
)
def test_only_the_areas_that_clean_up_may_look_back_and_restore(area: str, may: bool) -> None:
    """R-C27: Historial and Restaurar versión are for admin and catalogo."""
    assert allowed(frozenset({area}), "restore") is may
