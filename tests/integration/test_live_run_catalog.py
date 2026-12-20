"""docs/manual/live-run.md, "Catálogo": the script played end to end on both channels (E9).

Step 19 (``catalog-load --drive``) is [manual]: it reads a real Drive folder.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    CHANNELS,
    DB_CHATTER,
    OWNER,
    SENDER,
    CatalogChat,
    Channel,
    Replies,
    clean_catalog_chat,
)
from integration.catalog_db import COMPANY_RUC, SEEDED_GROUPS, catalog_fake_sunat
from invoicebot.kernel.store import db_now, grant
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules import AVAILABLE
from invoicebot.modules.catalog import api, parties

pytestmark = pytest.mark.asyncio(loop_scope="session")

type Pool = AsyncConnectionPool[AsyncConnection[Any]]

FACTORIES = {**AVAILABLE, "catalog": api.build}
RUC = "20000000001"
BAD_RUC = "20000000044"  # NO HABIDO in the fake SUNAT
SUNAT_DOWN_RUC = "20000000028"  # the fake SUNAT fails for it
GROUP = SEEDED_GROUPS[1]


def _chat(pool: Pool, tmp_path: Path, channel: Channel, sender: str, *, catalog: bool = True) -> CatalogChat:
    deps = ModuleDeps(sunat=catalog_fake_sunat(), company_ruc=COMPANY_RUC)
    factories = FACTORIES if catalog else {k: v for k, v in FACTORIES.items() if k != "catalog"}
    return CatalogChat(pool, tmp_path, channel, factories=factories, deps=deps, sender=sender)


async def _catalog_user(pool: Pool, tmp_path: Path, channel: Channel) -> CatalogChat:
    """A person given "Catálogo" (Permisos), and not ``admin``."""
    chat = _chat(pool, tmp_path, channel, SENDER)
    await chat.ready()
    async with pool.connection() as conn:
        await grant(conn, SENDER, "catalogo", OWNER, await db_now(conn))
    return chat


def _rules(replies: Replies) -> list[str | None]:
    return [sent.rule_id for sent in replies]


def _titles(replies: Replies) -> list[str]:
    return [b.title for sent in replies for b in sent.buttons]


def _id(replies: Replies, title: str) -> str:
    found = [b.id for sent in replies for b in sent.buttons if b.title == title]
    assert found, f"no button {title!r} in {_titles(replies)}"
    return found[0]


async def _tap(chat: CatalogChat, replies: Replies, title: str) -> Replies:
    return await chat.press(_id(replies, title))


async def _count(pool: Pool, sql: str) -> int:
    async with pool.connection() as conn:
        cur = await conn.execute(sql)
        row = await cur.fetchone()
        assert row is not None
        return int(row[0])


async def _new_category(chat: CatalogChat, menu: Replies, name: str) -> Replies:
    categories = await _tap(chat, menu, "Categorías")
    group = await _tap(chat, categories, "Nueva categoría")
    assert _rules(group) == ["CA-191"]
    await _tap(chat, group, GROUP)
    return await chat.send(name)


async def _new_supplier(chat: CatalogChat, ruc: str) -> Replies:
    asked = await chat.press("cat_newsupplier")
    assert _rules(asked) == ["CA-002"]
    return await chat.send(ruc)


async def _new_product(chat: CatalogChat, name: str) -> Replies:
    """From "Nuevo producto" to CA-014 (or the reply that stops on the way)."""
    await chat.press("cat_newproduct")
    step = await chat.send(name)
    assert _rules(step) == ["CA-163"], _rules(step)
    step = await _tap(chat, step, "Embalaje demo")
    assert _rules(step) == ["CA-164"]
    step = await _tap(chat, step, "Unidad")
    assert _rules(step) == ["CA-165"]
    return await _tap(chat, step, "Igual")


@pytest.mark.parametrize("channel", CHANNELS)
async def test_the_catalog_script(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """live-run #1-#14, #17, #18 (R-C1 to R-C27): the whole script as one catalog user."""
    chat = await _catalog_user(db_pool, tmp_path, channel)

    await _suppliers_steps(chat, db_pool)
    await _contacts_and_products_steps(chat, db_pool)
    await _price_steps(chat, db_pool)
    await _cleanup_steps(chat)


async def _suppliers_steps(chat: CatalogChat, db_pool: Pool) -> None:
    """live-run #1-#9."""
    # 1
    menu = await chat.send("/catalogo")
    assert _rules(menu) == ["CA-001"]
    assert menu[0].text.endswith("Proveedores: 0 · Clientes: 0 · Productos: 0 · Dudas por revisar: 0")
    assert _titles(menu) == [
        "Proveedores",
        "Clientes",
        "Productos",
        "Categorías",
        "Revisar dudas (0)",
        "Historial",
        "Salir",
    ]

    # 2: with no category the supplier stops at the category step
    named = await _new_supplier(chat, RUC)
    assert _rules(named) == ["CA-010"]
    stopped = await chat.choose("cat_supname")
    assert "CA-115" in _rules(stopped)
    assert await _count(db_pool, "SELECT count(*) FROM catalog_parties") == 0

    # 3
    created = await _new_category(chat, await chat.send("/catalogo"), "Embalaje demo")
    assert "CA-192" in _rules(created)
    assert f"Embalaje demo creada en {GROUP}." in created[0].text

    # 4, 5
    wrong = await _new_supplier(chat, "123")
    assert _rules(wrong) == ["CA-003"]

    # 6
    facts = await chat.send(RUC)
    assert _rules(facts) == ["CA-010"]
    assert "CAJAS EJEMPLO S.A.C." in facts[0].text

    # 7
    categories = await chat.send("Cajas demo")
    assert _rules(categories) == ["CA-113"]
    marked = await _tap(chat, categories, "Embalaje demo")
    saved = await _tap(chat, marked, "Listo")
    assert _rules(saved) == ["CA-011"]
    assert "Guardado en Embalaje demo." in saved[0].text
    assert await chat.redeliver() == []

    # 8
    flagged = await _new_supplier(chat, BAD_RUC)
    assert _rules(flagged) == ["CA-008"]
    assert _titles(flagged) == ["Guardar igual", "No guardar", "Volver"]
    kept = await _tap(chat, flagged, "Guardar igual")
    named = await chat.send("Este demo")
    marked = await _tap(chat, named, "Embalaje demo")
    flagged_saved = await _tap(chat, marked, "Listo")
    assert "CA-116" in _rules(flagged_saved), (_rules(kept), _rules(flagged_saved))

    # 9
    again = await _new_supplier(chat, RUC)
    assert _rules(again)[0] == "CA-006"
    assert "Cajas demo" in again[0].text
    assert "(desde " in again[0].text


async def _contacts_and_products_steps(chat: CatalogChat, db_pool: Pool) -> None:
    """live-run #10 and #11."""
    again = await _new_supplier(chat, RUC)
    # 10
    contacts = await _tap(chat, again, "Contactos")
    step = await _tap(chat, contacts, "Agregar contacto")
    assert _rules(step) == ["CA-131"]
    step = await chat.send("Ana Ejemplo")
    assert _rules(step) == ["CA-132"]
    step = await _tap(chat, step, _titles(step)[0])
    assert _rules(step) == ["CA-134"]
    step = await chat.send("ana@example.com")
    assert "CA-136" in _rules(step)
    card = await _tap(chat, await chat.press("cat_suppliers"), "Cajas demo")
    step = await _tap(chat, card, "Correo cotizaciones")
    assert _rules(step) == ["CA-122"]
    bad = await chat.send("no-es-correo")
    assert _rules(bad) == ["CA-123"]
    await chat.send("ventas@example.com")
    async with db_pool.connection() as conn:
        party = await parties.party_by_ruc(conn, RUC)
    assert party is not None
    assert party.quote_email == "ventas@example.com"

    # 11
    created = await _new_product(chat, "Caja demo 450")
    assert "CA-014" in _rules(created)
    assert "Creado en Embalaje demo. Compra: unidad · Exporta: " in created[0].text
    listed = await chat.press("cat_products")
    missing = await chat.send("Caja demo 540")
    assert _rules(missing) == ["CA-013"], (_rules(listed), _rules(missing))
    assert _titles(missing)[:2] == ["Crear producto", "Buscar parecido"]
    close = await _tap(chat, missing, "Buscar parecido")
    assert _rules(close) == ["CA-102"]
    assert "Caja demo 450" in _titles(close)


async def _price_steps(chat: CatalogChat, db_pool: Pool) -> None:
    """live-run #12."""
    product_id = await _count(db_pool, "SELECT min(id) FROM catalog_products")
    card = await chat.press(f"cat_product_{product_id}")
    step = await _tap(chat, await _tap(chat, card, "Precios"), "Agregar precio")
    assert _rules(step) == ["CA-182"]
    assert _titles(step) == ["Otro proveedor", "Volver"]
    step = await _tap(chat, step, "Otro proveedor")
    assert _rules(step) == ["CA-183"]
    step = await chat.send("Cajas")
    step = await _tap(chat, step, "Cajas demo")
    assert _rules(step) == ["CA-184"]
    bad = await chat.send("caro")
    assert _rules(bad) == ["CA-185"]
    priced = await chat.send("119.90")
    assert "CA-016" in _rules(priced)
    card = await chat.press(f"cat_product_{product_id}")
    step = await _tap(chat, await _tap(chat, card, "Precios"), "Corregir")
    assert _rules(step) == ["CA-186"]
    step = await _tap(chat, step, _titles(step)[0])
    assert _rules(step) == ["CA-187"]
    fixed = await chat.send("120.00")
    assert "CA-188" in _rules(fixed)


async def _cleanup_steps(chat: CatalogChat) -> None:
    """live-run #13, #14, #17 and #18."""
    # 13
    second = await _new_product(chat, "Caja demo 45")
    assert _rules(second) == ["CA-014", "CA-169"]
    doubts = await chat.press("cat_doubts")
    assert _rules(doubts) == ["CA-020"]
    assert _titles(doubts) == ["Sí, unir", "Son distintos", "Saltar", "Más tarde"]
    merged = await _tap(chat, doubts, "Sí, unir")
    assert "CA-021" in _rules(merged)
    assert _rules(await chat.press("cat_doubts"))[0] == "CA-197"

    # 14
    card = await _tap(chat, await chat.press("cat_suppliers"), "Cajas demo")
    asked = await _tap(chat, card, "Ocultar proveedor")
    assert _rules(asked) == ["CA-012"]
    hidden = await _tap(chat, asked, "Ocultar")
    assert "CA-195" in _rules(hidden)
    listed = await chat.press("cat_suppliers")
    assert "Cajas demo" not in _titles(listed)
    assert "⚠ Este demo" in _titles(listed)
    hidden_list = await _tap(chat, listed, "Ocultos")
    assert _rules(hidden_list) == ["CA-198"]
    card = await _tap(chat, hidden_list, "Cajas demo")
    assert _rules(card) == ["CA-120"]
    show_it = next(t for t in _titles(card) if t.startswith("Mostrar"))
    shown = await _tap(chat, card, show_it)
    assert _rules(shown)[0] == "CA-196"

    # 17
    card = await _tap(chat, await chat.press("cat_suppliers"), "Cajas demo")
    history = await _tap(chat, card, "Historial")
    assert _rules(history) == ["CA-556"]
    version = history[0].buttons[1]  # under the latest (the show)
    assert version.title.endswith("oculto")
    opened = await chat.press(version.id)
    asked = await _tap(chat, opened, "Restaurar versión")
    restored = await _tap(chat, asked, "Sí, restaurar")
    assert _rules(restored)[0] == "CA-559"

    # Restoring the "oculto" version hides it again.
    assert "Cajas demo" not in _titles(await chat.press("cat_suppliers"))
    history = await _tap(chat, restored, "Historial")
    assert "restaur" in history[0].buttons[0].title  # the button cuts it

    # 18
    menu = await chat.send("/catalogo")
    # The restored "oculto" version leaves only the flagged supplier listed.
    assert menu[0].text == "Catálogo\nProveedores: 1 · Clientes: 0 · Productos: 1 · Dudas por revisar: 0"


@pytest.mark.parametrize("channel", CHANNELS)
@pytest.mark.parametrize("sender", [SENDER, DB_CHATTER])
async def test_no_area_is_refused(db_pool: Pool, tmp_path: Path, channel: Channel, sender: str) -> None:
    """live-run #15, #16 (R-C2): Compras only, or no "Catálogo", gets K-002 and writes nothing."""
    chat = _chat(db_pool, tmp_path, channel, sender)
    refused = await chat.send("/catalogo")
    pressed = await chat.press("cat_newsupplier")
    assert _rules(refused) == ["K-002"]
    assert refused[0].text == "Catálogo\nNo tienes acceso a Catálogo."
    assert _rules(pressed) == ["K-002"]
    assert await _count(db_pool, "SELECT count(*) FROM catalog_parties") == 0


@pytest.mark.parametrize("channel", CHANNELS)
async def test_only_an_admin_sees_the_bank_account(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """live-run #1, #15 (R-C18): the owner gets "Volver" and "Cuenta bancaria", a catalog user neither."""
    owner = _chat(db_pool, tmp_path, channel, OWNER)
    menu = await owner.send("/catalogo")
    assert _titles(menu)[-1] == "Volver"
    await _new_category(owner, menu, "Embalaje demo")
    facts = await _new_supplier(owner, RUC)
    categories = await owner.choose("cat_supname")
    assert _rules(facts) == ["CA-010"]
    saved = await _tap(owner, await _tap(owner, categories, "Embalaje demo"), "Listo")
    card = await _tap(owner, saved, "Ver ficha")
    assert "Cuenta bancaria" in _titles(card)

    other = await _catalog_user(db_pool, tmp_path, channel)
    listed = await other.press("cat_suppliers")
    card = await other.press(_id(listed, "Cajas Ejemplo"))
    assert "Cuenta bancaria" not in _titles(card)


@pytest.mark.parametrize("channel", CHANNELS)
async def test_module_off(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """live-run precondition (R-C1): with ``catalog`` off, /catalogo opens no catalog."""
    chat = _chat(db_pool, tmp_path, channel, OWNER, catalog=False)
    replies = await chat.send("/catalogo")
    # Capture's help answers, as for any unknown command.
    assert _rules(replies) == [None]
    assert "/ayuda: esta lista" in replies[0].text


@pytest.mark.parametrize("channel", CHANNELS)
async def test_cancelling_a_hide_and_a_flagged_supplier_changes_nothing(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """live-run #8, #14 edges (R-C6, R-C19): "No guardar" and a way back keep the list as it was."""
    chat = await _catalog_user(db_pool, tmp_path, channel)
    await _new_category(chat, await chat.send("/catalogo"), "Embalaje demo")

    flagged = await _new_supplier(chat, BAD_RUC)
    await _tap(chat, flagged, "No guardar")
    async with db_pool.connection() as conn:
        assert await parties.party_by_ruc(conn, BAD_RUC) is None

    await _new_supplier(chat, RUC)
    saved = await _tap(chat, await _tap(chat, await chat.choose("cat_supname"), "Embalaje demo"), "Listo")
    card = await _tap(chat, saved, "Ver ficha")
    asked = await _tap(chat, card, "Ocultar proveedor")
    await _tap(chat, asked, "Cancelar")
    async with db_pool.connection() as conn:
        party = await parties.party_by_ruc(conn, RUC)
    assert party is not None
    assert party.hidden_at is None


@pytest.mark.parametrize("channel", CHANNELS)
async def test_sunat_down_saves_the_supplier_unverified(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """live-run #6 (R-C8): SUNAT not answering asks for the name (CA-007) and saves "sin verificar"."""
    chat = await _catalog_user(db_pool, tmp_path, channel)
    await _new_category(chat, await chat.send("/catalogo"), "Embalaje demo")

    asked = await _new_supplier(chat, SUNAT_DOWN_RUC)
    categories = await chat.send("Pallets demo")
    assert _rules(await _tap(chat, categories, "Listo")) == ["CA-114"]
    await _tap(chat, await _tap(chat, categories, "Embalaje demo"), "Listo")

    assert _rules(asked) == ["CA-007"]
    async with db_pool.connection() as conn:
        party = await parties.party_by_ruc(conn, SUNAT_DOWN_RUC)
    assert party is not None
    assert party.verification == "unverified"


@pytest.mark.parametrize("channel", CHANNELS)
async def test_the_admin_screens_of_the_last_check(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """live-run #18 (R-A32): /admin lists the catalog's settings and its texts."""
    chat = _chat(db_pool, tmp_path, channel, OWNER)
    settings = await _tap(chat, await chat.send("/admin"), "Ajustes")
    hours = await _tap(chat, settings, "Horarios")
    company = await _tap(chat, await _tap(chat, await chat.send("/admin"), "Ajustes"), "Empresa")
    areas = await _tap(chat, await _tap(chat, await chat.send("/admin"), "Mensajes"), "Por área")
    texts = await _tap(chat, areas, "Catálogo")

    assert "Hora revisión SUNAT" in _titles(hours)
    assert "Anexos" in _titles(company)
    assert _titles(texts)[0].startswith("CA-001")
