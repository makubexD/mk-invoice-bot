"""The Compras walk fixes: R-Q51, R-Q58, R-Q63 and R-Q67, on both channels unless noted."""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path

import pytest

from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    CHANNELS,
    OWNER,
    CatalogChat,
    Channel,
    Replies,
    clean_catalog_chat,
)
from integration.purchases_chat import (  # noqa: F401  clean_purchases is autouse once imported
    Paying,
    clean_paying,
    clean_purchases,
    purchases_chat,
)
from integration.test_purchases_invoice import _XML, _attach, _world
from integration.test_purchases_pay import _asked_by_mail
from integration.test_purchases_payments import ordered
from integration.test_purchases_prices import _draft, _rows
from integration.test_purchases_supplier import _focus, _press, _seed
from invoicebot.kernel import store
from invoicebot.store.db import Pool

pytestmark = [pytest.mark.asyncio(loop_scope="session"), pytest.mark.usefixtures("clean_paying")]


async def _order_again(chat: CatalogChat, pool: Pool) -> int:
    """A second confirmed order to the same supplier for the same goods."""
    ((supplier,),) = await _rows(pool, "SELECT supplier_id FROM purchases_requests")
    ((product,),) = await _rows(pool, "SELECT DISTINCT product_id FROM purchases_lines")
    request = await _draft(pool, OWNER, supplier, [product], 10)
    asked = await chat.press(f"com_price_{request}")
    await chat.press(_press(asked, "Sin IGV"))
    replies = await chat.send("2")
    offered = await chat.press(_press(replies, "No dice"))
    await chat.press(_press(offered, "Solo pagar"))
    return request


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_bare_number_at_cp100_asks_the_same_question_again(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-Q51: a number typed at CP-100 does not restart the list or lose its lines."""
    await _seed(db_pool, [], ["Gaseosa Cola", "Gaseosa Lima"])
    chat = purchases_chat(db_pool, tmp_path, channel)
    await chat.send("/compras")
    await chat.press("com_byproduct")
    await chat.press(_press(await chat.send("Gaseosa"), "Gaseosa Cola"))
    which = await chat.send("10\n5 Gaseosa")
    assert which[-1].rule_id == "CP-100"

    again = await chat.send("2")

    focus = await _focus(db_pool, await chat.ready())
    assert again[-1].rule_id == "CP-100"
    assert focus["step"] == "newwhich"
    assert [line["quantity"] for line in focus["lines"]] == ["10"]
    assert focus["pending"][0]["quantity"] == "5"


@pytest.mark.parametrize("channel", CHANNELS)
async def test_an_old_cp100_button_does_not_answer_the_next_line(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-Q51: a CP-100 button answers only the question it was shown for."""
    await _seed(db_pool, [], ["Gaseosa Cola", "Gaseosa Lima"])
    chat = purchases_chat(db_pool, tmp_path, channel)
    await chat.send("/compras")
    await chat.press("com_byproduct")
    await chat.press(_press(await chat.send("Gaseosa"), "Gaseosa Cola"))
    first = await chat.send("4 Gaseosa\n6 Gaseosa")
    old = _press(first, "Gaseosa Lima")
    second = await chat.press(old)
    assert second[-1].rule_id == "CP-100"

    again = await chat.press(old)

    focus = await _focus(db_pool, await chat.ready())
    assert again[-1].rule_id == "CP-100"
    assert focus["step"] == "newwhich"
    assert [line["quantity"] for line in focus["lines"]] == ["4"]
    assert focus["pending"][0]["quantity"] == "6"


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_later_quotation_after_a_sale_change_takes_the_new_quantity(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-Q63: a later quotation starts from the final version and the sale's new quantity."""
    world = Paying(db_pool, tmp_path)
    chat = world.chat(channel)
    request = await _asked_by_mail(world, chat)
    async with db_pool.connection() as conn:
        await conn.execute(
            "UPDATE purchases_requests SET sale_wanted = (SELECT jsonb_object_agg(l.asked_product_id, '25')"
            " FROM purchases_lines l JOIN purchases_versions v ON v.id = l.version_id AND v.version = 0)"
        )
    proposed = await chat.press(f"com_salechange_{request}")
    await chat.press(_press(proposed, "Enviar"))

    asked = await chat.press(f"com_price_{request}")
    await chat.press(_press(asked, "Sin IGV"))
    replies = await chat.send("2")
    assert replies[-1].rule_id == "CP-024"
    compared = await chat.press(_press(replies, "No dice"))
    await chat.press(_press(compared, "Es la final"))

    assert await _rows(
        db_pool,
        "SELECT l.quantity FROM purchases_lines l JOIN purchases_versions v ON v.id = l.version_id"
        " WHERE v.version = 2",
    ) == [(Decimal(25),)]
    assert await _rows(
        db_pool,
        "SELECT state, total_net, total_gross FROM purchases_versions WHERE version = 2",
    ) == [("final", Decimal("50.00"), Decimal("59.00"))]


async def test_a_later_quotation_skips_a_product_the_sale_dropped(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q63: after a changed sale, a dropped product is not asked again."""
    chat = Paying(db_pool, tmp_path).chat()
    (supplier,), (soda, water) = await _seed(db_pool, ["Bebidas Alfa"], ["Gaseosa A", "Agua B"])
    request = await _draft(db_pool, OWNER, supplier, [soda, water], 10)
    asked = await chat.press(f"com_price_{request}")
    await chat.press(_press(asked, "Sin IGV"))
    await chat.send("2")
    validity = await chat.send("3")
    offered = await chat.press(_press(validity, "No dice"))
    await chat.press(_press(offered, "Solo pagar"))
    async with db_pool.connection() as conn:
        await conn.execute(
            "UPDATE purchases_requests SET sale_wanted = %s::jsonb WHERE id = %s",
            (json.dumps({str(soda): "10"}), request),
        )

    asked = await chat.press(f"com_price_{request}")
    first = await chat.press(_press(asked, "Sin IGV"))
    assert first[-1].rule_id == "CP-016"
    assert "Gaseosa A" in first[-1].text
    assert "Agua B" not in first[-1].text
    validity = await chat.send("4")
    saved = await chat.press(_press(validity, "No dice"))

    assert "CP-017" in [reply.rule_id for reply in saved]
    assert await _rows(
        db_pool,
        "SELECT l.asked_product_id, l.product_id, l.quantity, l.price FROM purchases_lines l"
        " JOIN purchases_versions v ON v.id = l.version_id WHERE v.version = 2",
    ) == [(soda, soda, Decimal(10), Decimal("4.00"))]


async def test_a_later_quotation_keeps_an_accepted_replacement(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q63: after an accepted REEMPLAZO, the later quotation asks for the replacement."""
    chat = Paying(db_pool, tmp_path).chat()
    (supplier,), (product, other) = await _seed(db_pool, ["Bebidas Alfa"], ["Gaseosa A 500 ml", "Agua B 1 L"])
    request = await _draft(db_pool, OWNER, supplier, [product], 10)
    asked = await chat.press(f"com_price_{request}")
    await chat.press(_press(asked, "Sin IGV"))
    await chat.send("otro")
    await chat.send("Agua B 1 L")
    question = await chat.press(_press(await chat.send("3"), "No dice"))
    offered = await chat.press(_press(question, "Aceptar reemplazo"))
    await chat.press(_press(offered, "Solo pagar"))

    asked = await chat.press(f"com_price_{request}")
    priced = await chat.press(_press(asked, "Sin IGV"))
    assert priced[-1].rule_id == "CP-016"
    assert "Agua B 1 L" in priced[-1].text
    compared = await chat.press(_press(await chat.send("4"), "No dice"))
    await chat.press(_press(compared, "Es la final"))

    assert await _rows(
        db_pool,
        "SELECT l.asked_product_id, l.product_id, l.replacement FROM purchases_lines l"
        " JOIN purchases_versions v ON v.id = l.version_id WHERE v.version = 2",
    ) == [(product, other, "accepted")]


async def test_a_later_quotation_after_a_refused_replacement_asks_the_original(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-Q63: after a refused REEMPLAZO, the later quotation asks the product first requested."""
    chat = Paying(db_pool, tmp_path).chat()
    (supplier,), (product, _) = await _seed(db_pool, ["Bebidas Alfa"], ["Gaseosa A 500 ml", "Agua B 1 L"])
    request = await _draft(db_pool, OWNER, supplier, [product], 10)
    asked = await chat.press(f"com_price_{request}")
    await chat.press(_press(asked, "Sin IGV"))
    await chat.send("otro")
    await chat.send("Agua B 1 L")
    question = await chat.press(_press(await chat.send("3"), "No dice"))
    assert question[-1].rule_id == "CP-027"
    refused = await chat.press(_press(question, "Rechazar"))
    assert refused[-1].rule_id == "CP-030"

    asked = await chat.press(f"com_price_{request}")
    priced = await chat.press(_press(asked, "Sin IGV"))
    assert priced[-1].rule_id == "CP-016"
    assert "Gaseosa A 500 ml" in priced[-1].text
    await chat.press(_press(await chat.send("4"), "No dice"))

    assert await _rows(
        db_pool,
        "SELECT l.asked_product_id, l.product_id, l.replacement FROM purchases_lines l"
        " JOIN purchases_versions v ON v.id = l.version_id WHERE v.version = 2",
    ) == [(product, product, "none")]


async def test_a_later_quotation_naming_the_original_clears_an_accepted_replacement(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-Q63: naming the asked product in the later quotation clears an accepted REEMPLAZO."""
    chat = Paying(db_pool, tmp_path).chat()
    (supplier,), (product, _) = await _seed(db_pool, ["Bebidas Alfa"], ["Gaseosa A 500 ml", "Agua B 1 L"])
    request = await _draft(db_pool, OWNER, supplier, [product], 10)
    asked = await chat.press(f"com_price_{request}")
    await chat.press(_press(asked, "Sin IGV"))
    await chat.send("otro")
    await chat.send("Agua B 1 L")
    question = await chat.press(_press(await chat.send("3"), "No dice"))
    offered = await chat.press(_press(question, "Aceptar reemplazo"))
    await chat.press(_press(offered, "Solo pagar"))

    asked = await chat.press(f"com_price_{request}")
    repriced = await chat.press(_press(asked, "Sin IGV"))
    assert "Agua B 1 L" in repriced[-1].text
    which = await chat.send("otro")
    assert which[-1].rule_id == "CP-022"
    assert "Gaseosa A 500 ml" in which[-1].text
    original = await chat.send("Gaseosa A 500 ml")
    assert original[-1].rule_id == "CP-016"
    assert "Gaseosa A 500 ml" in original[-1].text
    compared = await chat.press(_press(await chat.send("4"), "No dice"))
    await chat.press(_press(compared, "Es la final"))

    assert await _rows(
        db_pool,
        "SELECT l.asked_product_id, l.product_id, l.replacement FROM purchases_lines l"
        " JOIN purchases_versions v ON v.id = l.version_id WHERE v.version = 2",
    ) == [(product, product, "none")]


async def test_no_dice_after_escribir_fecha_saves_and_closes_the_focus(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q58: "No dice" still saves when "Escribir fecha" was pressed before it."""
    chat = Paying(db_pool, tmp_path).chat()
    request = await ordered(chat, db_pool)
    asked = await chat.press(f"com_price_{request}")
    await chat.press(_press(asked, "Sin IGV"))
    validity = await chat.send("3")
    await chat.press(_press(validity, "Escribir fecha"))
    said = await chat.press(_press(validity, "No dice"))

    assert "CP-017" in [reply.rule_id for reply in said]
    assert await _rows(db_pool, "SELECT count(*) FROM purchases_versions WHERE version = 2") == [(1,)]
    person = await chat.ready()
    async with db_pool.connection() as conn:
        assert await store.get_focus(conn, person) is None


async def test_escribir_fecha_pressed_twice_asks_the_date_again(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q58: a second "Escribir fecha" asks CP-025 again."""
    chat = Paying(db_pool, tmp_path).chat()
    request = await ordered(chat, db_pool)
    asked = await chat.press(f"com_price_{request}")
    await chat.press(_press(asked, "Sin IGV"))
    validity = await chat.send("3")
    button = _press(validity, "Escribir fecha")

    first = await chat.press(button)
    again = await chat.press(button)

    assert first[-1].rule_id == "CP-025"
    assert again[-1].rule_id == "CP-025"


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_suppliers_number_on_another_expense_says_cp218(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-Q67: the same XML on a second purchase names the number and files nothing there."""
    chat = _world(db_pool, tmp_path).chat(channel)
    first = await ordered(chat, db_pool)
    await _attach(chat, first, _XML)
    second = await _order_again(chat, db_pool)

    replies: Replies = await _attach(chat, second, _XML)

    assert replies[-1].rule_id == "CP-218"
    assert "F001-123" in replies[-1].text
    assert "CP-179" not in [sent.rule_id for sent in replies]
    assert await _rows(
        db_pool,
        f"SELECT invoice_doc FROM purchases_requests WHERE id = {second}",  # noqa: S608  test id
    ) == [(None,)]
