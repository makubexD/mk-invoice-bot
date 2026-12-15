"""A card offers only the buttons its viewer may press, by the right the press itself checks (R-C18)."""

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import cast

import pytest

from invoicebot.modules.catalog import api as _api  # noqa: F401  # registers the screens
from invoicebot.modules.catalog import handler, screens_products, screens_suppliers
from invoicebot.modules.catalog.handler import CatalogContext
from invoicebot.modules.catalog.ids import button_id
from invoicebot.modules.catalog.view import card_rows, hide_row


class _Texts(dict[str, str]):
    def __missing__(self, key: str) -> str:
        return key


def _shown(*areas: str) -> CatalogContext:
    ctx = SimpleNamespace(areas=frozenset(areas), texts=_Texts())
    return cast(CatalogContext, ctx)


def _ids(*areas: str, record: int, rows: tuple[tuple[str, str], ...]) -> list[str]:
    return [r.id for r in card_rows(_shown(*areas), record, rows)]


@pytest.mark.parametrize(
    ("areas", "expected"),
    [
        (("admin",), ["prices", "prodrename", "produnits", "prodcategory", "prodmerge", "prodnames"]),
        (("ventas",), []),
        (("compras",), ["prices", "prodrename", "produnits", "prodcategory"]),
        (("embarques",), []),
    ],
)
def test_product_card_rows_follow_the_press_rights(areas: tuple[str, ...], expected: list[str]) -> None:
    ids = _ids(*areas, record=7, rows=screens_products._CARD_ROWS)
    assert ids == [button_id(name, record=7) for name in expected]


def test_every_card_row_names_a_registered_screen() -> None:
    for rows in (screens_products._CARD_ROWS, screens_suppliers._CARD_ROWS):
        for name, _title in rows:
            assert ("screen", name) in handler.NEEDS, name
    for name in ("prodhide", "suphide", "cushide", "cusedit", "cusemails", "cusreps"):
        assert ("screen", name) in handler.NEEDS, name


def test_hide_row_is_left_out_for_a_viewer_who_may_not_hide() -> None:
    assert hide_row(_shown("ventas"), "prodhide", 7, "Ocultar", None) is None
    assert hide_row(_shown("catalogo"), "prodhide", 7, "Ocultar", None) is not None
    assert hide_row(_shown("catalogo"), "prodhide", 7, "Ocultar", datetime.now(UTC)) is not None


def test_supplier_card_for_a_shipping_viewer_holds_only_what_it_may_press() -> None:
    ids = _ids("embarques", record=3, rows=screens_suppliers._CARD_ROWS)
    assert ids == [button_id("contacts", record=3), button_id("branches", record=3)]


def test_customer_card_rows_are_checked_by_the_edit_right() -> None:
    names = (("cusedit", "x"), ("cusemails", "y"), ("cusreps", "z"))
    assert _ids("embarques", record=4, rows=names) == []
    assert len(_ids("ventas", record=4, rows=names)) == 3
