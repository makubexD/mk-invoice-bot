"""The e-mail writes and the IGV flag of ``catalog.api`` (R-Q18), against real Postgres."""

# ruff: noqa: F811  # the arguments conn and category_id are the imported fixtures
from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

import pytest

from integration.test_catalog_api import (  # noqa: F401  conn and category_id are fixtures
    Conn,
    _customer,
    _product,
    _supplier,
    category_id,
    conn,
)
from invoicebot.modules.catalog import api, parties
from invoicebot.modules.catalog.rights import CatalogDenied

pytestmark = pytest.mark.asyncio(loop_scope="session")

_NOW = datetime(2026, 12, 7, 15, 0, tzinfo=UTC)
_RUC = "20000000044"
_WRITES = {
    "supplier": (api.set_quote_email, {"compras"}, {"ventas"}),
    "customer": (api.add_customer_email, {"ventas"}, {"compras"}),
}


async def _party(conn: Conn, category: int, kind: str) -> int:
    if kind == "supplier":
        return await _supplier(conn, category, _RUC, "Ejemplo")
    if kind == "customer":
        return await _customer(conn, "Cliente Ejemplo")
    added = await parties.add_vendor(conn, parties.NewVendor("Otro"), actor="p", now=_NOW)
    return added.id


async def _stored(conn: Conn, party_id: int) -> parties.Party:
    party = await parties.get_party(conn, party_id)
    assert party is not None
    return party


async def _audited(conn: Conn, action: str) -> int:
    cur = await conn.execute("SELECT count(*) FROM k_audit WHERE action = %s", (action,))
    row = await cur.fetchone()
    assert row is not None
    return int(row[0])


async def _write(conn: Conn, kind: str, areas: set[str], party_id: int, email: str) -> None:
    write: Any = _WRITES[kind][0]
    await write(conn, areas, party_id, email, actor="p", now=_NOW)


async def test_set_quote_email_sets_and_replaces(conn: Conn, category_id: int) -> None:
    """R-Q18: the supplier keeps one quote address, in lower case, and each change is audited."""
    supplier = await _party(conn, category_id, "supplier")
    before = await _audited(conn, "supplier_edited")

    for email in ("ventas@ejemplo.pe", "Cotiza@Ejemplo.pe"):
        await _write(conn, "supplier", {"compras"}, supplier, email)

    assert (await _stored(conn, supplier)).quote_email == "cotiza@ejemplo.pe"
    assert await _audited(conn, "supplier_edited") == before + 2


async def test_add_customer_email_keeps_the_others_without_duplicates(conn: Conn, category_id: int) -> None:
    """R-Q18: an address already there, in any case, is not added again nor audited."""
    customer = await _party(conn, category_id, "customer")
    before = await _audited(conn, "customer_edited")

    for email in ("a@ejemplo.pe", "b@ejemplo.pe", "A@ejemplo.pe"):
        await _write(conn, "customer", {"ventas"}, customer, email)

    assert (await _stored(conn, customer)).emails == ("a@ejemplo.pe", "b@ejemplo.pe")
    assert await _audited(conn, "customer_edited") == before + 2


async def test_correct_customer_email_replaces_only_a_sole_address_that_bounced(
    conn: Conn, category_id: int
) -> None:
    """R-Q46: the only address is replaced when it bounced; any other case adds and removes nothing."""
    customer = await _party(conn, category_id, "customer")

    async def correct(email: str, bounced: set[str]) -> tuple[str, ...]:
        await api.correct_customer_email(
            conn, {"ventas"}, customer, api.AddressFix(email, bounced), actor="p", now=_NOW
        )
        return (await _stored(conn, customer)).emails

    assert await correct("a@ejemplo.pe", set()) == ("a@ejemplo.pe",)  # no address yet
    assert await correct("B@ejemplo.pe", {"x@ejemplo.pe"}) == ("a@ejemplo.pe", "b@ejemplo.pe")  # not bounced
    assert await correct("c@ejemplo.pe", {"a@ejemplo.pe", "b@ejemplo.pe"}) == (
        "a@ejemplo.pe",
        "b@ejemplo.pe",
        "c@ejemplo.pe",
    )  # several
    assert await correct("c@ejemplo.pe", {"c@ejemplo.pe"}) == (
        "a@ejemplo.pe",
        "b@ejemplo.pe",
        "c@ejemplo.pe",
    )  # already there


async def test_correct_customer_email_replaces_the_bounced_sole_address(conn: Conn, category_id: int) -> None:
    """R-Q46: one address, and it bounced: the corrected one takes its place, in lower case."""
    customer = await _party(conn, category_id, "customer")
    await api.add_customer_email(conn, {"ventas"}, customer, "a@ejemplo.pe", actor="p", now=_NOW)

    await api.correct_customer_email(
        conn, {"ventas"}, customer, api.AddressFix("B@ejemplo.pe", {"A@ejemplo.pe"}), actor="p", now=_NOW
    )

    assert (await _stored(conn, customer)).emails == ("b@ejemplo.pe",)


async def test_correct_customer_email_refuses_what_add_customer_email_refuses(
    conn: Conn, category_id: int
) -> None:
    """R-Q46: a bad address, a party that is no customer, or Compras alone changes nothing."""
    customer = await _party(conn, category_id, "customer")
    supplier = await _party(conn, category_id, "supplier")

    for areas, party, email, error in (
        ({"ventas"}, customer, "no es correo", ValueError),
        ({"ventas"}, supplier, "a@ejemplo.pe", ValueError),
        ({"compras"}, customer, "a@ejemplo.pe", CatalogDenied),
    ):
        with pytest.raises(error):
            await api.correct_customer_email(
                conn, areas, party, api.AddressFix(email, set()), actor="p", now=_NOW
            )


@pytest.mark.parametrize("kind", _WRITES)
async def test_email_writes_refuse_a_bad_address_or_party(conn: Conn, category_id: int, kind: str) -> None:
    """R-Q18: the catalog's address rule, and only the right kind of party."""
    areas = _WRITES[kind][1]
    party = await _party(conn, category_id, kind)
    other = await _party(conn, category_id, "vendor")

    with pytest.raises(ValueError, match="not an email address"):
        await _write(conn, kind, areas, party, "a@ejemplo.pe, b@ejemplo.pe")
    with pytest.raises(ValueError, match=f"not a {kind}"):
        await _write(conn, kind, areas, other, "a@ejemplo.pe")

    stored = await _stored(conn, party)
    assert (stored.quote_email, stored.emails) == (None, ())


@pytest.mark.parametrize("kind", _WRITES)
async def test_email_writes_need_their_own_right(conn: Conn, category_id: int, kind: str) -> None:
    """R-C18: Ventas does not edit suppliers, nor Compras customers."""
    party = await _party(conn, category_id, kind)

    with pytest.raises(CatalogDenied):
        await _write(conn, kind, _WRITES[kind][2], party, "a@ejemplo.pe")


@pytest.mark.parametrize("includes_igv", [True, False])
async def test_latest_prices_returns_the_stored_igv_flag(
    conn: Conn, category_id: int, includes_igv: bool
) -> None:
    """R-Q18: the price line says whether its amount carries IGV."""
    supplier = await _party(conn, category_id, "supplier")
    product = await _product(conn, category_id, "Producto Ejemplo")
    request = api.PriceRequest(
        product, supplier, Decimal("10.00"), "PEN", date(2026, 12, 7), "typed", None, includes_igv
    )
    await api.add_price(conn, {"compras"}, request, actor="p", now=_NOW)

    [line] = await api.latest_prices(conn, {"compras"}, product)

    assert line.includes_igv is includes_igv


async def test_customers_by_email_without_case_names_the_contact(conn: Conn) -> None:
    """R-Q24: the card's address matches in any case, with the contact that has it."""
    customer = await _customer(conn, "Cliente Ejemplo")
    await parties.update_party(conn, customer, {"emails": ("Compras@Ejemplo.pe",)}, actor="p", now=_NOW)
    contact = parties.NewContact(name="Rosa", role=None, email="compras@ejemplo.pe", phone=None)
    await parties.add_contact(conn, customer, contact, actor="p", now=_NOW)

    found = await api.customers_by_email(conn, {"ventas"}, "compras@EJEMPLO.pe")

    assert [(one.customer.id, one.contact_name) for one in found] == [(customer, "Rosa")]


async def test_customers_by_email_leaves_hidden_ones_and_other_kinds(conn: Conn, category_id: int) -> None:
    """R-Q24: a hidden customer, a supplier and an unknown or empty address give nothing."""
    hidden = await _customer(conn, "Cliente Oculto")
    await _write(conn, "customer", {"ventas"}, hidden, "oculto@ejemplo.pe")
    await parties.hide_party(conn, hidden, True, actor="p", now=_NOW)
    supplier = await _party(conn, category_id, "supplier")
    await parties.add_email(conn, supplier, "prov@ejemplo.pe", actor="p", now=_NOW)

    for email in ("oculto@ejemplo.pe", "prov@ejemplo.pe", "nadie@ejemplo.pe", ""):
        assert await api.customers_by_email(conn, {"ventas"}, email) == []


async def test_customers_by_email_gives_every_customer_with_the_address(conn: Conn) -> None:
    """R-Q24: two cards with one address are both returned, so the caller takes none."""
    both = [await _customer(conn, name) for name in ("Cliente Uno", "Cliente Dos")]
    for customer in both:
        await _write(conn, "customer", {"ventas"}, customer, "compras@ejemplo.pe")

    found = await api.customers_by_email(conn, {"ventas"}, "compras@ejemplo.pe")

    assert [one.customer.id for one in found] == both


async def test_customers_by_email_refuses_who_may_not_view_customers(conn: Conn) -> None:
    """R-Q18: the lookup asks for ``view_customers``."""
    with pytest.raises(CatalogDenied):
        await api.customers_by_email(conn, set(), "compras@ejemplo.pe")
