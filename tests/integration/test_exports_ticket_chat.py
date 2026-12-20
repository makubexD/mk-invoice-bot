"""The weighbridge ticket in the chat (R-E21), against real Postgres."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest

from integration.catalog_chat import (
    CatalogChat,
    Replies,
    clean_catalog_chat,  # noqa: F401  autouse once imported
)
from integration.exports_chat import clean_exports  # noqa: F401  autouse once imported
from integration.purchases_chat import clean_purchases  # noqa: F401  autouse once imported
from integration.test_exports_guide import _SEALS, _UNIT, _chat, _one, _operation, _unit
from invoicebot.modules.exports import documents
from invoicebot.store.db import Pool

pytestmark = pytest.mark.asyncio(loop_scope="session")

_PDF = b"%PDF-1.4 guide"
_NOTED = _UNIT | _SEALS | {"tare_kg": "3900"}


async def _upload(chat: CatalogChat, operation_id: int) -> Replies:
    _one(await chat.press(f"emb_ticket_{operation_id}"), "EM-017")
    return await chat.send_file("ticket.pdf", "application/pdf", _PDF)


async def _weight(pool: Pool, operation_id: int) -> Decimal | None:
    async with pool.connection() as conn:
        return (await documents.get(conn, operation_id)).ticket_kg


async def test_a_matching_ticket_is_shown_and_leaves_the_guide_alone(db_pool: Pool, tmp_path: Path) -> None:
    """R-E21: the weight and the checks; the ticket never touches the guide's weight."""
    text = "ABCU1234567 A12345 HL12345 Tara 3,900 Peso Neto 22,100 kg"
    chat = _chat(db_pool, tmp_path, text=text)
    operation_id = await _operation(db_pool, chat, _NOTED)

    shown = _one(await _upload(chat, operation_id), "EM-041")

    assert "22,100 kg" in shown.text
    assert "✓ Tara: 3900" in shown.text
    assert [b.title for b in shown.buttons] == ["Ver packing list", "Corregir", "Volver"]
    assert await _weight(db_pool, operation_id) == Decimal("22100")
    assert (await _unit(db_pool, operation_id)).gross_kg is None


async def test_an_unread_weight_is_asked(db_pool: Pool, tmp_path: Path) -> None:
    """R-E21: EM-040 until a weight is typed."""
    chat = _chat(db_pool, tmp_path, text="Peso Neto 3,900 kg")
    operation_id = await _operation(db_pool, chat, _NOTED)

    _one(await _upload(chat, operation_id), "EM-040")
    assert await _weight(db_pool, operation_id) is None
    _one(await chat.send("mucho"), "EM-040")
    shown = _one(await chat.send("21500"), "EM-041")

    assert "21,500 kg" in shown.text
    assert await _weight(db_pool, operation_id) == Decimal("21500")


@pytest.mark.parametrize(("answer", "seal"), [(0, "A99999"), (1, "A12345")])
async def test_a_different_seal_is_asked(db_pool: Pool, tmp_path: Path, answer: int, seal: str) -> None:
    """R-E21: "El del ticket" takes it, "El anotado" keeps it; the old button then does nothing."""
    chat = _chat(db_pool, tmp_path, text="A99999 HL12345 Peso Neto 22100")
    operation_id = await _operation(db_pool, chat, _NOTED)
    asked = _one(await _upload(chat, operation_id), "EM-042")
    assert "ticket A99999, anotado A12345" in asked.text

    _one(await chat.press(asked.buttons[answer].id), "EM-041")

    assert (await _unit(db_pool, operation_id)).seal_customs == seal
    assert await chat.press(asked.buttons[0].id) == []


async def test_corregir_asks_the_weight_then_the_seals(db_pool: Pool, tmp_path: Path) -> None:
    """R-E21: a third seal typed is stored."""
    chat = _chat(db_pool, tmp_path, text="Peso Neto 22100")
    operation_id = await _operation(db_pool, chat, _NOTED)
    shown = _one(await _upload(chat, operation_id), "EM-041")

    _one(await chat.press(shown.buttons[1].id), "EM-040")
    _one(await chat.send("22000"), "EM-022")
    _one(await chat.send("solo-uno"), "EM-066")
    _one(await chat.send("B11111 HL22222 C33333"), "EM-041")

    noted = await _unit(db_pool, operation_id)
    assert (noted.seal_customs, noted.seal_line, noted.seal_extra) == ("B11111", "HL22222", "C33333")
    assert await _weight(db_pool, operation_id) == Decimal("22000")


async def test_a_second_tap_does_not_answer_the_next_seal(db_pool: Pool, tmp_path: Path) -> None:
    """R-E21: with both seals different, the first question's button answers the first only."""
    chat = _chat(db_pool, tmp_path, text="A99999 HL99999 Peso Neto 22100")
    operation_id = await _operation(db_pool, chat, _NOTED)
    first = _one(await _upload(chat, operation_id), "EM-042")
    _one(await chat.press(first.buttons[0].id), "EM-042")

    assert await chat.press(first.buttons[0].id) == []

    noted = await _unit(db_pool, operation_id)
    assert (noted.seal_customs, noted.seal_line) == ("A99999", "HL12345")


async def test_an_unread_weight_ask_ends_in_volver_to_the_card(db_pool: Pool, tmp_path: Path) -> None:
    """R-K46: EM-040 ends in "Volver", which opens the card with the focus closed."""
    chat = _chat(db_pool, tmp_path, text="Peso Neto 3,900 kg")
    operation_id = await _operation(db_pool, chat, _NOTED)

    asked = _one(await _upload(chat, operation_id), "EM-040")

    assert asked.buttons[-1].id == f"emb_back_{operation_id}"
    assert asked.buttons[-1].title == "Volver"
    card = _one(await chat.press(asked.buttons[-1].id), "EM-011")
    assert "COT-2027-001" in card.text
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT count(*) FROM k_focus")
        assert await cur.fetchone() == (0,)
