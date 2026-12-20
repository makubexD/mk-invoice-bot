"""The list under /embarques and an operation's card (R-E7, R-E8), against real Postgres."""

from __future__ import annotations

from pathlib import Path

import pytest

from integration.catalog_chat import (
    DB_CHATTER,
    OWNER,
    CatalogChat,
    Channel,
    Replies,
    Sent,
    clean_catalog_chat,  # noqa: F401  autouse once imported
)
from integration.exports_chat import (
    accepted_quote,
    clean_exports,  # noqa: F401  autouse once imported
    exports_chat,
)
from integration.purchases_chat import clean_purchases  # noqa: F401  autouse once imported
from invoicebot.kernel import store
from invoicebot.modules import AVAILABLE
from invoicebot.modules.exports import records
from invoicebot.modules.exports.audit import By
from invoicebot.modules.sales import api as sales_api
from invoicebot.store.db import Pool

pytestmark = pytest.mark.asyncio(loop_scope="session")


def _one(replies: Replies, text_id: str) -> Sent:
    [message] = [reply for reply in replies if reply.rule_id == text_id]
    return message


def _titles(message: Sent) -> list[str]:
    return [b.title for b in message.buttons]


async def _operation(pool: Pool, chat: CatalogChat, number: str = "COT-2027-001") -> tuple[int, int]:
    """A confirmed container: the operation's id and the quotation's."""
    quote_id = await accepted_quote(pool, number)
    await chat.press(f"emb_ok_{quote_id}")
    async with pool.connection() as conn:
        operation = await records.live_operation(conn, quote_id)
    assert operation is not None
    return operation.id, quote_id


async def _newer_version(pool: Pool, quote_id: int) -> None:
    """A version 2 with its PDF, made while the operation holds version 1."""
    async with pool.connection() as conn:
        await conn.execute(
            "INSERT INTO sales_versions (quote_id, version, language, terms, validity_days, total, "
            "pdf_file_id) "
            "SELECT quote_id, 2, language, terms, validity_days, total, 'pdf-2' "
            "FROM sales_versions WHERE quote_id = %s",
            (quote_id,),
        )
        await conn.execute("UPDATE sales_quotes SET current_version = 2 WHERE id = %s", (quote_id,))


async def _worker(pool: Pool, tmp_path: Path) -> CatalogChat:
    """A chat of someone whose one area is ``embarques``."""
    chat = exports_chat(pool, tmp_path, "telegram", sender=DB_CHATTER)
    profile_id = await chat.ready()
    async with pool.connection() as conn:
        await conn.execute("DELETE FROM k_grants WHERE profile_id = %s", (profile_id,))
        await store.grant(conn, profile_id, "embarques", OWNER, await store.db_now(conn))
    return chat


@pytest.mark.parametrize("channel", ["telegram", "whatsapp"])
async def test_the_list_says_what_each_one_waits_for(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-E7: open operations, then accepted quotations with none, each with its next step."""
    chat = exports_chat(db_pool, tmp_path, channel)
    operation_id, _ = await _operation(db_pool, chat)
    waiting = await accepted_quote(db_pool, "COT-2027-002")

    home = _one(await chat.send("/embarques"), "EM-001")

    assert [(b.id, b.title, b.description) for b in home.buttons] == [
        (f"emb_open_{operation_id}", "COT-2027-001 · Clie…", "faltan datos de carga"),
        (f"emb_sale_{waiting}", "COT-2027-002 · Clie…", "contenedor sin confirmar"),
    ]
    asked = _one(await chat.press(f"emb_sale_{waiting}"), "EM-002")
    assert _titles(asked)[:2] == ["Confirmar", "Aún no"]


async def test_twenty_operations_page_with_ver_mas(db_pool: Pool, tmp_path: Path) -> None:
    """R-K45, R-E7, P1: 8 records and "Ver más"; the last page holds the other 4 and "Volver"."""
    for n in range(20):
        await accepted_quote(db_pool, f"COT-2027-{n:03}")
    chat = exports_chat(db_pool, tmp_path, "whatsapp")

    first = _one(await chat.send("/embarques"), "EM-001")

    assert len(first.buttons) == 9
    assert first.buttons[-1].title == "Ver más"
    second = _one(await chat.press(first.buttons[-1].id), "EM-001")
    assert len(second.buttons) <= 10
    assert _titles(second)[-2:] == ["Ver más", "Volver"]
    last = _one(await chat.press(second.buttons[-2].id), "EM-001")
    assert len(last.buttons) == 5
    assert "Ver más" not in _titles(last)
    back = _one(await chat.press(last.buttons[-1].id), "EM-001")
    assert _titles(back) == _titles(first)


async def test_closed_operations_are_listed_apart(db_pool: Pool, tmp_path: Path) -> None:
    """R-E7: "Cerradas" holds what is closed, and its card offers only the files."""
    chat = exports_chat(db_pool, tmp_path, "telegram")
    operation_id, _ = await _operation(db_pool, chat)
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE exports_operations SET state = 'closed'")

    home = _one(await chat.send("/embarques"), "EM-001")

    assert _titles(home) == ["Cerradas"]
    closed = _one(await chat.press(home.buttons[0].id), "EM-107")
    assert [b.description for b in closed.buttons] == ["cerrada"]
    card = _one(await chat.press(f"emb_open_{operation_id}"), "EM-011")
    assert _titles(card) == ["Archivos"]


async def test_the_card_lists_the_steps_and_the_money_for_the_admin(db_pool: Pool, tmp_path: Path) -> None:
    """R-E7, E-D419: the marks, the next step's button; by default collected only for the admin."""
    chat = exports_chat(db_pool, tmp_path, "telegram")
    operation_id, _ = await _operation(db_pool, chat)
    worker = await _worker(db_pool, tmp_path)

    admins = _one(await chat.press(f"emb_open_{operation_id}"), "EM-011")
    workers = _one(await worker.press(f"emb_open_{operation_id}"), "EM-011")

    assert "✓ Proforma v1\n→ Carga\n· Unidad" in admins.text
    assert "Cobrado: USD 0.00 de USD 1,000.00" in admins.text
    assert "Cobrado" not in workers.text
    assert _titles(admins) == _titles(workers) == ["Datos de carga", "Archivos", "Más"]


async def test_ajustes_may_show_the_money_to_everyone_in_embarques(db_pool: Pool, tmp_path: Path) -> None:
    """E-D419: the choice made in Ajustes applies to the next card, without a restart."""
    chat = exports_chat(db_pool, tmp_path, "telegram")
    operation_id, _ = await _operation(db_pool, chat)
    worker = await _worker(db_pool, tmp_path)
    before = _one(await worker.press(f"emb_open_{operation_id}"), "EM-011")

    chat._intake = worker._intake  # one bot, as in production, so the save reaches both
    replies = await chat.press("ad_s_card_exports.collected_visible_to")
    for title in ("Cambiar", "Todo Embarques", "Guardar"):
        replies = await chat.press(next(b.id for r in replies for b in r.buttons if b.title == title))
    after = _one(await worker.press(f"emb_open_{operation_id}"), "EM-011")
    admins = _one(await chat.press(f"emb_open_{operation_id}"), "EM-011")

    assert "Cobrado" not in before.text
    assert "Cobrado: USD 0.00 de USD 1,000.00" in after.text
    assert "Cobrado" in admins.text


async def test_only_who_may_change_the_quotation_is_offered_the_new_version(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-E2, R-E20: "Usar v2" and "Cambiar proforma" are for who may change it in Ventas."""
    chat = exports_chat(db_pool, tmp_path, "telegram")
    operation_id, quote_id = await _operation(db_pool, chat)
    await _newer_version(db_pool, quote_id)
    worker = await _worker(db_pool, tmp_path)

    admins = _one(await chat.press(f"emb_open_{operation_id}"), "EM-011")
    workers = _one(await worker.press(f"emb_open_{operation_id}"), "EM-011")

    assert _titles(admins) == ["Usar v2", "Archivos", "Más"]
    assert _titles(workers) == ["Datos de carga", "Archivos", "Más"]
    more = _one(await chat.press(f"emb_more_{operation_id}"), "EM-109")
    assert _titles(more) == [
        "Cambiar proforma",
        "Descartar versión",
        "Cambiar carga",
        "Encargado de carga",
        "Anular embarque",
        "Volver",
    ]
    less = _one(await worker.press(f"emb_more_{operation_id}"), "EM-109")
    assert _titles(less) == ["Cambiar carga", "Encargado de carga", "Volver"]


async def test_a_cancelled_sale_offers_only_to_cancel(db_pool: Pool, tmp_path: Path) -> None:
    """R-E8: EM-033 and "Anular embarque", nothing else; the list says so."""
    chat = exports_chat(db_pool, tmp_path, "telegram")
    operation_id, quote_id = await _operation(db_pool, chat)
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE sales_quotes SET state = 'cancelled' WHERE id = %s", (quote_id,))

    card = _one(await chat.press(f"emb_open_{operation_id}"), "EM-033")

    assert _titles(card) == ["Anular embarque"]
    [row] = _one(await chat.send("/embarques"), "EM-001").buttons
    assert row.description == "venta anulada"


async def test_cancelling_asks_once_and_releases_the_quotation(db_pool: Pool, tmp_path: Path) -> None:
    """R-E8: EM-012, then the quotation is free to be confirmed again."""
    chat = exports_chat(db_pool, tmp_path, "telegram")
    operation_id, quote_id = await _operation(db_pool, chat)
    worker = await _worker(db_pool, tmp_path)
    await worker.press(f"emb_drop_{operation_id}")

    asked = _one(await chat.press(f"emb_cancel_{operation_id}"), "EM-012")
    home = _one(await chat.press(asked.buttons[0].id), "EM-001")

    assert [b.description for b in home.buttons] == ["contenedor sin confirmar"]
    async with db_pool.connection() as conn:
        operation = await records.get_operation(conn, operation_id)
        sale = await sales_api.sale(conn, quote_id)
    assert operation is not None
    assert sale is not None
    assert (operation.state, sale.agreed_version) == ("cancelled", None)


def _with_results(pool: Pool, tmp_path: Path, channel: Channel, sender: str = OWNER) -> CatalogChat:
    chat = exports_chat(pool, tmp_path, channel, sender=sender)
    chat.add_module("results", AVAILABLE["results"])
    return chat


async def _sail(pool: Pool, operation_id: int, state: str = "open") -> None:
    async with pool.connection() as conn:
        await conn.execute(
            "INSERT INTO exports_documents (operation_id, sailed_on) VALUES (%s, current_date) "
            "ON CONFLICT (operation_id) DO UPDATE SET sailed_on = current_date",
            (operation_id,),
        )
        await conn.execute("UPDATE exports_operations SET state = %s WHERE id = %s", (state, operation_id))


async def test_resultado_shows_in_mas_only_once_sailed_and_opens_the_result(
    db_pool: Pool, tmp_path: Path
) -> None:
    """E-D464: "Más" gains "Resultado" above "Volver" after sailing; it opens that container's result."""
    chat = _with_results(db_pool, tmp_path, "telegram")
    operation_id, quote_id = await _operation(db_pool, chat)

    before = _one(await chat.press(f"emb_more_{operation_id}"), "EM-109")
    await _sail(db_pool, operation_id)
    await accepted_quote(db_pool, "COT-2027-002")  # newer: what the results home would show
    after = _one(await chat.press(f"emb_more_{operation_id}"), "EM-109")

    assert "Resultado" not in _titles(before)
    assert _titles(after)[-2:] == ["Resultado", "Volver"]
    assert after.buttons[-2].id == f"res_card_{quote_id}"
    [opened] = await chat.press(after.buttons[-2].id)
    assert opened.rule_id in {"RS-001", "RS-003", "RS-008"}
    assert "COT-2027-001" in opened.text
    assert "COT-2027-002" not in opened.text


async def test_the_closed_card_has_archivos_and_resultado(db_pool: Pool, tmp_path: Path) -> None:
    """E-D464: a closed card carries both buttons."""
    chat = _with_results(db_pool, tmp_path, "whatsapp")
    operation_id, _ = await _operation(db_pool, chat)
    await _sail(db_pool, operation_id, "closed")

    card = _one(await chat.press(f"emb_open_{operation_id}"), "EM-011")

    assert _titles(card) == ["Archivos", "Resultado"]


async def test_resultado_is_absent_with_results_off(db_pool: Pool, tmp_path: Path) -> None:
    """R-W1: with the module off neither "Más" nor the closed card has the button."""
    chat = exports_chat(db_pool, tmp_path, "telegram")
    operation_id, _ = await _operation(db_pool, chat)
    await _sail(db_pool, operation_id)
    more = _one(await chat.press(f"emb_more_{operation_id}"), "EM-109")
    await _sail(db_pool, operation_id, "closed")
    card = _one(await chat.press(f"emb_open_{operation_id}"), "EM-011")

    assert "Resultado" not in _titles(more)
    assert _titles(card) == ["Archivos"]


@pytest.mark.parametrize("areas", [("embarques",), ("embarques", "admin")])
async def test_only_the_owner_gets_resultado(db_pool: Pool, tmp_path: Path, areas: tuple[str, ...]) -> None:
    """R-W2: neither a worker nor another admin sees the button, and a forged press shows nothing."""
    owner = _with_results(db_pool, tmp_path, "telegram")
    operation_id, quote_id = await _operation(db_pool, owner)
    other = _with_results(db_pool, tmp_path, "telegram", sender=DB_CHATTER)
    profile_id = await other.ready()
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM k_grants WHERE profile_id = %s", (profile_id,))
        for area in areas:
            await store.grant(conn, profile_id, area, OWNER, await store.db_now(conn))
    await _sail(db_pool, operation_id)

    more = _one(await other.press(f"emb_more_{operation_id}"), "EM-109")
    await _sail(db_pool, operation_id, "closed")
    card = _one(await other.press(f"emb_open_{operation_id}"), "EM-011")

    assert "Resultado" not in _titles(more)
    assert _titles(card) == ["Archivos"]
    forged = {reply.rule_id for reply in await other.press(f"res_card_{quote_id}")}
    assert not forged & {"RS-001", "RS-003", "RS-008"}
    assert ("RS-009" in forged) == ("admin" in areas)


async def test_the_longest_mas_after_sailing_fits_a_whatsapp_list(db_pool: Pool, tmp_path: Path) -> None:
    """E-D464: with a newer version, an invoice and a booking thread there are at most 10 rows."""
    chat = _with_results(db_pool, tmp_path, "whatsapp")
    operation_id, quote_id = await _operation(db_pool, chat)
    await _newer_version(db_pool, quote_id)
    async with db_pool.connection() as conn:
        operation = await records.get_operation(conn, operation_id)
        assert operation is not None
        by = By(OWNER, await store.db_now(conn))
        await records.add_file(conn, by, operation, records.NewFile("invoice", "f-1", "E001-1.pdf"))
        await conn.execute(
            "INSERT INTO exports_mail (message_id, thread_id, kind, operation_id) "
            "VALUES ('m1', 't1', 'booking', %s)",
            (operation_id,),
        )
    await _sail(db_pool, operation_id)

    more = _one(await chat.press(f"emb_more_{operation_id}"), "EM-109")

    assert _titles(more) == [
        "Cambiar proforma",
        "Descartar versión",
        "Cambiar carga",
        "Encargado de carga",
        "Corregir factura",
        "Correos",
        "Anular embarque",
        "Resultado",
        "Volver",
    ]
