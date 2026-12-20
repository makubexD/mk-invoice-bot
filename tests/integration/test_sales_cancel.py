""" "Anular": each path of a quotation with and without money (R-Q47)."""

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
from integration.purchases_chat import (  # noqa: F401  clean_purchases is autouse once imported
    clean_purchases,
    purchases_chat,
    revoke,
)
from integration.sales_chat import sales_deps
from integration.sales_pay_chat import (  # noqa: F401  clean_payments is autouse once imported
    add_quote,
    ask_payment,
    clean_payments,
    pay_chat,
    rows,
)
from integration.test_catalog_api import NOW
from integration.test_purchases_supplier import _seed
from invoicebot.kernel.store import grant
from invoicebot.modules.purchases import records
from invoicebot.modules.purchases.audit import By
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
    note = {"Devolución": "devolución al cliente", "Queda a favor": "queda a favor del cliente"}[choice]
    assert note in done[-1].text
    assert await rows(db_pool, _STATE, (quote_id,)) == [("cancelled", note, True)]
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


async def test_volver_on_the_money_question_shows_the_card_and_cancels_nothing(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-K46: VE-082 carries "Volver"; the card opens, the quotation stays and a note cancels nothing."""
    quote_id = await add_quote(db_pool, "COT-2027-001")
    chat = _chat(db_pool, tmp_path)
    await _pay(chat, quote_id)
    asked = await _cancel(chat, quote_id)
    assert [b.title for b in asked[-1].buttons] == ["Devolución", "Queda a favor", "Otro", "Volver"]

    card = await chat.press(_button(asked, "Volver"))

    assert card[-1].rule_id == "VE-051"
    await chat.send("se cambia por otro pedido")
    assert await rows(db_pool, _STATE, (quote_id,)) == [("sent", None, False)]


async def test_volver_on_the_cancel_note_shows_the_card_and_cancels_nothing(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-K46: VE-069 carries "Volver"; the card opens, the quotation stays and a note cancels nothing."""
    quote_id = await add_quote(db_pool, "COT-2027-001")
    chat = _chat(db_pool, tmp_path)
    await _pay(chat, quote_id)
    asked = await _cancel(chat, quote_id)
    note = await chat.press(_button(asked, "Otro"))
    assert note[-1].rule_id == "VE-069"
    assert [b.title for b in note[-1].buttons] == ["Volver"]

    card = await chat.press(_button(note, "Volver"))

    assert card[-1].rule_id == "VE-051"
    await chat.send("se cambia por otro pedido")
    assert await rows(db_pool, _STATE, (quote_id,)) == [("sent", None, False)]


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
    assert await rows(db_pool, _STATE, (quote_id,)) == [("cancelled", "devolución al cliente", True)]
    home = await chat.send("/ventas")
    assert "Por cobrar (0)" in [b.title for b in home[-1].buttons]


_REQUESTS = "SELECT state FROM purchases_requests ORDER BY id"


async def _bought(pool: Pool, number: str, by: str, count: int = 1) -> list[int]:
    """``count`` draft purchases of the sale ``number``, one a supplier."""
    suppliers, (product,) = await _seed(pool, [f"Proveedor {i:02}" for i in range(count)], ["Gaseosa A"])
    line = records.Line(product, product, Decimal(10), "caja")
    made = []
    async with pool.connection() as conn:
        for supplier in suppliers:
            new = records.NewRequest(supplier, "PEN", (line,))
            made.append((await records.create_request(conn, By(by, NOW), new, number)).id)
    return made


async def _cancel_sale(chat: CatalogChat, quote_id: int) -> Replies:
    asked = await _cancel(chat, quote_id)
    return await chat.press(_button(asked, "Solo anular"))


@pytest.mark.parametrize("channel", CHANNELS)
async def test_the_open_purchases_are_offered_and_only_the_picked_one_is_cancelled(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-Q47, E-D156: VE-085 lists them; a pick asks the questions of purchases."""
    chat = purchases_chat(db_pool, tmp_path, channel)
    me = await chat.ready()
    quote = await add_quote(db_pool, "COT-2027-001")
    await _bought(db_pool, "COT-2027-001", me, 2)

    done = await _cancel_sale(chat, quote)

    assert [r.rule_id for r in done] == ["VE-084", "VE-085"]
    assert [b.title for b in done[-1].buttons] == ["Anular Proveedor 00", "Anular Proveedor 01", "Dejarlas"]
    assert await rows(db_pool, _REQUESTS) == [("draft",), ("draft",)]
    asked = await chat.press(_button(done, "Anular Proveedor 01"))
    assert asked[-1].rule_id == "CP-080"
    await chat.press(_button(asked, "Solo anular"))
    assert await rows(db_pool, _REQUESTS) == [("draft",), ("cancelled",)]


async def test_money_received_still_offers_the_purchases(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q47: VE-083 is followed by VE-085 too; "Dejarlas" leaves them."""
    chat = purchases_chat(db_pool, tmp_path, "telegram")
    me = await chat.ready()
    quote = await add_quote(db_pool, "COT-2027-001")
    await _bought(db_pool, "COT-2027-001", me)
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE sales_quotes SET favor_amount = 5 WHERE id = %s", (quote,))
    asked = await _cancel(chat, quote)

    done = await chat.press(_button(asked, "Devolución"))

    assert [r.rule_id for r in done] == ["VE-083", "VE-085"]
    await chat.press(_button(done, "Dejarlas"))
    assert await rows(db_pool, _REQUESTS) == [("draft",)]


async def test_more_than_nine_purchases_are_paged(db_pool: Pool, tmp_path: Path) -> None:
    """R-K45, R-Q47, R-Q19: eight rows and "Más" on page 1; page 2 has "Volver" to it."""
    chat = purchases_chat(db_pool, tmp_path, "whatsapp")
    me = await chat.ready()
    quote = await add_quote(db_pool, "COT-2027-001")
    await _bought(db_pool, "COT-2027-001", me, 11)

    done = await _cancel_sale(chat, quote)
    rest = await chat.press(_button(done, "Más"))
    back = await chat.press(_button(rest, "Volver"))

    assert len(done[-1].buttons) <= 10
    assert len(done[-1].buttons) == 10
    assert len(rest[-1].buttons) <= 10
    assert [b.title for b in rest[-1].buttons] == [
        "Anular Proveedor 08",
        "Anular Proveedor 09",
        "Anular Proveedor 10",
        "Volver",
        "Dejarlas",
    ]
    assert [b.id for b in back[-1].buttons] == [b.id for b in done[-1].buttons]


async def test_a_later_page_with_volver_and_mas_fits_ten_rows(db_pool: Pool, tmp_path: Path) -> None:
    """R-K45: page 2 shows one purchase fewer for "Volver"; every page has at most 10 rows."""
    chat = purchases_chat(db_pool, tmp_path, "telegram")
    me = await chat.ready()
    quote = await add_quote(db_pool, "COT-2027-001")
    await _bought(db_pool, "COT-2027-001", me, 18)

    first = await _cancel_sale(chat, quote)
    second = await chat.press(_button(first, "Más"))
    third = await chat.press(_button(second, "Más"))
    back = await chat.press(_button(third, "Volver"))

    assert len(first[-1].buttons) <= 10
    assert len(second[-1].buttons) <= 10
    assert len(third[-1].buttons) <= 10
    assert [b.title for b in second[-1].buttons] == [
        *(f"Anular Proveedor {n:02d}" for n in range(8, 15)),
        "Más",
        "Volver",
        "Dejarlas",
    ]
    assert [b.title for b in third[-1].buttons] == [
        "Anular Proveedor 15",
        "Anular Proveedor 16",
        "Anular Proveedor 17",
        "Volver",
        "Dejarlas",
    ]
    assert [b.id for b in back[-1].buttons] == [b.id for b in first[-1].buttons]


async def test_a_seller_who_does_not_buy_is_told(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q47, R-Q77: no rows without ``compras``, and VE-097 says there are purchases."""
    chat = purchases_chat(db_pool, tmp_path, "telegram", sender="daniel")
    me = await chat.ready()
    await revoke(db_pool, me)
    async with db_pool.connection() as conn:
        await grant(conn, me, "ventas", me, NOW)
    quote = await add_quote(db_pool, "COT-2027-001", by=me)
    await _bought(db_pool, "COT-2027-001", me)

    done = await _cancel_sale(chat, quote)

    assert [r.rule_id for r in done] == ["VE-084", "VE-097"]
    assert done[-1].buttons == ()
    assert await rows(db_pool, _REQUESTS) == [("draft",)]


async def test_a_stale_pedir_a_proveedor_shows_the_card(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q52: the press on a quotation that is no longer a draft answers with it."""
    chat = purchases_chat(db_pool, tmp_path, "telegram")
    await chat.ready()
    quote = await add_quote(db_pool, "COT-2027-001", state="cancelled")

    replies = await chat.press(f"ven_buy_{quote}")

    assert replies[-1].rule_id == "VE-051"
    assert await rows(db_pool, _REQUESTS) == []


async def test_a_closed_or_anothers_purchase_gets_no_row(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q47, R-Q77: a rejected one is not counted; another buyer's is counted, not offered."""
    chat = purchases_chat(db_pool, tmp_path, "telegram", sender="daniel")
    me = await chat.ready()
    await revoke(db_pool, me)
    async with db_pool.connection() as conn:
        for area in ("ventas", "compras"):
            await grant(conn, me, area, me, NOW)
    quote = await add_quote(db_pool, "COT-2027-001", by=me)
    mine, rejected, theirs = await _bought(db_pool, "COT-2027-001", me, 3)
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE purchases_requests SET state = 'rejected' WHERE id = %s", (rejected,))
        await conn.execute("UPDATE purchases_requests SET created_by = 'ana' WHERE id = %s", (theirs,))

    done = await _cancel_sale(chat, quote)

    assert [r.rule_id for r in done] == ["VE-084", "VE-099", "VE-085"]
    assert "otras compras abiertas (1)" in done[1].text
    assert "que puedes anular: 1." in done[-1].text
    assert [b.id for b in done[-1].buttons] == [f"com_cancel_{mine}", f"ven_open_{quote}"]

    # "Volver" opens the first page again without repeating VE-099.
    back = await chat.press(f"ven_cbuys_{quote}_0")
    assert [r.rule_id for r in back] == ["VE-085"]
