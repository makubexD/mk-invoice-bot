""" "Anular": each path of a quotation with and without money (R-Q47)."""

from __future__ import annotations

from pathlib import Path

import pytest

from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    CHANNELS,
    CatalogChat,
    Channel,
    Replies,
    clean_catalog_chat,
)
from integration.expenses_fakes import FakeFolders, FakeSheet
from integration.sales_chat import sales_deps
from integration.sales_pay_chat import (  # noqa: F401  clean_payments is autouse once imported
    add_quote,
    ask_payment,
    clean_payments,
    pay_chat,
    rows,
)
from invoicebot.store.db import Pool

pytestmark = pytest.mark.asyncio(loop_scope="session")

_STATE = "SELECT state, cancel_note, cancelled_at IS NOT NULL FROM sales_quotes WHERE id = %s"
_BOOK_ROWS = "SELECT count(*) FROM expenses_book_rows"


def _chat(pool: Pool, tmp_path: Path, channel: Channel = "telegram") -> CatalogChat:
    folders = FakeFolders("root")
    folders.add_top_folder("example-operations-folder-id")
    return pay_chat(pool, tmp_path, channel, deps=sales_deps(folders, FakeSheet()))


def _button(replies: Replies, title: str) -> str:
    return next(b.id for reply in replies for b in reply.buttons if b.title == title)


async def _cancel(chat: CatalogChat, quote_id: int) -> Replies:
    """From the card to the question "Anular" asks."""
    card = await chat.press(f"ven_open_{quote_id}")
    return await chat.press(_button(card, "Anular"))


async def _pay(chat: CatalogChat, quote_id: int) -> None:
    shown = await ask_payment(chat, quote_id, "400")
    await chat.press(_button(shown, "Confirmar"))


@pytest.mark.parametrize("channel", CHANNELS)
@pytest.mark.parametrize(
    ("state", "question", "confirm"), [("draft", "VE-080", "Anular"), ("sent", "VE-081", "Solo anular")]
)
async def test_cancel_without_money(
    db_pool: Pool, tmp_path: Path, channel: Channel, state: str, question: str, confirm: str
) -> None:
    """R-Q47: a draft and a sent one ask their own question, then VE-084."""
    quote_id = await add_quote(db_pool, "COT-2027-001", state=state)
    chat = _chat(db_pool, tmp_path, channel)
    asked = await _cancel(chat, quote_id)
    assert asked[-1].rule_id == question
    assert [b.title for b in asked[-1].buttons] == [confirm, "Volver"]
    done = await chat.press(_button(asked, confirm))
    assert done[-1].rule_id == "VE-084"
    assert await rows(db_pool, _STATE, (quote_id,)) == [("cancelled", None, True)]


@pytest.mark.parametrize("state", ["draft", "sent"])
@pytest.mark.parametrize("choice", ["Devolución", "Queda a favor"])
async def test_cancel_with_money(db_pool: Pool, tmp_path: Path, state: str, choice: str) -> None:
    """R-Q47: the amount and the note stay on the quotation, and the book gets no row."""
    quote_id = await add_quote(db_pool, "COT-2027-001", state=state)
    chat = _chat(db_pool, tmp_path)
    await _pay(chat, quote_id)
    book = await rows(db_pool, _BOOK_ROWS)
    asked = await _cancel(chat, quote_id)
    assert asked[-1].rule_id == "VE-082"
    done = await chat.press(_button(asked, choice))
    assert done[-1].rule_id == "VE-083"
    assert "400" in done[-1].text
    assert choice in done[-1].text
    assert await rows(db_pool, _STATE, (quote_id,)) == [("cancelled", choice, True)]
    assert await rows(db_pool, _BOOK_ROWS) == book


@pytest.mark.parametrize("channel", CHANNELS)
async def test_cancel_with_another_note(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-Q47: "Otro" takes a typed note."""
    quote_id = await add_quote(db_pool, "COT-2027-001")
    chat = _chat(db_pool, tmp_path, channel)
    await _pay(chat, quote_id)
    asked = await _cancel(chat, quote_id)
    assert (await chat.press(_button(asked, "Otro")))[-1].rule_id == "VE-069"
    done = await chat.send("se cambia por otro pedido")
    assert done[-1].rule_id == "VE-083"
    assert await rows(db_pool, _STATE, (quote_id,)) == [("cancelled", "se cambia por otro pedido", True)]


async def test_second_press(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q47: an old button shows the cancelled card, which offers no further action on money."""
    quote_id = await add_quote(db_pool, "COT-2027-001", state="accepted")
    chat = _chat(db_pool, tmp_path)
    await _pay(chat, quote_id)
    asked = await _cancel(chat, quote_id)
    await chat.press(_button(asked, "Devolución"))
    again = await chat.press(_button(asked, "Queda a favor"))
    assert again[-1].rule_id == "VE-051"
    titles = [b.title for b in again[-1].buttons]
    assert "Anular" not in titles
    assert "Registrar pago" not in titles
    assert await rows(db_pool, _STATE, (quote_id,)) == [("cancelled", "Devolución", True)]
    home = await chat.send("/ventas")
    assert "Por cobrar (0)" in [b.title for b in home[-1].buttons]
