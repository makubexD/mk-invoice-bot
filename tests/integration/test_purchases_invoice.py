"""R-Q67, R-Q68: the supplier's invoice, by a file or SUNAT, its check and the merma."""

from __future__ import annotations

import asyncio
from dataclasses import replace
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
from integration.catalog_db import COMPANY_RUC
from integration.expenses_fakes import FakeReader
from integration.purchases_chat import (  # noqa: F401  clean_purchases is autouse once imported
    Paying,
    clean_paying,
    clean_purchases,
)
from integration.test_purchases_payments import ordered, pay
from integration.test_purchases_prices import _rows
from integration.test_purchases_supplier import _press, _ruc, _titles
from invoicebot.kernel.files import FileText, InvoiceLine
from invoicebot.store.db import Pool
from invoicebot.sunat.fake import FakeSunat
from invoicebot.sunat.port import DocKey, Fetched, SunatUnavailable

pytestmark = [pytest.mark.asyncio(loop_scope="session"), pytest.mark.usefixtures("clean_paying")]

_XML = b"<Invoice/>"
_SHORT = b"<Invoice short/>"
_OTHER = b"<Invoice other/>"
_STORED = "SELECT invoice_doc, invoice_total FROM purchases_requests"
_MERMA = "SELECT product_id IS NOT NULL, bought, invoiced, note, created_by FROM purchases_merma"


def _read(quantity: int, total: str, issuer: str | None = None) -> FileText:
    line = InvoiceLine("Gaseosa A 500 ml", Decimal(quantity), None)
    return FileText(
        "",
        doc="F001-123",
        total=Decimal(total),
        currency="PEN",
        issuer=issuer or _ruc(1),
        kind="factura",
        lines=(line,),
    )


def _world(pool: Pool, tmp_path: Path, **extra: object) -> Paying:
    reader = FakeReader(
        {_XML: _read(10, "23.60"), _SHORT: _read(8, "18.88"), _OTHER: _read(10, "23.60", COMPANY_RUC)}
    )
    return Paying(pool, tmp_path, reader=reader, **extra)  # type: ignore[arg-type]  # a dataclass field


async def _attach(chat: CatalogChat, request: int, data: bytes) -> Replies:
    await chat.press(f"com_invhave_{request}")
    return await chat.send_file("factura.xml", "application/xml", data)


@pytest.mark.parametrize("channel", CHANNELS)
async def test_an_agreeing_xml_is_filed_in_the_expense(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-Q67: the XML is filed in the expense the payment opened and no longer says pending."""
    chat = _world(db_pool, tmp_path).chat(channel)
    request = await ordered(chat, db_pool)
    await pay(chat, request, "23.60")

    replies = await _attach(chat, request, _XML)

    assert [sent.rule_id for sent in replies] == ["CP-060"]
    assert await _rows(db_pool, _STORED) == [("F001-123", Decimal("23.60"))]
    assert await _rows(db_pool, "SELECT invoice_state, count(*) FROM expenses_expenses GROUP BY 1") == [
        ("filed", 1)
    ]


async def test_a_short_invoice_before_any_payment_offers_the_merma_once(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-Q68: a quantity short shows CP-061; "Registrar merma" writes it once, with who."""
    chat = _world(db_pool, tmp_path).chat()
    request = await ordered(chat, db_pool)

    replies = await _attach(chat, request, _SHORT)
    await chat.press(_press(replies, "Registrar merma"))
    registered = await chat.send("-")
    again = await chat.press(f"com_merma_{request}")

    assert "10 → 8" in replies[-1].text
    assert registered[-1].rule_id == "CP-066"
    assert again[-1].rule_id == "CP-093"
    assert await _rows(db_pool, _MERMA) == [(True, Decimal(10), Decimal(8), None, "o")]
    assert await _rows(db_pool, "SELECT count(*) FROM expenses_payments") == [(0,)]


async def test_another_issuers_xml_is_refused_and_a_second_invoice_is_not_filed(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-Q67: only the supplier's factura is filed, and only once."""
    chat = _world(db_pool, tmp_path).chat()
    request = await ordered(chat, db_pool)

    refused = await _attach(chat, request, _OTHER)
    await chat.send_file("factura.xml", "application/xml", _XML)
    again = await chat.press(f"com_invhave_{request}")

    assert refused[-1].rule_id == "CP-178"
    assert again[-1].rule_id == "CP-179"
    assert len(await _rows(db_pool, "SELECT 1 FROM expenses_documents WHERE kind = 'invoice'")) == 1


async def test_a_pdf_asks_its_number_and_total(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q67: a PDF gives neither, so both are typed."""
    chat = _world(db_pool, tmp_path).chat()
    request = await ordered(chat, db_pool)
    await chat.press(f"com_invhave_{request}")
    await chat.send_file("factura.pdf", "application/pdf", b"%PDF")
    bad = await chat.send("ciento")
    await chat.send("f001-000123")

    replies = await chat.send("20")

    assert bad[-1].rule_id == "CP-076"
    assert replies[-1].rule_id == "CP-061"
    assert await _rows(db_pool, _STORED) == [("F001-123", Decimal("20.00"))]


@pytest.mark.parametrize(
    ("failure", "text"),
    [(None, "CP-060"), ("missing", "CP-077"), ("down", "CP-078")],
)
async def test_buscar_en_sunat(db_pool: Pool, tmp_path: Path, failure: str | None, text: str) -> None:
    """R-Q67: SUNAT gives the pair, has no such number, or cannot be asked."""
    key = f"{_ruc(1)}-01-F001-123"
    documents = {} if failure == "missing" else {key: {"pdf": b"%PDF", "xml": _XML}}
    sunat = FakeSunat({}, documents)
    if failure == "down":
        sunat.fail(key, SunatUnavailable())
    chat = _world(db_pool, tmp_path, sunat=sunat).chat()
    request = await ordered(chat, db_pool)
    await chat.press(f"com_invsunat_{request}")

    replies = await chat.send("F001-123")

    assert [sent.rule_id for sent in replies] == [text]
    filed = await _rows(db_pool, "SELECT file_name FROM expenses_documents WHERE kind = 'invoice'")
    assert [name.endswith(".pdf") for (name,) in filed] == ([True] if failure is None else [])


async def test_a_search_made_while_both_slots_are_busy_waits_and_is_filed(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-Q67: a paid SUNAT pair is never dropped because other files are being worked on."""
    sunat = FakeSunat({}, {f"{_ruc(1)}-01-F001-123": {"pdf": b"%PDF", "xml": _XML}})
    chat = _world(db_pool, tmp_path, sunat=sunat).chat()
    request = await ordered(chat, db_pool)
    await chat.press(f"com_invsunat_{request}")

    async with chat.slots.hold(), chat.slots.hold():
        sending = asyncio.create_task(chat.send("F001-123"))
        done, _ = await asyncio.wait({sending}, timeout=1)
        assert not done
    replies = await sending

    assert [sent.rule_id for sent in replies] == ["CP-060"]
    assert [call for call, _ in sunat.calls] == ["fetch"]
    assert len(await _rows(db_pool, "SELECT 1 FROM expenses_documents WHERE kind = 'invoice'")) == 1


async def test_a_file_or_total_sent_while_both_slots_are_busy_can_be_sent_again(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-Q67: the invoice question stays open, and no reply blames the file."""
    chat = _world(db_pool, tmp_path).chat()
    request = await ordered(chat, db_pool)
    await chat.press(f"com_invhave_{request}")

    async with chat.slots.hold(), chat.slots.hold():
        no_file = await chat.send_file("factura.pdf", "application/pdf", b"%PDF")
    await chat.send_file("factura.pdf", "application/pdf", b"%PDF")
    await chat.send("F001-123")
    async with chat.slots.hold(), chat.slots.hold():
        no_total = await chat.send("23.60")
    filed = await chat.send("23.60")

    assert [sent.rule_id for sent in no_file] == ["CP-174"]
    assert [sent.rule_id for sent in no_total] == ["CP-180"]
    assert filed[-1].rule_id == "CP-060"


async def test_a_search_that_drive_cannot_take_says_so(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q67: with Drive down nothing is filed and CP-181 asks to search again."""
    sunat = FakeSunat({}, {f"{_ruc(1)}-01-F001-123": {"pdf": b"%PDF", "xml": _XML}})
    world = _world(db_pool, tmp_path, sunat=sunat)
    chat = world.chat()
    request = await ordered(chat, db_pool)
    await chat.press(f"com_invsunat_{request}")
    world.folders.fail("child")

    replies = await chat.send("F001-123")

    assert [sent.rule_id for sent in replies] == ["CP-181"]
    assert await _rows(db_pool, "SELECT 1 FROM expenses_documents") == []


async def test_without_gastos_nothing_is_filed(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q77: filing writes an expense, so a ``compras``-only person gets the card."""
    world = _world(db_pool, tmp_path)
    request = await ordered(world.chat(), db_pool)
    chat = world.chat(sender="daniel")
    await chat.ready()
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE purchases_requests SET created_by = 'daniel'")
        await conn.execute("DELETE FROM k_grants WHERE profile_id = 'daniel' AND area = 'gastos'")

    replies = await chat.press(f"com_invhave_{request}")

    assert replies[-1].rule_id == "CP-093"
    assert "Ver gasto" not in _titles(replies)


@pytest.mark.parametrize("press", ["com_pay", "com_invhave"])
async def test_an_expense_of_someone_else_is_said_before_any_question(
    db_pool: Pool, tmp_path: Path, press: str
) -> None:
    """R-Q65: the buyer who may not change the expense is told at once, not after the proof."""
    world = _world(db_pool, tmp_path)
    owner = world.chat()
    request = await ordered(owner, db_pool)
    await pay(owner, request, "10")
    chat = world.chat(sender="daniel")
    await chat.ready()
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE purchases_requests SET created_by = 'daniel'")
        await conn.execute(
            "INSERT INTO k_grants (profile_id, area, granted_by, granted_at)"
            " VALUES ('daniel', 'gastos', 'o', now()) ON CONFLICT DO NOTHING"
        )

    replies = await chat.press(f"{press}_{request}")

    assert [sent.rule_id for sent in replies] == ["CP-173"]


async def test_an_invoice_in_another_currency_is_said_with_both_amounts(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-Q68: soles quoted and dollars invoiced are never subtracted from each other."""
    world = _world(db_pool, tmp_path)
    world.reader = FakeReader({_XML: replace(_read(10, "6.40"), currency="USD")})
    chat = world.chat()
    request = await ordered(chat, db_pool)

    replies = await _attach(chat, request, _XML)
    await chat.press(_press(replies, "Registrar merma"))
    await chat.send("-")

    assert "S/ 23.60 → USD 6.40" in replies[-1].text
    assert await _rows(db_pool, "SELECT note FROM purchases_merma") == [("USD",)]


class _SlowSunat(FakeSunat):
    """SUNAT that answers only after ``change`` has run, as a slow search leaves time for."""

    def __init__(self, pool: Pool, documents: dict[str, dict[str, bytes]]) -> None:
        super().__init__({}, documents)
        self.pool, self.change = pool, ""

    async def fetch_document(self, key: DocKey, kinds: frozenset[str]) -> Fetched:
        async with self.pool.connection() as conn:
            await conn.execute(self.change)
        return await super().fetch_document(key, kinds)


@pytest.mark.parametrize(
    "change",
    [
        "SELECT 1",
        "UPDATE purchases_requests SET created_by = 'nadie'",
        "UPDATE purchases_requests SET state = 'cancelled'",
        "DELETE FROM k_grants WHERE profile_id = 'daniel' AND area = 'gastos'",
    ],
    ids=["unchanged", "no longer seen", "no longer accepted", "no longer may pay"],
)
async def test_a_search_files_only_if_the_rights_still_hold_when_sunat_answers(
    db_pool: Pool, tmp_path: Path, change: str
) -> None:
    """R-Q77: rights and state are checked again when SUNAT has answered."""
    key = f"{_ruc(1)}-01-F001-123"
    sunat = _SlowSunat(db_pool, {key: {"pdf": b"%PDF", "xml": _XML}})
    world = _world(db_pool, tmp_path, sunat=sunat)
    request = await ordered(world.chat(), db_pool)
    chat = world.chat(sender="daniel")
    await chat.ready()
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE purchases_requests SET created_by = 'daniel'")
        await conn.execute(
            "INSERT INTO k_grants (profile_id, area, granted_by) VALUES ('daniel', 'gastos', 'o')"
            " ON CONFLICT DO NOTHING"
        )
    await chat.press(f"com_invsunat_{request}")
    sunat.change = change

    replies = await chat.send("F001-123")

    kept = change == "SELECT 1"
    assert [sent.rule_id for sent in replies] == (["CP-060"] if kept else [])
    assert len(await _rows(db_pool, "SELECT 1 FROM expenses_documents")) == (1 if kept else 0)


async def test_the_folder_of_an_expense_the_buyer_cannot_see_is_not_linked(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-Q77: seeing the request does not give the Drive folder of someone else's expense."""
    world = _world(db_pool, tmp_path)
    owner = world.chat()
    request = await ordered(owner, db_pool)
    await pay(owner, request, "10")
    seen = await owner.press(f"com_docs_{request}")
    chat = world.chat(sender="daniel")
    await chat.ready()
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE purchases_requests SET created_by = 'daniel'")
        await conn.execute(
            "INSERT INTO k_grants (profile_id, area, granted_by) VALUES ('daniel', 'gastos', 'o')"
            " ON CONFLICT DO NOTHING"
        )

    replies = await chat.press(f"com_docs_{request}")

    assert [sent.rule_id for sent in seen] == ["CP-067"]
    assert any("Bebidas Alfa" in sent.text for sent in replies)  # the request's own card
    assert "CP-067" not in [sent.rule_id for sent in replies]
