"""Every expense flow end to end on Telegram and WhatsApp payloads (R-G28, R-K16, R-G23, R-G25)."""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    CHANNELS,
    DB_CHATTER,
    OWNER,
    CatalogChat,
    Channel,
    Replies,
    clean_catalog_chat,
)
from integration.catalog_db import COMPANY_RUC, catalog_fake_sunat
from integration.expenses_db import add_party, category_id, clear_expenses
from integration.expenses_fakes import SETTINGS, FakeFolders, FakeMedia, FakeReader, FakeSheet
from invoicebot.channels.base import OutboundMessage
from invoicebot.channels.whatsapp.client import WhatsAppClient
from invoicebot.channels.whatsapp.transport import PaidTemplates, address_book, make_transport
from invoicebot.config.models import ChannelTemplates, WhatsAppChannel
from invoicebot.kernel import store
from invoicebot.kernel.files import FileText
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules import AVAILABLE
from invoicebot.modules.expenses import expenses
from invoicebot.modules.expenses.records import Expense, NewExpense, NewPayment
from invoicebot.modules.expenses.settings import Account
from invoicebot.queue.outbox import OutboxRow, OutsideWindow

pytestmark = pytest.mark.asyncio(loop_scope="session")

Pool = AsyncConnectionPool[AsyncConnection[Any]]

FACTORIES = {name: AVAILABLE[name] for name in ("admin", "catalog", "expenses")}
OPENED = datetime(2026, 11, 14, 15, 0, tzinfo=UTC)
OTHER = "luis"
PROOF = b"proof"
UNDATED = b"undated proof"
TEXTS = {
    PROOF: FileText("Monto: S/ 300.00\nFecha: 20/11/2026\nPara: GRIFO SUR"),
    UNDATED: FileText("Monto: S/ 1,200.00\nPara: GRIFO SUR"),
}
PAID = NewPayment(
    Decimal("1200.00"),
    "PEN",
    date(2026, 11, 14),
    Account(code="BA-PEN", name="Banco A", currency="PEN", sheet_code="A S/"),
    "jpg",
)
BEARER = "synthetic-bearer-value"
SECRETS = ("999888777", "secreto.test", "SECRETA", "SECRETO")
_HEADINGS = ("Gastos\n", "Gastos · G-")


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def _no_expenses(db_pool: Pool) -> AsyncIterator[None]:
    """Expenses point at catalog parties, so they go before and after each test."""
    async with db_pool.connection() as conn:
        await clear_expenses(conn)
    yield
    async with db_pool.connection() as conn:
        await clear_expenses(conn)


@dataclass
class _Run:
    """One person's chat; every reply is checked against the channel limits and kept."""

    chat: CatalogChat
    sheet: FakeSheet
    seen: list[Any] = field(default_factory=list)

    def check(self, replies: Replies) -> Replies:
        """R-K16, R-K10: titles, rows, text length and heading of everything queued."""
        for sent in replies:
            assert sent.text.startswith(_HEADINGS), sent.text
            assert len(sent.buttons) <= 10
            assert all(len(button.title) <= 20 for button in sent.buttons)
            assert not sent.buttons or len(sent.text) <= 1024
        self.seen.extend(replies)
        return replies

    async def send(self, text: str) -> Replies:
        return self.check(await self.chat.send(text))

    async def press(self, button_id: str) -> Replies:
        return self.check(await self.chat.press(button_id))

    async def file(self, name: str, mime: str, data: bytes) -> Replies:
        return self.check(await self.chat.send_file(name, mime, data))

    async def redeliver(self) -> None:
        """A channel retry of the last message queues nothing."""
        assert await self.chat.redeliver() == []


def _run(
    pool: Pool,
    tmp_path: Path,
    channel: Channel,
    *,
    sender: str = OWNER,
    accounts: tuple[str, ...] = ("A",),
) -> _Run:
    sheet = FakeSheet()
    deps = ModuleDeps(
        sunat=catalog_fake_sunat(),
        company_ruc=COMPANY_RUC,
        folders=FakeFolders("root"),
        sheets=sheet,
        reader=FakeReader(TEXTS),
        media=FakeMedia(),
        data_dir=tmp_path,
    )
    chat = CatalogChat(pool, tmp_path, channel, factories=FACTORIES, deps=deps, sender=sender)
    rows = [
        {"code": f"B{a}-PEN", "name": f"Banco {a}", "currency": "PEN", "sheet_code": f"{a} S/"}
        for a in accounts
    ]
    chat.erp_modules = {"expenses": SETTINGS, "bank": {"accounts": rows}}
    return _Run(chat, sheet)


async def _expense(pool: Pool, *, creator: str = OWNER, paid: bool = False, nn_before: int = 0) -> Expense:
    async with pool.connection() as conn:
        party = await add_party(conn, "Grifo Sur")
        category = await category_id(conn, "Combustible")
        new = NewExpense(
            2026, 11, range(1, nn_before + 1), party, "Grifo Sur", category, True, PAID if paid else None
        )
        return await expenses.open_expense(conn, new, actor=creator, now=OPENED)


async def _counts(pool: Pool) -> tuple[int, int, int]:
    """Return how many expenses, payments and book rows there are."""
    async with pool.connection() as conn:
        cur = await conn.execute(
            "SELECT (SELECT count(*) FROM expenses_expenses), (SELECT count(*) FROM expenses_payments), "
            "(SELECT count(*) FROM expenses_book_rows)"
        )
        row = await cur.fetchone()
    assert row is not None
    return row[0], row[1], row[2]


def _button(replies: Replies, title: str) -> str:
    return next(b.id for sent in replies for b in sent.buttons if b.title == title)


def _rules(*replies: Replies) -> list[str | None]:
    return [sent.rule_id for batch in replies for sent in batch]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_new_expense_with_proof_is_created_once(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-G4 to R-G9, R-G28: one GA-004; a retry and a second press add nothing."""
    async with db_pool.connection() as conn:
        await add_party(conn, "GRIFO SUR")
    run = _run(db_pool, tmp_path, channel)
    await run.send("/gastos")
    await run.press("gas_new")

    asked = await run.file("proof.jpg", "image/jpeg", UNDATED)
    category = await run.send("14/11/2026")
    await run.redeliver()
    listed = await run.press(_button(category, "Otra categoría"))
    pick = listed[0].buttons[0].id
    done = await run.press(pick)
    await run.redeliver()
    await run.press(pick)

    assert _rules(asked, category, done) == ["GA-004", "GA-003", "GA-008"]
    assert await _counts(db_pool) == (1, 1, 1)
    assert len(run.sheet.writes) == 1


@pytest.mark.parametrize("channel", CHANNELS)
async def test_new_expense_without_payment_writes_no_book_row(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-G4: a typed payee, a category, GA-025."""
    async with db_pool.connection() as conn:
        await add_party(conn, "Grifo Sur")
    run = _run(db_pool, tmp_path, channel)
    await run.send("/gastos")
    await run.press("gas_new")

    category = await run.send("Grifo Sur")
    listed = await run.press(_button(category, "Otra categoría"))
    pick = listed[0].buttons[0].id
    done = await run.press(pick)
    await run.redeliver()
    await run.press(pick)

    assert _rules(done) == ["GA-025"]
    assert await _counts(db_pool) == (1, 0, 0)
    assert run.sheet.writes == []


@pytest.mark.parametrize("channel", CHANNELS)
async def test_pending_to_card_to_payment_to_invoice(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-G3, R-G12, R-G14: the account press confirms the payment once; then the invoice is filed."""
    await _expense(db_pool)
    run = _run(db_pool, tmp_path, channel, accounts=("A", "B"))
    await run.send("/gastos")

    pending = await run.press("gas_pending")
    card = await run.press(pending[0].buttons[0].id)
    await run.press(_button(card, "Registrar pago"))
    accounts = await run.file("proof.jpg", "image/jpeg", PROOF)
    await run.redeliver()
    pick = _button(accounts, "Banco A · PEN")
    paid = await run.press(pick)
    await run.redeliver()
    await run.press(pick)
    assert await _counts(db_pool) == (1, 1, 1)
    assert len(run.sheet.writes) == 1

    kinds = await run.press(_button(paid, "Adjuntar"))
    await run.press(_button(kinds, "Factura"))
    await run.file("F001-123.pdf", "application/pdf", b"%PDF-1.4 pdf")
    filed = await run.send("300")
    await run.redeliver()

    assert _rules(accounts, filed) == ["GA-005", "GA-014"]
    assert await _counts(db_pool) == (1, 1, 1)
    assert len(run.sheet.writes) == 2  # the row, then its rewrite


@pytest.mark.parametrize("channel", CHANNELS)
async def test_search_change_category_and_cancel(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-G22, R-G12: ``11-14`` opens it; the category changes; the cancel confirms once."""
    await _expense(db_pool, nn_before=13)
    run = _run(db_pool, tmp_path, channel)
    await run.send("/gastos")
    await run.press("gas_search")

    run.chat.at(OPENED)  # "11-14" means this year's month
    card = await run.send("11-14")
    listed = await run.press(_button(card, "Cambiar categoría"))
    changed = await run.press(listed[0].buttons[0].id)
    asked = await run.press(_button(changed, "Anular"))
    confirm = asked[0].buttons[0].id
    cancelled = await run.press(confirm)
    await run.redeliver()
    await run.press(confirm)

    assert _rules(card, listed, changed, asked, cancelled) == [
        "GA-009",
        "GA-007",
        "GA-009",
        "GA-016",
        "GA-009",
    ]
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT count(*) FROM k_audit WHERE action = 'cancelled'")
        assert await cur.fetchone() == (1,)


@pytest.mark.parametrize("channel", CHANNELS)
async def test_marking_no_invoice_rewrites_the_row_once(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-G13: GA-024; a second press shows the card and writes nothing more."""
    expense = await _expense(db_pool, paid=True)
    run = _run(db_pool, tmp_path, channel)

    done = await run.press(f"gas_noinv_{expense.id}")
    await run.redeliver()
    writes = len(run.sheet.writes)
    again = await run.press(f"gas_noinv_{expense.id}")

    assert _rules(done, again) == ["GA-024", "GA-009"]
    assert len(run.sheet.writes) == writes


@pytest.mark.parametrize("channel", CHANNELS)
async def test_the_file_question_at_the_card_and_at_the_home(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-G26: K-010 offers the expense at the card, and only capture at GA-001."""
    expense = await _expense(db_pool)
    run = _run(db_pool, tmp_path, channel)
    await run.press(f"gas_card_{expense.id}")

    at_card = await run.file("F001-1.pdf", "application/pdf", b"%PDF-1.4 pdf")
    await run.press("k_fq_att")
    await run.send("/gastos")
    at_home = await run.file("foto.jpg", "image/jpeg", b"photo")

    assert _rules(at_card, at_home) == ["K-010", "K-010"]
    assert [b.title for b in at_card[0].buttons] == ["Adjuntar aquí", "Es una factura"]
    assert [b.title for b in at_home[0].buttons] == ["Es una factura", "Descartar"]


async def _add_private_supplier(pool: Pool) -> None:
    async with pool.connection() as conn:
        await conn.execute(
            "INSERT INTO catalog_parties (kind, short_name, legal_name, ruc, address, terms, quote_email, "
            "emails, bank, verification) VALUES "
            "('supplier', 'Grifo Sur Norte', 'GRIFO SUR NORTE S.A.C.', '20000000044', "
            "'AV. SECRETA 9', 'PLAZO SECRETO', "
            "'cotiza@secreto.test', '{ventas@secreto.test}', "
            '\'{"bank": "Banco S", "account": "999888777", "currency": "PEN"}\', \'verified\')'
        )


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_gastos_persons_whole_run_leaks_no_supplier_data(
    db_pool: Pool, tmp_path: Path, channel: Channel, caplog: pytest.LogCaptureFixture
) -> None:
    """E-D048, R-G25: no payload, audit detail or log line holds the account, e-mails, terms or address."""
    caplog.set_level(logging.DEBUG, logger="invoicebot")
    await _add_private_supplier(db_pool)
    run = _run(db_pool, tmp_path, channel, sender=DB_CHATTER)
    await run.send("/gastos")
    await run.press("gas_new")

    listed = await run.send("Grifo")
    category = await run.press(_button(listed, "Grifo Sur Norte"))
    cats = await run.press(_button(category, "Otra categoría"))
    await run.press(cats[0].buttons[0].id)
    await run.send("/gastos")
    await run.press("gas_search")
    found = await run.send("Grifo")
    await run.press(found[0].buttons[0].id)

    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT coalesce(string_agg(payload_json::text, ' '), '') FROM outbox")
        queued = (await cur.fetchone() or ("",))[0]
        cur = await conn.execute("SELECT coalesce(string_agg(detail::text, ' '), '') FROM k_audit")
        audited = (await cur.fetchone() or ("",))[0]
    assert "Grifo Sur Norte" in queued
    for secret in SECRETS:
        assert secret not in queued
        assert secret not in audited
        assert secret not in caplog.text


@pytest.mark.parametrize("channel", CHANNELS)
@pytest.mark.parametrize(
    ("area", "titles"),
    [
        ("compras", None),
        (
            "gastos",
            [
                "Registrar pago",
                "Adjuntar",
                "Marcar sin factura",
                "Falta un documento",
                "Volver",
            ],
        ),
    ],
)
async def test_a_cover_shows_only_what_its_area_grants(
    db_pool: Pool, tmp_path: Path, channel: Channel, area: str, titles: list[str] | None
) -> None:
    """R-G23: a ``compras`` cover shows nothing; a ``gastos`` one without the creator's actions."""
    expense = await _expense(db_pool, creator=OTHER)
    run = _run(db_pool, tmp_path, channel, sender=DB_CHATTER)
    holder = await run.chat.ready()
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT now()")
        row = await cur.fetchone()
        assert row is not None
        cover = store.Cover(holder, OTHER, frozenset({area}), row[0] + timedelta(days=1))
        await store.add_cover(conn, cover, OWNER, row[0])

    card = await run.press(f"gas_card_{expense.id}")

    if titles is None:
        assert _rules(card) == ["GA-017"]
    else:
        assert [b.title for b in card[0].buttons] == titles


async def send_outside_window(pool: Pool, data_dir: Path, message: OutboundMessage) -> None:
    """Send ``message`` on WhatsApp after the 24 h window closed: it fails for good, with no template."""

    def closed(request: httpx.Request) -> httpx.Response:
        assert json.loads(request.content)["type"] != "template"
        return httpx.Response(400, json={"error": {"code": 131047, "message": "Re-engagement"}})

    async def no_alert() -> None:
        raise AssertionError("the token was not rejected")

    channel = WhatsAppChannel(
        kind="whatsapp_cloud",
        phone_number_id="123456789",
        graph_api_version="v23.0",
        templates=ChannelTemplates(
            completion="a",
            manual_required="b",
            resume_notice="c",
            pending_user_reminder="d",
            batch_preview="e",
            admin_alert="f",
        ),
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(closed)) as http:
        client = WhatsAppClient(http, phone_number_id="123456789", graph_api_version="v23.0", token=BEARER)
        transport = make_transport(
            client,
            pool,
            address_of=address_book(pool, {message.recipient: "51900000000"}, lambda _: False),
            data_dir=data_dir,
            paid=PaidTemplates(channel, lambda: False),
            on_token_rejected=no_alert,
        )
        row = OutboxRow(
            id=1,
            channel="whatsapp",
            to=message.recipient,
            payload=message.model_dump(mode="json"),
            template=None,
            attempts=0,
            state="pending",
        )
        with pytest.raises(OutsideWindow):
            await transport(row)


async def test_a_row_question_outside_the_window_waits_and_changes_nothing(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G28, E-D220: a closed window keeps GA-022 for later; the expense stays as written."""
    expense = await _expense(db_pool, paid=True)
    run = _run(db_pool, tmp_path, "whatsapp")
    await run.press(f"gas_card_{expense.id}")
    await run.press(f"gas_pay_{expense.id}")
    await run.file("proof.jpg", "image/jpeg", PROOF)  # puts both payments' rows on the sheet
    grid = run.sheet.grid[("book-sheet-id", "2026")]
    values, after_last = grid.pop(min(grid)), max(grid) + 1
    for number in (after_last, after_last + 1):  # moved, and now there twice
        grid[number] = list(values)

    await run.press(f"gas_noinv_{expense.id}")

    async with db_pool.connection() as conn:
        cur = await conn.execute(
            "SELECT payload_json FROM outbox WHERE payload_json->>'rule_id' = 'GA-022' ORDER BY id DESC"
        )
        found = await cur.fetchone()
        before = await expenses.get(conn, expense.id)
    assert found is not None
    question = OutboundMessage.model_validate(found[0])

    await send_outside_window(db_pool, tmp_path, question)

    async with db_pool.connection() as conn:
        assert await expenses.get(conn, expense.id) == before
