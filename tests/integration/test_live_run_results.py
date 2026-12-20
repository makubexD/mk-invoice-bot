"""The "Resultados" script of ``docs/manual/live-run.md``, played from its first step to its last.

E9 step 10. The front door is the real one over the fake channel. Results only reads what the other modules
recorded, so their rows are seeded (``results_db``) and ``sales`` is a stub. Every step runs on the fakes.
"""

from datetime import date
from pathlib import Path

import pytest

from integration import results_db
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
from integration.results_chat import Pool, _no_results, chat_for, rs001  # noqa: F401  autouse
from integration.test_expenses_container_question import _chat as gastos_chat
from integration.test_expenses_container_question import _register
from invoicebot.kernel import store

pytestmark = pytest.mark.asyncio(loop_scope="session")

#: The gasto of step 7 and Compras' own payment to the supplier, which is never offered (R-W8).
LOOSE, GOODS = "G-2026-12-10", "G-2026-12-13"


def _button(replies: Replies, title: str) -> str:
    return next(b.id for reply in replies for b in reply.buttons if b.title == title)


def _text(replies: Replies, rule_id: str) -> str:
    [text] = replies.texts_with(rule_id)
    return text


async def _links(pool: Pool) -> list[tuple[int, str]]:
    async with pool.connection() as conn:
        cur = await conn.execute(
            "SELECT expense_id, container_number FROM expenses_containers ORDER BY expense_id"
        )
        return [(row[0], row[1]) for row in await cur.fetchall()]


async def _payments(pool: Pool) -> list[tuple[object, ...]]:
    async with pool.connection() as conn:
        cur = await conn.execute(
            "SELECT expense_id, amount, currency, paid_on FROM expenses_payments ORDER BY expense_id"
        )
        return await cur.fetchall()


async def _first_cards(pool: Pool, chat: CatalogChat) -> None:
    """Steps 2 to 5: nothing yet, then a final, a provisional and a container without a rate."""
    # live-run #2: RS-011
    assert "Todavía no hay" in _text(await chat.send("/resultados"), "RS-011")

    # live-run #3: RS-001 with its three buttons
    await rs001(pool)
    card = await chat.send("/resultados")
    text = _text(card, "RS-001")
    assert "Resultados · RK-2026-013 · Hostelería Ejemplo" in text
    assert "= Resultado: S/ 5,400.00 · 10.3 %" in text
    assert [b.title for b in card[-1].buttons] == ["Ver costos", "Otros embarques", "Mes"]

    # live-run #4: RS-502, RS-503, RS-514 and RS-509
    async with pool.connection() as conn:
        await results_db.sale(conn, "RK-2026-014", "12000")
    bare = _text(await chat.send("/resultados"), "RS-001")
    assert "· provisional" in bare
    assert "Venta (proforma) USD 12,000.00" in bare
    assert "Falta: factura de exportación, compra, gastos." in bare
    async with pool.connection() as conn:
        await results_db.purchase(conn, "RK-2026-014", "1000", "1180")
    ordered = _text(await chat.send("/resultados"), "RS-001")
    assert "(pedido)" in ordered
    assert "Falta: factura de exportación, factura del proveedor, gastos." in ordered

    # live-run #5: RS-003, RS-012, then RS-001 with RS-504; the rate is kept
    async with pool.connection() as conn:
        await results_db.sale(conn, "RK-2026-015", "100", results_db.Terms(rate=None))
    assert "soles por 1 USD" in _text(await chat.send("/resultados"), "RS-003")
    for bad in ("abc", "0"):
        assert (await chat.send(bad)).texts_with("RS-012"), bad
    assert "(T.C. 3.50)" in _text(await chat.send("3.50"), "RS-001")
    assert "(T.C. 3.50)" in _text(await chat.send("/resultados"), "RS-001")


async def _costs_and_gastos(pool: Pool, chat: CatalogChat) -> Replies:
    """Steps 6 to 8 on RK-2026-013, reached from the newest card through the list."""
    listed = await chat.press(_button(await chat.send("/resultados"), "Otros embarques"))
    card = await chat.press(_button(listed, "013"))

    # live-run #6: RS-004 with RS-515 and RS-518
    costs = await chat.press(_button(card, "Ver costos"))
    text = _text(costs, "RS-004")
    assert "Bebidas Ejemplo · factura F001-120 · S/ 44,000.00 + IGV S/ 7,920.00" in text
    assert "sin factura" in text
    assert [b.title for b in costs[-1].buttons] == ["Añadir gasto", "Quitar gasto", "Volver"]

    # live-run #7: RS-005; only the link changes, and Compras' payment is not offered
    async with pool.connection() as conn:
        paid = results_db.Paid(category="Fumigación")
        loose = await results_db.gasto(conn, 10, "236", paid=paid)
        goods = await results_db.gasto(conn, 13, "100", paid=results_db.Paid(invoice_state="missing"))
        await conn.execute(
            "UPDATE purchases_requests SET expense_id = %s WHERE number = 'RK-2026-013'", (goods,)
        )
    before = await _payments(pool)
    offered = await chat.press(_button(costs, "Añadir gasto"))
    assert LOOSE in _text(offered, "RS-005")
    assert GOODS not in _text(offered, "RS-005")
    added = await chat.press(_button(offered, "1"))
    assert LOOSE in _text(added, "RS-004")
    assert (loose, "RK-2026-013") in await _links(pool)
    assert await _payments(pool) == before
    assert "= Resultado: S/ 5,164.00" in _text(await chat.press(_button(added, "Volver")), "RS-001")

    # live-run #8: RS-014, RS-013, then RS-018 for the old button
    assert "No hay gastos sin embarque" in _text(await chat.press(_button(added, "Añadir gasto")), "RS-014")
    picks = await chat.press(_button(added, "Quitar gasto"))
    lines = _text(picks, "RS-013").splitlines()
    number = next(line.split(".")[0] for line in lines if LOOSE in line)
    old = _button(picks, number)
    assert LOOSE not in _text(await chat.press(old), "RS-004")
    assert (loose, "RK-2026-013") not in await _links(pool)
    again = await chat.press(old)
    assert again.texts_with("RS-018")
    listed = await chat.press(_button(await chat.send("/resultados"), "Otros embarques"))
    card = await chat.press(_button(listed, "014"))
    bare = await chat.press(_button(card, "Ver costos"))
    assert "· pedido ·" in _text(bare, "RS-004")
    assert (await chat.press(_button(bare, "Quitar gasto"))).texts_with("RS-015")
    return again


async def _list_and_month(pool: Pool, chat: CatalogChat, costs: Replies) -> None:
    """Steps 9 to 11: the list and its pages, the month and its gastos."""
    # live-run #9: RS-010, newest first, with RS-521 and RS-106
    async with pool.connection() as conn:
        for n in range(9, 13):
            await results_db.sale(conn, f"RK-2026-{n:03d}", "100")
    card = await chat.press(_button(costs, "Volver"))
    listed = await chat.press(_button(card, "Otros embarques"))
    page = _text(listed, "RS-010")
    assert page.index("RK-2026-012") < page.index("RK-2026-015") < page.index("RK-2026-014")
    rest = _text(await chat.press(_button(listed, "Más")), "RS-010")
    assert "RK-2026-013 · S/ 5,400.00 · 10.3 % · cobrado 70 %" in rest

    # live-run #10: RS-020 with RS-527 and RS-528
    async with pool.connection() as conn:
        quote = await results_db.sale(conn, "RK-2026-016", "100", results_db.Terms(rate=None))
        await results_db.embarque(conn, quote, "RK-2026-016", date(2026, 12, 6))
        usd = results_db.Paid(category="Pallets", currency="USD")
        await results_db.gasto(conn, 12, "20", paid=usd)
    assert (await chat.press(_button(listed, "Mes"))).texts_with("RS-020")
    # "Mes" follows the database clock; the seeded rows are pinned to December 2026
    month = await chat.press("res_month_202612")
    text = _text(month, "RS-020")
    assert "Embarques cargados: 1 (RK-2026-013)" in text
    assert "Ventas: S/ 52,360.00" in text
    assert "− Gastos sin embarque: S/ 236.00" in text
    assert "= Queda en el mes: S/ 5,164.00" in text
    assert "IGV por recuperar de estos embarques: S/ 7,920.00" in text
    assert "Sin resultado, fuera de los totales: RK-2026-016" in text
    assert "En otra moneda, no restados: Pallets USD 20.00" in text
    assert "Por cobrar: USD 17,220.00" in text
    assert "Por pagar: S/ 53,100.00" in text
    assert "Gastos sin factura: 1" in text

    # live-run #11: RS-021 and back; "Mes anterior" and "Embarques" from the month card
    loose = await chat.press(_button(month, "Gastos sin embarque"))
    assert "Total: S/ 236.00" in _text(loose, "RS-021")
    month = await chat.press(_button(loose, "Volver"))
    assert "noviembre 2026" in _text(await chat.press(_button(month, "Mes anterior")), "RS-020")
    assert (await chat.press(_button(month, "Embarques"))).texts_with("RS-010")


@pytest.mark.parametrize("channel", CHANNELS)
async def test_the_owner_walks_the_results_script(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-W9 to R-W18: live-run #2 to #11 in one chat, on both channels."""
    chat = chat_for(db_pool, tmp_path, channel)
    await _first_cards(db_pool, chat)
    costs = await _costs_and_gastos(db_pool, chat)
    await _list_and_month(db_pool, chat, costs)


async def test_another_admin_is_told_only_the_owner_sees_results(db_pool: Pool, tmp_path: Path) -> None:
    """R-W2: live-run #1, RS-009 for the command and for a button."""
    await rs001(db_pool)
    chat = chat_for(db_pool, tmp_path, CHANNELS[0], sender=SENDER)
    await chat.ready()
    async with db_pool.connection() as conn:
        await store.grant(conn, SENDER, "admin", OWNER, await store.db_now(conn))

    for replies in (await chat.send("/resultados"), await chat.press("res_month_0")):
        assert "Solo el dueño" in _text(replies, "RS-009")


async def test_a_person_without_the_area_sees_no_result(db_pool: Pool, tmp_path: Path) -> None:
    """R-W2: live-run edge, a person with another area gets nothing of results."""
    await rs001(db_pool)
    chat = chat_for(db_pool, tmp_path, CHANNELS[0], sender=SENDER)

    for replies in (await chat.send("/resultados"), await chat.press("res_month_202612")):
        assert not [sent for sent in replies if (sent.rule_id or "").startswith("RS-")]


async def test_with_the_module_off_nothing_answers(db_pool: Pool, tmp_path: Path) -> None:
    """R-W1: live-run edge, the command and an old button after the module is switched off."""
    await rs001(db_pool)
    chat = chat_for(db_pool, tmp_path, CHANNELS[0], results_on=False)

    for replies in (await chat.send("/resultados"), await chat.press("res_month_0")):
        assert not [sent for sent in replies if (sent.rule_id or "").startswith("RS-")]


async def test_gastos_asks_the_container_by_number_alone(db_pool: Pool, tmp_path: Path) -> None:
    """R-W6: live-run #12, a person with Gastos only sees numbers and "De ninguno", never amounts."""
    await rs001(db_pool)
    async with db_pool.connection() as conn:
        await results_db.sale(conn, "RK-2026-014", "12000")
    chat = gastos_chat(db_pool, tmp_path, CHANNELS[0], sender=DB_CHATTER, boxes=None)
    await chat.ready()

    asked = await _register(db_pool, chat, "Transporte")

    [question] = [sent for sent in asked if any(b.title == "De ninguno" for b in sent.buttons)]
    assert [b.title for b in question.buttons] == ["RK-2026-014", "RK-2026-013", "De ninguno", "Después"]
    assert "S/" not in question.text
    assert "USD" not in question.text
