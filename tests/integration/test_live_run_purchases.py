"""docs/manual/live-run.md, "Compras": the script played end to end on both channels (E9).

[manual]: looking at the throwaway inbox, Enviados and Drive.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    CHANNELS,
    OWNER,
    SENDER,
    SENDER_NAME,
    CatalogChat,
    Channel,
    Replies,
    clean_catalog_chat,
)
from integration.purchases_chat import (  # noqa: F401  clean_purchases is autouse once imported
    FACTORIES,
    Paying,
    clean_paying,
    clean_purchases,
    mail_tick,
    revoke,
)
from integration.sales_chat import OPERATIONS, SALES_SECTION, sales_deps
from integration.test_purchases_supplier import _price, _seed
from invoicebot.channels.base import OutboundMessage
from invoicebot.kernel.files import MediaFile
from invoicebot.kernel.store import db_now, grant
from invoicebot.store.db import Pool

pytestmark = [pytest.mark.asyncio(loop_scope="session"), pytest.mark.usefixtures("clean_paying")]

SUPPLIER = "Bebidas Alfa"
PRODUCT = "Gaseosa 500 ml"
ADDRESS = "ventas@example.com"
ROWS = ["Cuenta habitual", "Horas sin respuesta", "Armado (servicio y …", "IGV", "Volver"]


def _rules(replies: Replies) -> list[str | None]:
    return [sent.rule_id for sent in replies]


def _titles(replies: Replies) -> list[str]:
    return [b.title for sent in replies for b in sent.buttons]


async def _tap(chat: CatalogChat, replies: Replies, title: str) -> Replies:
    found = [b.id for sent in replies for b in sent.buttons if b.title == title]
    assert found, f"no button {title!r} in {_titles(replies)}"
    return await chat.press(found[-1])


async def _queued(pool: Pool, person: str, rule: str) -> list[OutboundMessage]:
    """What the outbox holds for ``person`` with ``rule``."""
    async with pool.connection() as conn:
        cur = await conn.execute('SELECT payload_json FROM outbox WHERE "to" = %s ORDER BY id', (person,))
        sent = [OutboundMessage.model_validate(row[0]) for row in await cur.fetchall()]
    return [message for message in sent if message.rule_id == rule]


async def _supplier_with_history(pool: Pool, *, address: str | None = ADDRESS) -> int:
    """The script's precondition: a supplier with a past price and a bank account."""
    (alfa,), (soda,) = await _seed(pool, [SUPPLIER], [PRODUCT])
    await _price(pool, soda, alfa, date(2027, 1, 14))
    async with pool.connection() as conn:
        await conn.execute("UPDATE catalog_parties SET quote_email = %s WHERE id = %s", (address, alfa))
        await conn.execute(
            "UPDATE catalog_parties SET bank = %s::jsonb WHERE id = %s",
            ('{"bank": "Banco A", "account": "001-1", "currency": "PEN"}', alfa),
        )
    return alfa


async def _asked_by_product(chat: CatalogChat) -> CatalogChat:
    """live-run #2: the chat, waiting for the lines of the picked product."""
    await chat.send("/compras")
    await chat.press("com_byproduct")
    await _tap(chat, await chat.send("Gaseosa"), PRODUCT)
    return chat


async def _to_supplier(chat: CatalogChat) -> Replies:
    """live-run #1 to #3: /compras, Por producto, the line."""
    await chat.send("/compras")
    await chat.press("com_byproduct")
    found = await chat.send("Gaseosa")
    await _tap(chat, found, PRODUCT)
    which = await chat.send("100 " + PRODUCT)
    return await _tap(chat, which, PRODUCT)


async def _ask_and_send(paying: Paying, buyer: CatalogChat) -> None:
    """live-run #1 to #6: from the home to the request mail."""
    home = await buyer.send("/compras")  # #1
    assert home[-1].rule_id == "CP-001"
    assert _titles(home) == [
        "Mis compras (0)",
        "Por producto",
        "Por categoría",
        "Cotización anterior",
        "Por pagar (0)",
        "Salir",
    ]

    asked = await _tap(buyer, home, "Por producto")  # #2
    assert asked[-1].rule_id == "CP-094"
    lines = await _tap(buyer, await buyer.send("Gaseosa"), PRODUCT)
    assert lines[-1].rule_id == "CP-095"
    assert "CP-021" in _rules(await buyer.send("sin cantidad"))
    which = await buyer.send("100 " + PRODUCT)
    assert which[-1].rule_id == "CP-100"  # no brand word in the line: it asks which product
    usual = await _tap(buyer, which, PRODUCT)
    assert usual[-1].rule_id == "CP-002"  # #3

    place = await _tap(buyer, usual, SUPPLIER)  # #4
    assert place[-1].rule_id == "CP-006"
    when = await _tap(buyer, place, "Sede")
    assert when[-1].rule_id == "CP-007"
    assert (await buyer.send("mañana"))[-1].rule_id == "CP-008"
    ready = await buyer.send("15/01")
    assert ready[-1].rule_id == "CP-009"  # #5

    shown = await _tap(buyer, ready, "Ver correo")
    assert shown[-1].rule_id == "CP-010"
    assert "Pedido de precios: " in shown[-1].text
    sent = await _tap(buyer, ready, "Enviar")
    assert _rules(sent) == ["CP-011", "CP-086"]  # #6, CP-086 is the admin's
    assert await _queued(paying.pool, OWNER, "CP-086")
    assert not await _queued(paying.pool, SENDER, "CP-086")
    (mail,) = paying.mail.sent
    assert mail.to == (ADDRESS,)
    assert mail.subject.startswith("Pedido de precios: ")
    assert mail.body.endswith(f"{SENDER_NAME} · Compras")


async def _reply_and_price(paying: Paying, buyer: CatalogChat) -> Replies:
    """live-run #7 to #10: the supplier's PDF, the typed price and the file in Drive."""
    await mail_tick(buyer)
    thread = next(m.thread_id for m in paying.mail.messages.values() if m.sent)  # #7
    reply = paying.mail.add(thread, sender=ADDRESS, attachment_names=("cotizacion.pdf",), verified=True)
    paying.mail.files[reply.id] = (MediaFile(b"%PDF-1.4 x", "application/pdf", "cotizacion.pdf"),)
    await mail_tick(buyer)
    (told,) = await _queued(paying.pool, SENDER, "CP-019")  # #8
    assert [b.title for b in told.buttons] == ["Escribir precios", "No es cotización"]
    assert (await buyer.press(told.buttons[1].id))[-1].rule_id == "CP-031"

    igv = await buyer.press(told.buttons[0].id)  # #9
    assert igv[-1].rule_id == "CP-015"
    price = await _tap(buyer, igv, "Sin IGV")
    assert price[-1].rule_id == "CP-016"
    assert (await buyer.send("otro"))[-1].rule_id == "CP-022"
    price = await _tap(buyer, await buyer.press(told.buttons[0].id), "Sin IGV")
    assert price[-1].rule_id == "CP-016"
    validity = await buyer.send("2")
    assert validity[-1].rule_id == "CP-024"
    saved = await _tap(buyer, validity, "No dice")
    assert _rules(saved) == ["CP-026", "CP-033"]  # #10, #11

    (request,) = await paying.folders.children(OPERATIONS)
    assert request.name.endswith(f"_{SUPPLIER}")
    filed = paying.folders.mkdir(f"{OPERATIONS}/{request.name}/1_Cotizacion/Proveedores")
    (pdf,) = await paying.folders.children(filed)
    assert pdf.name.endswith(f"_compra_{SUPPLIER}_cotizacion.pdf")
    async with paying.pool.connection() as conn:  # the price is in the catalog's history
        cur = await conn.execute("SELECT amount FROM catalog_prices ORDER BY id DESC LIMIT 1")
        assert await cur.fetchone() == (Decimal("2.00"),)
    return saved


@pytest.mark.parametrize("channel", CHANNELS)
async def test_the_walk_from_compras_to_an_accepted_order(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-Q51 to R-Q61: live-run #1 to #13, the buyer and the admin."""
    await _supplier_with_history(db_pool)
    paying = Paying(db_pool, tmp_path)
    buyer = paying.chat(channel, SENDER)
    await _ask_and_send(paying, buyer)
    saved = await _reply_and_price(paying, buyer)

    done = await _tap(buyer, saved, "Confirmar pedido")  # #12
    assert "CP-035" in _rules(done)
    (order,) = [m for m in paying.mail.sent if "está todo conforme" in m.body]
    assert order.to == (ADDRESS,)
    (owes,) = await _queued(db_pool, OWNER, "CP-037")
    assert [b.title for b in owes.buttons] == ["Pagar", "Más tarde"]
    admin = paying.chat(channel, OWNER)
    later = await admin.press(owes.buttons[1].id)
    assert later[-1].rule_id == "CP-093"  # "Más tarde" leaves it to pay
    assert "faltan S/ 236.00" in later[-1].text

    listed = await _tap(buyer, await buyer.send("/compras"), "Mis compras (1)")  # #13
    (row,) = [b for b in listed[-1].buttons if b.id.startswith("com_card_")]
    card = await buyer.press(row.id)
    assert card[-1].rule_id == "CP-093"
    assert "Aceptada" in card[-1].text
    thread = await _tap(buyer, card, "Ver hilo")
    assert thread[-1].rule_id == "CP-010"
    assert ADDRESS.replace(".", "․") in thread[-1].text
    assert "Anular" in _titles(card)


async def test_the_owner_sees_the_module_and_its_settings(db_pool: Pool, tmp_path: Path) -> None:
    """R-A32: live-run #14, "Módulos" and "Ajustes" of Compras, and the owner's home."""
    owner = Paying(db_pool, tmp_path).chat("telegram", OWNER)

    modules = await _tap(owner, await owner.send("/admin"), "Módulos")
    purchases = await _tap(owner, modules, "Compras")
    assert purchases[-1].text.endswith("Compras: encendido.")

    settings = await _tap(owner, await owner.send("/admin"), "Ajustes")
    shown = await _tap(owner, settings, "Compras")
    assert _titles(shown) == ROWS

    home = await owner.send("/compras")
    assert "Catálogo" in _titles(home)


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_supplier_with_no_mail(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-Q55: live-run #15, CP-012 and a typed address that is not one."""
    await _supplier_with_history(db_pool, address=None)
    buyer = Paying(db_pool, tmp_path).chat(channel, SENDER)
    usual = await _to_supplier(buyer)

    place = await _tap(buyer, usual, SUPPLIER)
    when = await _tap(buyer, place, "Sede")
    assert when[-1].rule_id == "CP-007"
    refused = await buyer.send("15/01")
    assert refused[-1].rule_id == "CP-012", _rules(refused)
    assert _titles(refused) == ["Escribir correo", "Precio a mano", "Volver"]
    assert (await _tap(buyer, refused, "Precio a mano"))[-1].rule_id == "CP-015"

    asked = await _tap(buyer, refused, "Escribir correo")
    assert asked[-1].rule_id == "CP-013"
    wrong = await buyer.send("no-es-correo")
    assert wrong[-1].rule_id == "CP-014"
    assert '"no-es-correo" no parece un correo' in wrong[-1].text


async def test_the_other_ways_to_answer(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q51 to R-Q58: live-run #2, #3, #4 and #8, "100" alone and the "Otro" buttons."""
    await _supplier_with_history(db_pool)
    paying = Paying(db_pool, tmp_path)
    buyer = paying.chat("telegram", SENDER)
    found = await (await _asked_by_product(buyer)).send("100")
    assert found[-1].rule_id == "CP-002"
    assert (await _tap(buyer, found, "Otro proveedor"))[-1].rule_id == "CP-005"

    usual = await (await _asked_by_product(buyer)).send("100")
    place = await _tap(buyer, usual, SUPPLIER)
    assert _titles(place) == [
        "Sede",
        "Volver",
    ]  # "Otra sede" only when there are more than the suggested ones


async def test_another_area_has_no_compras(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q51: live-run #16, a person with a business area but not ``compras``."""
    buyer = Paying(db_pool, tmp_path).chat("telegram", SENDER)
    await buyer.ready()
    await revoke(db_pool, SENDER)
    async with db_pool.connection() as conn:
        await grant(conn, SENDER, "gastos", OWNER, await db_now(conn))

    answer = await buyer.send("/compras")

    assert answer[-1].rule_id == "K-002"
    assert answer[-1].text.endswith("No tienes acceso a Compras.")


@pytest.mark.parametrize("channel", CHANNELS)
async def test_cancel_a_sent_request_and_press_again(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-Q75: live-run #17, "Anular" then "Solo anular"; an old button cancels nothing twice."""
    await _supplier_with_history(db_pool)
    paying = Paying(db_pool, tmp_path)
    buyer = paying.chat(channel, SENDER)
    usual = await _to_supplier(buyer)
    place = await _tap(buyer, usual, SUPPLIER)
    when = await _tap(buyer, place, "Sede")
    assert when[-1].rule_id == "CP-007"
    ready = await buyer.send("15/01")
    sent = await _tap(buyer, ready, "Enviar")
    assert _rules(sent) == ["CP-011", "CP-086"]

    home = await buyer.send("/compras")
    listed = await _tap(buyer, home, "Mis compras (1)")
    (row,) = [b for b in listed[-1].buttons if b.id.startswith("com_card_")]
    card = await buyer.press(row.id)
    asked = await _tap(buyer, card, "Anular")
    assert asked[-1].rule_id == "CP-080"
    done = await _tap(buyer, asked, "Solo anular")
    assert done[-1].rule_id == "CP-084"
    assert done[-1].text.endswith("Anulada.")

    again = await _tap(buyer, asked, "Solo anular")
    assert again[-1].rule_id == "CP-168"  # the card of a request with no price
    assert "Anulada" in again[-1].text
    assert "Anular" not in _titles(again)

    owner = paying.chat(channel, OWNER)
    listing = await _tap(owner, await owner.send("/catalogo"), "Proveedores")
    record = await _tap(owner, listing, SUPPLIER)
    confirm = await _tap(owner, record, "Ocultar proveedor")
    hidden = await _tap(owner, confirm, "Ocultar")
    assert str(hidden[-1].rule_id).startswith("CA-")
    assert SUPPLIER not in _titles(await _tap(owner, await owner.send("/catalogo"), "Proveedores"))


async def test_the_module_off(db_pool: Pool, tmp_path: Path) -> None:
    """R-A32: live-run, the module off: ``/compras`` opens nothing of it."""
    factories = {name: factory for name, factory in FACTORIES.items() if name != "purchases"}
    chat = CatalogChat(db_pool, tmp_path, "telegram", factories=factories, deps=sales_deps(), sender=SENDER)
    chat.erp_modules = {"sales": SALES_SECTION}
    chat.erp_keys = {"operations_folder_id": OPERATIONS, "mail": {"account": "ejemplo", "send_enabled": True}}

    answer = await chat.send("/compras")

    (help_text,) = answer  # capture's own help, which knows no /compras
    assert help_text.rule_id is None
    assert "/compras" not in help_text.text
