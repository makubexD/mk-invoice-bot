""" "Datos de unidad" in the chat (R-E13, R-E14), against real Postgres."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest

from integration.catalog_chat import (
    CatalogChat,
    Channel,
    Replies,
    Sent,
    clean_catalog_chat,  # noqa: F401  autouse once imported
)
from integration.exports_chat import (
    accepted_quote,
    approve_bl,
    bl_approved_at,
    clean_exports,  # noqa: F401  autouse once imported
    exports_chat,
)
from integration.purchases_chat import clean_purchases  # noqa: F401  autouse once imported
from integration.test_exports_packing_file import _List, seller  # noqa: F401  autouse once imported
from invoicebot.modules.exports import documents, records
from invoicebot.store.db import Pool

pytestmark = pytest.mark.asyncio(loop_scope="session")


def _one(replies: Replies, text_id: str) -> Sent:
    [message] = [reply for reply in replies if reply.rule_id == text_id]
    return message


async def _operation(pool: Pool, chat: CatalogChat) -> int:
    quote_id = await accepted_quote(pool, "COT-2027-001")
    await chat.press(f"emb_ok_{quote_id}")
    async with pool.connection() as conn:
        operation = await records.live_operation(conn, quote_id)
    assert operation is not None
    return operation.id


async def _unit(pool: Pool, operation_id: int) -> records.Unit:
    async with pool.connection() as conn:
        found = await records.get_unit(conn, operation_id)
    assert found is not None
    return found


async def _paste(chat: CatalogChat, operation_id: int, block: str) -> Sent:
    _one(await chat.press(f"emb_unit_{operation_id}"), "EM-020")
    return _one(await chat.send(block), "EM-019")


@pytest.mark.parametrize("channel", ["telegram", "whatsapp"])
async def test_the_block_is_shown_and_confirmed(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-E13: EM-019 shows what was read; "Correcto" does the step."""
    chat = exports_chat(db_pool, tmp_path, channel)
    operation_id = await _operation(db_pool, chat)

    shown = await _paste(chat, operation_id, "Contenedor: ABCU1234567\nPlaca: nada\nTara: 3900")

    assert "Contenedor: ABCU1234567" in shown.text
    assert "Placa: —" in shown.text
    assert "Tara: 3900 kg" in shown.text
    assert [b.title for b in shown.buttons] == ["Correcto", "Corregir", "Volver"]
    assert (await _unit(db_pool, operation_id)).confirmed_at is None
    card = _one(await chat.press(shown.buttons[0].id), "EM-011")
    assert "✓ Unidad" in card.text


async def test_a_correction_replaces_only_what_it_holds(db_pool: Pool, tmp_path: Path) -> None:
    """R-E13: "Corregir" takes the block again; other values stay, and a bad one wipes nothing."""
    chat = exports_chat(db_pool, tmp_path, "telegram")
    operation_id = await _operation(db_pool, chat)
    shown = await _paste(chat, operation_id, "Contenedor: ABCU1234567\nTara: 3900\nPlaca: AAA-111")

    _one(await chat.press(shown.buttons[1].id), "EM-020")
    await chat.send("Placa: BBB-222\nContenedor: malo")

    noted = await _unit(db_pool, operation_id)
    held = (noted.plate_tractor, noted.tare_kg, noted.container)
    assert held == ("BBB-222", Decimal("3900"), "ABCU1234567")


async def test_a_tare_that_may_be_two_weights_keeps_the_noted_one(db_pool: Pool, tmp_path: Path) -> None:
    """R-E34: "3.800" is not read, and does not wipe the tare already noted."""
    chat = exports_chat(db_pool, tmp_path, "telegram")
    operation_id = await _operation(db_pool, chat)
    shown = await _paste(chat, operation_id, "Contenedor: ABCU1234567\nTara: 3900")

    _one(await chat.press(shown.buttons[1].id), "EM-020")
    _one(await chat.send("Tara: 3.800"), "EM-066")
    await chat.send("Placa: BBB-222\nTara: 3.800")

    noted = await _unit(db_pool, operation_id)
    assert (noted.plate_tractor, noted.tare_kg) == ("BBB-222", Decimal("3900"))


async def test_a_message_with_no_known_line_is_asked_again(db_pool: Pool, tmp_path: Path) -> None:
    """R-E13: nothing is saved, and the next message is still read."""
    chat = exports_chat(db_pool, tmp_path, "telegram")
    operation_id = await _operation(db_pool, chat)
    await chat.press(f"emb_unit_{operation_id}")

    _one(await chat.send("no tengo los datos"), "EM-066")

    _one(await chat.send("Placa: AAA-111"), "EM-019")


async def test_what_was_typed_once_fills_itself(db_pool: Pool, tmp_path: Path) -> None:
    """R-E14: the MTC by RUC, the TUC by plate and the DNI by licence."""
    chat = exports_chat(db_pool, tmp_path, "telegram")
    operation_id = await _operation(db_pool, chat)
    await _paste(
        chat,
        operation_id,
        "RUC: 20000000001\nMTC: MTC-1\nPlaca: AAA-111\nTUC: TUC-1\nLicencia: Q00000001\nDNI: 00000001",
    )
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM exports_units")

    shown = await _paste(chat, operation_id, "RUC: 20000000001\nPlaca: aaa111\nLicencia: q-00000001")

    assert "MTC: MTC-1" in shown.text
    assert "TUC: TUC-1" in shown.text
    assert "DNI: 00000001" in shown.text
    assert (await _unit(db_pool, operation_id)).driver_dni == "00000001"


async def test_another_driver_does_not_keep_the_noted_dni(db_pool: Pool, tmp_path: Path) -> None:
    """R-E14: a new licence with no known DNI leaves it missing; the same licence keeps it."""
    chat = exports_chat(db_pool, tmp_path, "telegram")
    operation_id = await _operation(db_pool, chat)
    await _paste(chat, operation_id, "Licencia: Q00000001\nDNI: 00000001")
    await _paste(chat, operation_id, "Licencia: Q00000001")
    assert (await _unit(db_pool, operation_id)).driver_dni == "00000001"

    await _paste(chat, operation_id, "Licencia: Q00000002")

    assert (await _unit(db_pool, operation_id)).driver_dni is None


async def test_a_new_block_waits_for_correct_again(db_pool: Pool, tmp_path: Path) -> None:
    """R-E13: values pasted after "Correcto" are unconfirmed."""
    chat = exports_chat(db_pool, tmp_path, "telegram")
    operation_id = await _operation(db_pool, chat)
    shown = await _paste(chat, operation_id, "Contenedor: ABCU1234567")
    await chat.press(shown.buttons[0].id)

    await _paste(chat, operation_id, "Contenedor: ABCU7654321")

    assert (await _unit(db_pool, operation_id)).confirmed_at is None


async def test_a_block_with_other_seals_redoes_the_list_and_the_bl(db_pool: Pool, tmp_path: Path) -> None:
    """R-E29, E-D470: seals typed in "Datos de unidad" go to the Sheet; list and approval are undone."""
    made = _List(db_pool, tmp_path)
    await made.start()
    await made.confirm()
    await approve_bl(db_pool, made.id)

    await _paste(made.chat, made.id, "Precinto línea: HL99999")

    assert made.row("Precinto línea")[1] == "HL99999"
    assert await bl_approved_at(db_pool, made.id) is None
    async with db_pool.connection() as conn:
        assert (await documents.get(conn, made.id)).packing_list_at is None


async def test_correcto_does_not_confirm_data_pasted_since(db_pool: Pool, tmp_path: Path) -> None:
    """R-E13: the unit changed after EM-019, so it is shown again instead of confirmed."""
    chat = exports_chat(db_pool, tmp_path, "telegram")
    operation_id = await _operation(db_pool, chat)
    old = await _paste(chat, operation_id, "Contenedor: ABCU1234567")
    async with db_pool.connection() as conn:  # another person's paste
        await conn.execute("UPDATE exports_units SET container = 'ZZZU7654321'")

    again = _one(await chat.press(old.buttons[0].id), "EM-019")

    assert "ZZZU7654321" in again.text
    assert (await _unit(db_pool, operation_id)).confirmed_at is None
    await chat.press(again.buttons[0].id)
    assert (await _unit(db_pool, operation_id)).confirmed_at is not None


async def test_the_unit_question_ends_in_volver_to_the_card(db_pool: Pool, tmp_path: Path) -> None:
    """R-K46: EM-020 ends in "Volver", which opens the card with the focus closed."""
    chat = exports_chat(db_pool, tmp_path, "telegram")
    operation_id = await _operation(db_pool, chat)

    asked = _one(await chat.press(f"emb_unit_{operation_id}"), "EM-020")

    assert asked.buttons[-1].id == f"emb_back_{operation_id}"
    assert asked.buttons[-1].title == "Volver"
    card = _one(await chat.press(asked.buttons[-1].id), "EM-011")
    assert "COT-2027-001" in card.text
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT count(*) FROM k_focus")
        assert await cur.fetchone() == (0,)
