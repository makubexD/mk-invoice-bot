"""Less than owed: still owed, or closed with a note (R-Q43)."""

from __future__ import annotations

from decimal import Decimal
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

_STATE = "SELECT pay_state, close_note FROM sales_quotes WHERE id = %s"
_BOOK_ROWS = "SELECT count(*) FROM expenses_book_rows"


def _chat(pool: Pool, tmp_path: Path, channel: Channel = "telegram") -> CatalogChat:
    folders = FakeFolders("root")
    folders.add_top_folder("example-operations-folder-id")
    return pay_chat(pool, tmp_path, channel, deps=sales_deps(folders, FakeSheet()))


async def _part_paid(chat: CatalogChat, quote_id: int) -> Replies:
    """600 of 1000 received: the answer VE-061 with its two buttons."""
    shown = await ask_payment(chat, quote_id, "600")
    return await chat.press(next(b.id for b in shown[-1].buttons if b.title == "Confirmar"))


def _button(replies: Replies, title: str) -> str:
    return next(b.id for reply in replies for b in reply.buttons if b.title == title)


@pytest.mark.parametrize("channel", CHANNELS)
async def test_still_owes_changes_nothing(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-Q43: "Sigue debiendo" leaves it owed."""
    quote_id = await add_quote(db_pool, "COT-2027-001")
    chat = _chat(db_pool, tmp_path, channel)
    answered = await _part_paid(chat, quote_id)
    shown = await chat.press(_button(answered, "Sigue debiendo"))
    assert shown[-1].rule_id == "VE-051"
    assert "Registrar pago" in [b.title for b in shown[-1].buttons]
    assert await rows(db_pool, _STATE, (quote_id,)) == [("partial", None)]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_volver_on_the_close_note_shows_the_card_and_keeps_it_open(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-K46: VE-069 carries "Volver"; the card opens, the balance stays open, a later note closes nothing."""
    quote_id = await add_quote(db_pool, "COT-2027-001")
    chat = _chat(db_pool, tmp_path, channel)
    answered = await _part_paid(chat, quote_id)
    asked = await chat.press(_button(answered, "Cerrar con nota"))
    assert asked[-1].rule_id == "VE-069"
    assert [b.title for b in asked[-1].buttons] == ["Volver"]

    card = await chat.press(_button(asked, "Volver"))

    assert card[-1].rule_id == "VE-051"
    assert await rows(db_pool, _STATE, (quote_id,)) == [("partial", None)]
    await chat.send("nota tardía")
    assert await rows(db_pool, _STATE, (quote_id,)) == [("partial", None)]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_close_with_note(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-Q43: the gap and the note are kept, and the book gets no row."""
    quote_id = await add_quote(db_pool, "COT-2027-001")
    chat = _chat(db_pool, tmp_path, channel)
    answered = await _part_paid(chat, quote_id)
    book = await rows(db_pool, _BOOK_ROWS)
    asked = await chat.press(_button(answered, "Cerrar con nota"))
    assert asked[-1].rule_id == "VE-069"
    closed = await chat.send("comisión del banco")
    assert closed[-1].rule_id == "VE-070"
    assert "400" in closed[-1].text
    assert "comisión del banco" in closed[-1].text
    assert await rows(db_pool, _STATE, (quote_id,)) == [("closed", "comisión del banco")]
    assert await rows(db_pool, _BOOK_ROWS) == book
    detail = await rows(db_pool, "SELECT detail FROM k_audit WHERE action = 'close' ORDER BY id DESC")
    assert Decimal(detail[0][0]["gap"]) == Decimal(400)


async def test_second_press_after_closing(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q43: the old button shows the closed card, which offers no payment."""
    quote_id = await add_quote(db_pool, "COT-2027-001")
    chat = _chat(db_pool, tmp_path)
    answered = await _part_paid(chat, quote_id)
    await chat.press(_button(answered, "Cerrar con nota"))
    await chat.send("primera nota")
    again = await chat.press(_button(answered, "Cerrar con nota"))
    assert again[-1].rule_id == "VE-051"
    assert "Cerrada con nota" in again[-1].text
    assert "Registrar pago" not in [b.title for b in again[-1].buttons]
    assert await rows(db_pool, _STATE, (quote_id,)) == [("closed", "primera nota")]


async def test_closed_is_not_receivable(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q43: a closed quotation is not in Por cobrar."""
    quote_id = await add_quote(db_pool, "COT-2027-001", state="accepted")
    chat = _chat(db_pool, tmp_path)
    answered = await _part_paid(chat, quote_id)
    assert "Por cobrar (1)" in [b.title for b in (await chat.send("/ventas"))[-1].buttons]
    await chat.press(_button(answered, "Cerrar con nota"))
    await chat.send("nota")
    assert "Por cobrar (0)" in [b.title for b in (await chat.send("/ventas"))[-1].buttons]
