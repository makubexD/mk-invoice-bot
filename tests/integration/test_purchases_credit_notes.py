"""R-Q71: "Nota de crédito", filed in the expense and counted as money back, with no book row."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    CHANNELS,
    OWNER,
    SENDER,
    CatalogChat,
    Channel,
    Replies,
    clean_catalog_chat,
)
from integration.catalog_db import COMPANY_RUC
from integration.expenses_fakes import FakeReader
from integration.purchases_chat import (  # noqa: F401  clean_purchases is autouse once imported
    Paying,
    clean_paying,
    clean_purchases,
)
from integration.test_purchases_payments import ordered, pay
from integration.test_purchases_prices import _draft, _rows
from integration.test_purchases_supplier import _press, _ruc, _seed, _titles
from invoicebot.kernel.files import CreditNote, FileText
from invoicebot.kernel.store import grant
from invoicebot.store.db import Pool

pytestmark = [pytest.mark.asyncio(loop_scope="session"), pytest.mark.usefixtures("clean_paying")]

_XML = b"<CreditNote/>"
_OTHER = b"<CreditNote other/>"
_DOLLARS = b"<CreditNote usd/>"
_INVOICE = b"<Invoice/>"
_PDF = ("nota.pdf", "application/pdf", b"%PDF-1.4 note")
_NOTES = "SELECT doc, amount, file_id IS NOT NULL FROM purchases_credit_notes ORDER BY id"
_BACK = "SELECT money_back FROM purchases_requests"
_BOOK = "SELECT count(*) FROM expenses_payments"
_FILED = "SELECT label FROM expenses_documents WHERE kind = 'other' AND label LIKE 'Nota%'"


def _note(issuer: str, currency: str = "PEN") -> FileText:
    note = CreditNote("FC01-7", issuer, Decimal("6.40"), currency)
    return FileText("", kind="nota_credito", credit_note=note)


def _world(pool: Pool, tmp_path: Path) -> Paying:
    invoice = FileText(
        "", doc="F001-123", total=Decimal("23.60"), currency="PEN", issuer=_ruc(1), kind="factura"
    )
    reader = FakeReader(
        {
            _XML: _note(_ruc(1)),
            _OTHER: _note(COMPANY_RUC),
            _DOLLARS: _note(_ruc(1), "USD"),
            _INVOICE: invoice,
        }
    )
    return Paying(pool, tmp_path, reader=reader)


async def _overpaid(chat: CatalogChat, pool: Pool) -> int:
    """30 paid on an order of 23.60: the supplier owes 6.40 back."""
    request = await ordered(chat, pool)
    await pay(chat, request, "30")
    return request


async def _overpaid_to(
    chat: CatalogChat, pool: Pool, supplier: int, product: int, creator: str = OWNER
) -> int:
    """:func:`_overpaid` for a supplier and product that already exist."""
    request = await _draft(pool, creator, supplier, [product], 10)
    asked = await chat.press(f"com_price_{request}")
    await chat.press(_press(asked, "Sin IGV"))
    replies = await chat.send("2")
    offered = await chat.press(_press(replies, "No dice"))
    await chat.press(_press(offered, "Solo pagar"))
    await pay(chat, request, "30")
    return request


async def _send(chat: CatalogChat, request: int, data: bytes) -> Replies:
    await chat.press(f"com_creditnote_{request}")
    return await chat.send_file("nota.xml", "application/xml", data)


@pytest.mark.parametrize("channel", CHANNELS)
async def test_an_xml_note_is_filed_and_lowers_what_comes_back(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-Q71, E-D295: CP-071, then CP-073; money back is kept and no payment row is written."""
    chat = _world(db_pool, tmp_path).chat(channel)
    request = await _overpaid(chat, db_pool)

    asked = await chat.press(f"com_creditnote_{request}")
    saved = await chat.send_file("nota.xml", "application/xml", _XML)

    assert asked[-1].rule_id == "CP-071"
    assert saved[-1].rule_id == "CP-073"
    assert "FC01-7 por S/ 6.40" in saved[-1].text
    assert await _rows(db_pool, _NOTES) == [("FC01-7", Decimal("6.40"), True)]
    assert await _rows(db_pool, _BACK) == [(Decimal("6.40"),)]
    assert await _rows(db_pool, _FILED) == [("Nota de crédito FC01-7",)]
    assert await _rows(db_pool, _BOOK) == [(1,)]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_volver_on_cp_073_opens_the_card(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-K46: CP-073 carries "Volver" that opens the request card."""
    chat = _world(db_pool, tmp_path).chat(channel)
    request = await _overpaid(chat, db_pool)

    saved = await _send(chat, request, _XML)
    back = await chat.press(_press(saved, "Volver"))

    assert saved[-1].rule_id == "CP-073"
    assert back[-1].rule_id == "CP-093"


async def test_a_pdf_note_asks_the_number_and_the_amount(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q71: CP-076 and CP-072, asked again until they read."""
    chat = _world(db_pool, tmp_path).chat()
    request = await _overpaid(chat, db_pool)
    await chat.press(f"com_creditnote_{request}")

    number = await chat.send_file(*_PDF)
    again = await chat.send("no sé")
    amount = await chat.send("fc01-0008")
    bad = await chat.send("nada")
    saved = await chat.send("5")

    assert [number[-1].rule_id, again[-1].rule_id] == ["CP-076", "CP-076"]
    assert [amount[-1].rule_id, bad[-1].rule_id] == ["CP-072", "CP-072"]
    assert saved[-1].rule_id == "CP-073"
    assert await _rows(db_pool, _NOTES) == [("FC01-8", Decimal("5.00"), True)]


@pytest.mark.parametrize("data", [_OTHER, _DOLLARS, _INVOICE], ids=["issuer", "currency", "invoice"])
async def test_another_xml_saves_nothing(db_pool: Pool, tmp_path: Path, data: bytes) -> None:
    """R-Q71, E-D387: only the supplier's note in the request's currency counts."""
    chat = _world(db_pool, tmp_path).chat()
    request = await _overpaid(chat, db_pool)

    refused = await _send(chat, request, data)

    assert refused[-1].rule_id == "CP-214"
    assert await _rows(db_pool, _NOTES) == []


async def test_a_photo_is_no_credit_note(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q71: a PDF or an XML; the question stays open."""
    chat = _world(db_pool, tmp_path).chat()
    request = await _overpaid(chat, db_pool)
    await chat.press(f"com_creditnote_{request}")

    again = await chat.send_file("nota.jpg", "image/jpeg", b"photo")

    assert again[-1].rule_id == "CP-071"
    assert await _rows(db_pool, _NOTES) == []


async def test_the_same_number_is_saved_once(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q71, E-D387: CP-215, and the money is not counted twice."""
    chat = _world(db_pool, tmp_path).chat()
    request = await _overpaid(chat, db_pool)
    await _send(chat, request, _XML)

    twice = await _send(chat, request, _XML)

    assert twice[-1].rule_id == "CP-215"
    assert await _rows(db_pool, _BACK) == [(Decimal("6.40"),)]


async def test_a_number_on_another_request_of_the_supplier_is_refused(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q71, E-D390: CP-537 names the request that holds it; nothing is filed or counted."""
    chat = _world(db_pool, tmp_path).chat()
    first = await _overpaid(chat, db_pool)
    await _send(chat, first, _XML)
    ((supplier,),) = await _rows(db_pool, "SELECT supplier_id FROM purchases_requests")
    ((product,),) = await _rows(db_pool, "SELECT DISTINCT asked_product_id FROM purchases_lines")
    second = await _overpaid_to(chat, db_pool, supplier, product)

    twice = await _send(chat, second, _XML)

    (number,), _ = await _rows(db_pool, "SELECT number FROM purchases_requests ORDER BY id")
    assert twice[-1].rule_id == "CP-537"
    assert number in twice[-1].text
    assert len(await _rows(db_pool, _NOTES)) == 1
    assert len(await _rows(db_pool, _FILED)) == 1


async def test_another_persons_request_is_not_named(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q77, E-D390: CP-537 says "de otra persona" when the holder is not this person's to see."""
    world = _world(db_pool, tmp_path)
    owner = world.chat()
    (alfa,), (product,) = await _seed(db_pool, ["Bebidas Alfa"], ["Gaseosa A 500 ml"])
    first = await _overpaid_to(owner, db_pool, alfa, product)
    await _send(owner, first, _XML)
    daniel = world.chat(sender=SENDER)
    await daniel.ready()
    async with db_pool.connection() as conn:
        await grant(conn, SENDER, "gastos", OWNER, datetime.now(UTC))
    second = await _overpaid_to(daniel, db_pool, alfa, product, SENDER)

    twice = await _send(daniel, second, _XML)

    (number,), _ = await _rows(db_pool, "SELECT number FROM purchases_requests ORDER BY id")
    assert twice[-1].rule_id == "CP-537"
    assert "en la compra de otra persona" in twice[-1].text
    assert number not in twice[-1].text.split("ya está guardada")[1]


async def test_the_same_number_from_another_supplier_is_recorded(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q71, E-D390: each supplier numbers its own notes."""
    chat = _world(db_pool, tmp_path).chat()
    (alfa, beta), (product,) = await _seed(db_pool, ["Bebidas Alfa", "Bebidas Beta"], ["Gaseosa A 500 ml"])
    first = await _overpaid_to(chat, db_pool, alfa, product)
    await _send(chat, first, _XML)
    second = await _overpaid_to(chat, db_pool, beta, product)

    await chat.press(f"com_creditnote_{second}")
    await chat.send_file(*_PDF)
    await chat.send("FC01-7")
    saved = await chat.send("5")

    assert saved[-1].rule_id == "CP-073"
    assert [doc for doc, _, _ in await _rows(db_pool, _NOTES)] == ["FC01-7", "FC01-7"]


async def test_a_note_while_money_is_still_owed_does_not_lower_it(db_pool: Pool, tmp_path: Path) -> None:
    """E-D295: a note counts only while the supplier owes money back."""
    chat = _world(db_pool, tmp_path).chat()
    request = await ordered(chat, db_pool)
    await pay(chat, request, "10")
    await _send(chat, request, _XML)

    card = await chat.press(f"com_card_{request}")

    assert "13.60" in card[-1].text


async def test_the_card_of_an_invoiced_request_offers_it(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q71: no button before the invoice, one after it."""
    chat = _world(db_pool, tmp_path).chat()
    request = await ordered(chat, db_pool)
    await pay(chat, request, "23.60")
    before = await chat.press(f"com_card_{request}")
    await chat.press(f"com_invhave_{request}")
    await chat.send_file("factura.xml", "application/xml", _INVOICE)

    after = await chat.press(f"com_card_{request}")
    asked = await chat.press(_press(after, "Nota de crédito"))

    assert "Nota de crédito" not in _titles(before)
    assert asked[-1].rule_id == "CP-071"


async def test_without_gastos_there_is_no_credit_note(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q77: filing writes an expense, so a ``compras``-only person gets the card."""
    world = _world(db_pool, tmp_path)
    request = await _overpaid(world.chat(), db_pool)
    chat = world.chat(sender="daniel")
    await chat.ready()
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE purchases_requests SET created_by = 'daniel'")
        await conn.execute("DELETE FROM k_grants WHERE profile_id = 'daniel' AND area = 'gastos'")

    card = await chat.press(f"com_creditnote_{request}")

    assert card[-1].rule_id == "CP-093"
