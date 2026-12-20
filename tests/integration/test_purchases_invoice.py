"""R-Q67, R-Q68: the supplier's invoice, by a file or SUNAT, its check and the merma."""

from __future__ import annotations

from dataclasses import replace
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
from integration.catalog_db import COMPANY_RUC
from integration.expenses_fakes import FakeReader
from integration.purchases_chat import (  # noqa: F401  clean_purchases is autouse once imported
    Paying,
    clean_paying,
    clean_purchases,
    mail_tick,
)
from integration.test_purchases_payments import ordered, pay
from integration.test_purchases_prices import _draft, _rows
from integration.test_purchases_supplier import _press, _ruc, _seed, _titles
from invoicebot.kernel.files import FileText, InvoiceLine, MediaFile
from invoicebot.kernel.storage import StorageUnavailable
from invoicebot.modules.purchases import invoice
from invoicebot.store.db import Pool
from invoicebot.sunat.fake import FakeSunat
from invoicebot.sunat.port import (
    DocKey,
    Fetched,
    SunatDownloadsOff,
    SunatNotDownloadable,
    SunatPortError,
    SunatUnavailable,
)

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
    # R-Q4: the admin, though they did it themselves; the buttons stay last.
    assert [reply.rule_id for reply in replies[-2:]] == ["CP-088", "CP-061"]
    assert registered[-1].rule_id == "CP-066"
    assert again[-1].rule_id == "CP-093"
    assert await _rows(db_pool, _MERMA) == [(True, Decimal(10), Decimal(8), None, "o")]
    assert await _rows(db_pool, "SELECT count(*) FROM expenses_payments") == [(0,)]


async def test_a_merma_note_after_the_difference_is_settled_shows_the_card(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-Q68: nothing left to register writes no row and still answers, with the card (CP-093)."""
    chat = _world(db_pool, tmp_path).chat()
    request = await ordered(chat, db_pool)
    replies = await _attach(chat, request, _SHORT)
    await chat.press(_press(replies, "Registrar merma"))
    async with db_pool.connection() as conn:
        await conn.execute(
            "UPDATE purchases_requests SET invoice_total = 23.60,"
            " invoice_lines = jsonb_set(invoice_lines, '{lines,0,quantity}', '\"10\"')"
        )

    answered = await chat.send("-")

    assert answered[-1].rule_id == "CP-093"
    assert await _rows(db_pool, _MERMA) == []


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
    await chat.send_file("factura.pdf", "application/pdf", b"%PDF-1.4")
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


@pytest.mark.parametrize(
    ("error", "text"),
    [
        (SunatDownloadsOff("no Perunio key"), "CP-216"),
        (SunatNotDownloadable("guia"), "CP-077"),
        (SunatUnavailable(), "CP-078"),
    ],
)
async def test_a_failed_search_leaves_the_file_to_be_sent_by_hand(
    db_pool: Pool, tmp_path: Path, error: SunatPortError, text: str
) -> None:
    """R-Q67, E-D661: the failure offers "Ya la tengo", and that files what the person sends."""
    sunat = FakeSunat({}, {})
    sunat.fail(f"{_ruc(1)}-01-F001-123", error)
    chat = _world(db_pool, tmp_path, sunat=sunat).chat()
    request = await ordered(chat, db_pool)
    await chat.press(f"com_invsunat_{request}")

    [failed] = await chat.send("F001-123")
    asked = await chat.press(f"com_invhave_{request}")

    expected = [f"com_invhave_{request}"]
    if text in ("CP-077", "CP-216"):
        expected.append(f"com_card_{request}")
    assert failed.rule_id == text
    assert [button.id for button in failed.buttons] == expected
    assert [sent.rule_id for sent in asked] == ["CP-075"]


async def test_a_fetched_pair_that_cannot_be_read_leaves_the_file_to_be_sent_by_hand(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-Q67, E-D661: CP-077 for an unusable XML offers "Ya la tengo" too."""
    sunat = FakeSunat({}, {f"{_ruc(1)}-01-F001-123": {"pdf": b"%PDF", "xml": b"<nada/>"}})
    chat = _world(db_pool, tmp_path, sunat=sunat).chat()
    request = await ordered(chat, db_pool)
    await chat.press(f"com_invsunat_{request}")

    [failed] = await chat.send("F001-123")

    assert failed.rule_id == "CP-077"
    assert [button.id for button in failed.buttons] == [f"com_invhave_{request}", f"com_card_{request}"]


async def test_a_search_made_while_both_slots_are_busy_is_filed(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q67: a paid SUNAT pair is never dropped because other files are being worked on."""
    sunat = FakeSunat({}, {f"{_ruc(1)}-01-F001-123": {"pdf": b"%PDF", "xml": _XML}})
    chat = _world(db_pool, tmp_path, sunat=sunat).chat()
    request = await ordered(chat, db_pool)
    await chat.press(f"com_invsunat_{request}")

    async with chat.slots.hold(), chat.slots.hold():
        replies = await chat.send("F001-123")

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
        no_file = await chat.send_file("factura.pdf", "application/pdf", b"%PDF-1.4")
    await chat.send_file("factura.pdf", "application/pdf", b"%PDF-1.4")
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


async def test_a_fetched_pair_survives_a_failed_filing(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q67: the next search files the pair already paid for, without asking SUNAT again."""
    sunat = FakeSunat({}, {f"{_ruc(1)}-01-F001-123": {"pdf": b"%PDF", "xml": _XML}})
    world = _world(db_pool, tmp_path, sunat=sunat)
    chat = world.chat()
    request = await ordered(chat, db_pool)
    await chat.press(f"com_invsunat_{request}")
    world.folders.fail("child")
    await chat.send("F001-123")

    await chat.press(f"com_invsunat_{request}")
    replies = await chat.send("F001-123")

    assert [sent.rule_id for sent in replies] == ["CP-060"]
    assert [call for call, _ in sunat.calls] == ["fetch"]
    assert await _rows(db_pool, "SELECT 1 FROM purchases_fetched") == []


async def test_a_fetched_pair_is_dropped_when_the_filing_is_refused_for_good(
    db_pool: Pool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-Q67: a search that meets an invoice filed meanwhile (CP-179) does not keep its pair."""

    async def refuse(*_args: object) -> None:
        raise invoice.AlreadyFiled("1")

    monkeypatch.setattr(invoice, "file", refuse)
    sunat = FakeSunat({}, {f"{_ruc(1)}-01-F001-123": {"pdf": b"%PDF", "xml": _XML}})
    chat = _world(db_pool, tmp_path, sunat=sunat).chat()
    request = await ordered(chat, db_pool)
    await chat.press(f"com_invsunat_{request}")

    replies = await chat.send("F001-123")

    assert [sent.rule_id for sent in replies] == ["CP-179"]
    assert await _rows(db_pool, "SELECT 1 FROM purchases_fetched") == []


async def test_a_fetched_pair_nobody_can_read_is_not_kept(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q67: an unreadable XML is dropped, so the next search asks SUNAT again."""
    sunat = FakeSunat({}, {f"{_ruc(1)}-01-F001-123": {"pdf": b"%PDF", "xml": b"<no"}})
    chat = _world(db_pool, tmp_path, sunat=sunat).chat()
    request = await ordered(chat, db_pool)
    for _ in range(2):
        await chat.press(f"com_invsunat_{request}")
        await chat.send("F001-123")

    assert [call for call, _ in sunat.calls] == ["fetch", "fetch"]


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


async def test_the_card_hides_pay_for_a_buyer_who_may_not_change_the_expense(
    db_pool: Pool, tmp_path: Path
) -> None:
    """E-D301: the card of an expense this buyer may not change offers no "Pagar"; the owner's still does."""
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

    refused = await chat.press(f"com_card_{request}")
    allowed = await owner.press(f"com_card_{request}")

    assert refused[-1].rule_id == "CP-093"
    assert "Pagar" not in _titles(refused)
    assert "Pagar" in _titles(allowed)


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
    """R-Q77: rights and state are checked again when SUNAT has answered; a cancelled one says so."""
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
    said = {"SELECT 1": ["CP-060"], "UPDATE purchases_requests SET state = 'cancelled'": ["CP-188"]}
    assert [sent.rule_id for sent in replies] == said.get(change, [])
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


_PDF = b"%PDF-1.7 factura"


async def _mailed(world: Paying, chat: CatalogChat, name: str, data: bytes) -> str:
    """A sent and ordered request, the supplier's mail with one file, and its "Es la factura"."""
    (supplier,), (product,) = await _seed(world.pool, ["Bebidas Alfa"], ["Gaseosa A 500 ml"])
    request = await _draft(world.pool, OWNER, supplier, [product], 10)
    async with world.pool.connection() as conn:
        await conn.execute("UPDATE catalog_parties SET quote_email = 'ventas@example.com'")
    await chat.press(f"com_send_{request}")
    await mail_tick(chat)
    asked = await chat.press(f"com_price_{request}")
    await chat.press(_press(asked, "Sin IGV"))
    replies = await chat.send("2")
    offered = await chat.press(_press(replies, "No dice"))
    await chat.press(_press(offered, "Solo pagar"))
    thread = next(m.thread_id for m in world.mail.messages.values() if m.sent)
    reply = world.mail.add(thread, sender="ventas@example.com", attachment_names=(name,), verified=True)
    world.mail.files[reply.id] = (MediaFile(data, "application/octet-stream", name),)
    await mail_tick(chat)
    told = await _rows(
        world.pool,
        "SELECT payload_json->'buttons'->0->>'id' FROM outbox WHERE payload_json->>'rule_id' = 'CP-019'",
    )
    return str(told[0][0])


async def _said(pool: Pool, rule_id: str) -> int:
    rows = await _rows(
        pool,
        f"SELECT count(*) FROM outbox WHERE payload_json->>'rule_id' = '{rule_id}'",  # noqa: S608  test ids
    )
    return int(rows[0][0])


@pytest.mark.parametrize("channel", CHANNELS)
async def test_an_xml_of_the_thread_is_filed_and_a_second_press_says_so(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-Q67: the XML says number and total; pressed again the request has its invoice."""
    world = _world(db_pool, tmp_path)
    chat = world.chat(channel)
    button = await _mailed(world, chat, "F001-123.xml", _XML)

    await chat.press(button)
    assert await _rows(db_pool, _STORED) == [("F001-123", Decimal("23.60"))]
    again = await chat.press(button)

    assert "ya tiene su factura" in again[0].text
    assert await _said(db_pool, "CP-060") == 1


async def test_a_pdf_of_the_thread_asks_number_and_total(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q67: a PDF gives neither, so both are typed and the mail's file is filed."""
    world = _world(db_pool, tmp_path)
    chat = world.chat()
    button = await _mailed(world, chat, "factura.pdf", _PDF)

    await chat.press(button)
    await chat.send("F001-123")
    await chat.send("23.60")

    assert await _rows(db_pool, _STORED) == [("F001-123", Decimal("23.60"))]
    assert await _rows(db_pool, "SELECT count(*) FROM expenses_documents WHERE kind = 'invoice'") == [(1,)]


async def test_an_xml_of_another_issuer_in_the_thread_is_refused(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q67: CP-178 and nothing stored."""
    world = _world(db_pool, tmp_path)
    chat = world.chat()
    button = await _mailed(world, chat, "otra.xml", _OTHER)

    await chat.press(button)

    assert await _said(db_pool, "CP-178") == 1
    assert await _rows(db_pool, _STORED) == [(None, None)]


async def _invoiced_short(world: Paying, chat: CatalogChat) -> dict[str, str]:
    """A mailed order of ten whose XML invoice charges eight: the buttons of CP-061, by title."""
    await chat.press(await _mailed(world, chat, "F001-123.xml", _SHORT))
    rows = await _rows(
        world.pool,
        "SELECT b->>'title', b->>'id' FROM outbox, jsonb_array_elements(payload_json->'buttons') b"
        " WHERE payload_json->>'rule_id' = 'CP-061'",
    )
    return {str(title): str(button) for title, button in rows}


async def test_a_difference_is_told_in_the_thread_once(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q68: CP-063, then CP-212 on "Enviar"; a second "Enviar" sends nothing."""
    world = _world(db_pool, tmp_path)
    chat = world.chat()
    buttons = await _invoiced_short(world, chat)
    before = len(world.mail.sent)

    asked = await chat.press(buttons["Avisar en su hilo"])
    send = _press(asked, "Enviar")
    await chat.press(send)
    await chat.press(send)

    (mail,) = world.mail.sent[before:]
    assert "F001-123" in mail.body
    assert "¿Nos confirman la diferencia?" in mail.body


async def test_with_no_thread_there_is_nothing_to_tell(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q68: a request never mailed offers merma and documents only."""
    chat = _world(db_pool, tmp_path).chat()
    request = await ordered(chat, db_pool)

    await chat.press(f"com_invhave_{request}")
    replies = await chat.send_file("F001-123.xml", "application/xml", _SHORT)

    assert "Avisar en su hilo" not in _titles(replies)
    assert "Registrar merma" in _titles(replies)


@pytest.mark.parametrize("unreachable", ["mail", "drive"])
async def test_a_thread_file_that_cannot_be_reached_says_cp_198(
    db_pool: Pool, tmp_path: Path, unreachable: str
) -> None:
    """E-D382: a mail or Drive that cannot be reached says CP-198 and nothing is stored."""
    world = _world(db_pool, tmp_path)
    chat = world.chat()
    button = await _mailed(world, chat, "F001-123.xml", _XML)
    if unreachable == "mail":
        world.mail.fail["attachments"] = [StorageUnavailable("gmail")]
    else:
        world.folders.fail("put_file")

    await chat.press(button)

    assert await _said(db_pool, "CP-198") == 1
    assert await _rows(db_pool, _STORED) == [(None, None)]


@pytest.mark.parametrize("gone", [False, True], ids=["not-a-pdf", "gone-from-the-mail"])
async def test_a_thread_pdf_that_is_none_or_is_gone_says_cp_199(
    db_pool: Pool, tmp_path: Path, gone: bool
) -> None:
    """E-D382: what is no PDF, or is gone from the mail, says CP-199 and nothing is stored."""
    world = _world(db_pool, tmp_path)
    chat = world.chat()
    button = await _mailed(world, chat, "factura.pdf", _PDF if gone else b"not a pdf")
    await chat.press(button)
    await chat.send("F001-123")
    if gone:
        world.mail.files.clear()

    await chat.send("23.60")

    assert await _said(db_pool, "CP-199") == 1
    assert await _rows(db_pool, _STORED) == [(None, None)]


async def test_a_supplier_file_name_with_a_domain_is_not_shown_as_a_link(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-Q67, input audit: CP-199 names the file with no clickable domain."""
    world = _world(db_pool, tmp_path)
    chat = world.chat()
    button = await _mailed(world, chat, "pague-en-bcp-pagos.com.pdf", b"not a pdf")

    await chat.press(button)
    await chat.send("F001-123")
    refused = await chat.send("23.60")

    assert refused[-1].rule_id == "CP-199"
    assert "bcp-pagos.com" not in refused[-1].text


async def test_a_file_announced_as_a_pdf_that_is_not_one_is_not_taken(db_pool: Pool, tmp_path: Path) -> None:
    """R-G2: the invoice is filed by what it is; an HTML page announced as a PDF is not kept."""
    chat = _world(db_pool, tmp_path).chat()
    request = await ordered(chat, db_pool)
    await chat.press(f"com_invhave_{request}")

    await chat.send_file("factura.pdf", "application/pdf", b"<html>pay www.example.com</html>")

    assert await _rows(db_pool, "SELECT 1 FROM expenses_documents WHERE kind = 'invoice'") == []


async def test_volver_on_cp_060_opens_the_card(db_pool: Pool, tmp_path: Path) -> None:
    """R-K46: CP-060 carries "Volver" that opens the request card."""
    chat = _world(db_pool, tmp_path).chat()
    request = await ordered(chat, db_pool)
    await pay(chat, request, "23.60")

    [filed] = await _attach(chat, request, _XML)
    back = await chat.press(next(b.id for b in filed.buttons if b.title == "Volver"))

    assert filed.rule_id == "CP-060"
    assert back[-1].rule_id == "CP-093"


async def test_volver_on_cp_061_opens_the_card(db_pool: Pool, tmp_path: Path) -> None:
    """R-K46: CP-061 carries "Volver" that opens the request card."""
    chat = _world(db_pool, tmp_path).chat()
    request = await ordered(chat, db_pool)

    replies = await _attach(chat, request, _SHORT)
    back = await chat.press(_press(replies, "Volver"))

    assert replies[-1].rule_id == "CP-061"
    assert back[-1].rule_id == "CP-093"


@pytest.mark.parametrize(
    ("error", "text"),
    [
        (SunatDownloadsOff("no Perunio key"), "CP-216"),
        (SunatNotDownloadable("guia"), "CP-077"),
    ],
)
async def test_volver_on_a_failed_sunat_search_opens_the_card(
    db_pool: Pool, tmp_path: Path, error: SunatPortError, text: str
) -> None:
    """R-K46: CP-077 and CP-216 carry "Volver" that opens the request card."""
    sunat = FakeSunat({}, {})
    sunat.fail(f"{_ruc(1)}-01-F001-123", error)
    chat = _world(db_pool, tmp_path, sunat=sunat).chat()
    request = await ordered(chat, db_pool)
    await chat.press(f"com_invsunat_{request}")

    [failed] = await chat.send("F001-123")
    back = await chat.press(next(b.id for b in failed.buttons if b.title == "Volver"))

    assert failed.rule_id == text
    assert back[-1].rule_id == "CP-093"
