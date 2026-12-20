"""Asking a change and the original product, in the supplier's thread (R-Q59, R-Q62)."""

from __future__ import annotations

from pathlib import Path

import pytest

from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    CHANNELS,
    Channel,
    clean_catalog_chat,
)
from integration.purchases_chat import (  # noqa: F401  clean_purchases is autouse once imported
    clean_purchases,
)
from integration.test_purchases_order import _priced, _states
from integration.test_purchases_prices import _draft
from integration.test_purchases_supplier import _press, _titles
from integration.test_purchases_thread_mail import asked_and_priced
from invoicebot.store.db import Pool

pytestmark = pytest.mark.asyncio(loop_scope="session")


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_typed_change_leaves_once_on_enviar(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-Q62: CP-039, CP-040, "Ver correo", then CP-206 in the thread on "Enviar", once."""
    chat, mail, request, _ = await asked_and_priced(db_pool, tmp_path, channel)

    assert (await chat.press(f"com_change_{request}"))[-1].rule_id == "CP-039"
    asked = await chat.send("entrega el viernes")
    assert asked[-1].rule_id == "CP-040"
    assert _titles(asked) == ["Enviar", "Ver correo", "Volver"]
    assert len(mail.sent) == 1
    shown = await chat.press(_press(asked, "Ver correo"))
    assert "Hola, entrega el viernes" in shown[-1].text

    await chat.press(_press(asked, "Enviar"))
    again = await chat.press(_press(asked, "Enviar"))

    assert [draft.body.splitlines()[0] for draft in mail.sent[1:]] == ["Hola, entrega el viernes"]
    assert again[-1].rule_id == "CP-169"
    assert await _states(db_pool) == [("sent", None)]


async def test_a_request_never_mailed_has_no_change_to_ask(db_pool: Pool, tmp_path: Path) -> None:
    """E-D375: with no thread the button shows the card."""
    chat, mail, request, _ = await asked_and_priced(db_pool, tmp_path)
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM k_mail_sends")

    shown = await chat.press(f"com_change_{request}")

    assert shown[-1].rule_id == "CP-169"
    assert len(mail.sent) == 1


async def test_pedir_el_original_sends_once(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q59: CP-208 on that tap and CP-028; a second press sends nothing more."""
    chat, mail, request, _ = await asked_and_priced(db_pool, tmp_path)
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE purchases_lines SET replacement = 'pending' WHERE price IS NOT NULL")

    first = await chat.press(f"com_original_{request}_1_0")
    second = await chat.press(f"com_original_{request}_1_0")

    assert [first[-1].rule_id, second[-1].rule_id] == ["CP-028", "CP-028"]
    assert len(mail.sent) == 2
    assert "como lo pedimos" in mail.sent[1].body


async def test_pedir_cambios_of_a_comparison_asks_whom(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q61, R-Q62: CP-038 offers "Pedir cambios"; CP-041 lists the suppliers with a thread."""
    chat, _, request, _ = await asked_and_priced(db_pool, tmp_path)
    async with db_pool.connection() as conn:
        query = "SELECT r.supplier_id, l.product_id FROM purchases_requests r, purchases_lines l LIMIT 1"
        supplier, soda = await (await conn.execute(query)).fetchone()
    # A second offer for the same goods that was never mailed.
    other = await _draft(db_pool, await chat.ready(), supplier, [soda])

    compared = await _priced(chat, other, "5")
    whom = await chat.press(_press(compared, "Pedir cambios"))

    assert whom[-1].rule_id == "CP-041"
    assert _titles(whom) == ["Bebidas Alfa", "Volver"]
    assert (await chat.press(_press(whom, "Bebidas Alfa")))[-1].rule_id == "CP-039"
    assert request != other


async def test_pedir_cambio_for_a_changed_sale_mails_the_quantities(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q66: CP-048, then CP-207 in the thread only on "Enviar"."""
    chat, mail, request, _ = await asked_and_priced(db_pool, tmp_path)
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE purchases_requests SET state = 'accepted', final_version = 1")
        await conn.execute(
            "UPDATE purchases_requests SET sale_wanted = (SELECT jsonb_object_agg(l.asked_product_id, '99')"
            " FROM purchases_lines l JOIN purchases_versions v ON v.id = l.version_id AND v.version = 1)"
        )

    asked = await chat.press(f"com_salechange_{request}")
    sent_before = len(mail.sent)
    await chat.press(_press(asked, "Enviar"))

    assert asked[-1].rule_id == "CP-048"
    assert "99 ×" in asked[-1].text
    assert sent_before == 1
    assert "por favor, cambien el pedido: 99 ×" in mail.sent[-1].body


async def test_an_older_enviar_never_sends_the_newer_change(db_pool: Pool, tmp_path: Path) -> None:
    """E-D376: two changes proposed; the first one's button shows the card and sends nothing."""
    chat, mail, request, _ = await asked_and_priced(db_pool, tmp_path)
    await chat.press(f"com_change_{request}")
    first = await chat.send("entrega el viernes")
    await chat.press(f"com_change_{request}")
    second = await chat.send("entrega el lunes")

    stale = await chat.press(_press(first, "Enviar"))

    assert stale[-1].rule_id == "CP-169"
    assert len(mail.sent) == 1
    await chat.press(f"com_change_{request}")
    third = await chat.send("entrega el lunes")
    await chat.press(_press(second, "Enviar"))
    assert _press(third, "Enviar") == _press(second, "Enviar")
    assert [draft.body.splitlines()[0] for draft in mail.sent[1:]] == ["Hola, entrega el lunes"]
