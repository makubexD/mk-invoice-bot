"""R-G57 to R-G63: the questions of a captured receipt on both channels, against real Postgres.

The line's question (R-G58, R-G60), and the buttons the minute task sends with a receipt that has no
payment (R-G62) or whose vendor has an expense that waits for its invoice (R-G63).
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass, field, replace
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    CHANNELS,
    DB_CHATTER,
    DB_PERSON,
    OWNER,
    CatalogChat,
    Channel,
    Replies,
    clean_catalog_chat,
)
from integration.catalog_db import COMPANY_RUC, catalog_fake_sunat
from integration.expenses_db import add_party, category_id, clear_expenses
from integration.expenses_fakes import SETTINGS, FakeFolders, FakeMedia, FakeSheet
from integration.reply_shapes import refusal
from integration.test_expenses_after import _World as _Jobs
from invoicebot.channels.base import OutboundMessage
from invoicebot.channels.telegram.transport import _payload as telegram_payload
from invoicebot.channels.whatsapp.transport import _free_form_payload as whatsapp_payload
from invoicebot.kernel import store
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules import AVAILABLE
from invoicebot.modules.bank import api as bank_api
from invoicebot.modules.bank import store as bank_store
from invoicebot.modules.bank.lines import Line, Read
from invoicebot.modules.expenses import capture_store, drive
from invoicebot.modules.expenses.capture_store import Captured
from invoicebot.store.invoices import create_invoice
from invoicebot.sunat.fake import FakeSunat
from invoicebot.sunat.port import SunatInvalid

pytestmark = pytest.mark.asyncio(loop_scope="session")

Pool = AsyncConnectionPool[AsyncConnection[Any]]

FACTORIES = {name: AVAILABLE[name] for name in ("admin", "catalog", "expenses")}
ACCOUNT = {"code": "BA-PEN", "name": "Banco A", "currency": "PEN", "sheet_code": "BA S/"}
DOLLAR_ACCOUNT = {"code": "BA-USD", "name": "Banco A", "currency": "USD", "sheet_code": "BU"}
#: Whose capture invoices the receipts hang from; nobody chats as it.
CAPTURER = "capture-channels-test"
RUC = "20000000001"
ISSUER = "RESTAURANTE EJEMPLO SAC"
PROPOSED = "Restaurante Ejemplo"
DOC = "FF02-2830"
TOTAL = "112.80"
WITH_TIP = "115.80"
#: Mid-month, so every day a payment could be on is in October's statement.
ISSUED = date(2026, 10, 15)
LINE_KEY = ("BA-PEN", 2026, 10, 1)
ARG = "BA-PEN:2026-10:1"
#: What an opening paid from the bank sends: the closing message, then the proof's button (R-G69).
OPENED = {"GA-617", "GA-664"}
#: A synthetic WhatsApp number to address a payload to.
WHATSAPP_TO = "51900000000"
TELEGRAM_CHAT = 7
CHOOSE, MORE, BACK = "Elegir el pago", "Más", "Volver"
OTHER_CURRENCY = "Pagos en otra moneda"


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def _no_expenses(db_pool: Pool) -> AsyncIterator[None]:
    """Expenses point at catalog parties, so they go before and after each test."""
    async with db_pool.connection() as conn:
        await clear_expenses(conn)
    yield
    async with db_pool.connection() as conn:
        await clear_expenses(conn)
        await conn.execute("DELETE FROM invoices WHERE profile_id = %s", (CAPTURER,))


@dataclass
class _World:
    """One person's chat, and the database and files a receipt's question works on."""

    pool: Pool
    data_dir: Path
    chat: CatalogChat
    jobs: _Jobs
    sunat: FakeSunat = field(default_factory=catalog_fake_sunat)

    async def statement(self, *amounts: str, code: str = "BA-PEN") -> None:
        """File October's statement, matched to nothing, with a line of money out for each of ``amounts``.

        Every line is on the receipt's day. With no amount it has one line, of the total with a tip.
        The statement is of the soles account unless ``code`` names another.
        """
        lines = tuple(
            Line(ISSUED, "COMPRA POS RESTAURANTE", "out", Decimal(amount))
            for amount in amounts or (WITH_TIP,)
        )
        total_out = sum((line.amount for line in lines), Decimal("0.00"))
        read = Read(lines=lines, total_in=Decimal("0.00"), total_out=total_out, closing=-total_out)
        async with self.pool.connection() as conn:
            await bank_store.record_statement(
                conn,
                account_code=code,
                year=2026,
                month=10,
                file_id=f"{code}-10",
                file_name=f"{code}-2026-10.pdf",
                total_in=read.total_in,
                total_out=read.total_out,
                closing_balance=read.closing,
                filed_by=OWNER,
            )
            assert await bank_store.save_lines(conn, code, 2026, 10, read)
            assert await bank_store.save_matches(conn, code, 2026, 10, {})

    async def asked(self, person: str | None = None) -> int:
        """Save a receipt asked to ``person`` (the chatter) about the statement's line, with its PDF kept."""
        return await self._receipt(
            state="asked", currency="PEN", person=person or await self.chat.ready(), line=LINE_KEY
        )

    async def waiting(self, currency: str | None) -> int:
        """Save a receipt that waits for its payment, its ``currency`` read or not, with its PDF kept."""
        return await self._receipt(state="waiting", currency=currency)

    async def _receipt(self, **values: Any) -> int:
        async with self.pool.connection() as conn:
            invoice_id = await create_invoice(conn, CAPTURER, "telegram")
            row = Captured(
                invoice_id=invoice_id,
                sender=CAPTURER,
                ruc=RUC,
                issuer_name=ISSUER,
                kind="factura",
                doc=DOC,
                total=Decimal(TOTAL),
                issued_on=ISSUED,
                **values,
            )
            await capture_store.save(conn, row)
        source = self.data_dir / "capture.pdf"
        source.write_bytes(b"%PDF-1.4 the receipt")
        assert drive.keep_captured(self.data_dir, invoice_id, source)
        return invoice_id

    async def row(self, invoice_id: int) -> Captured:
        async with self.pool.connection() as conn:
            row = await capture_store.get(conn, invoice_id)
        assert row is not None
        return row

    async def vendor(self, *, usual_category: bool = True, doc: str = "F001-1") -> int:
        """Add the issuer to the catalog, with an earlier expense that gives its usual category."""
        async with self.pool.connection() as conn:
            party = await add_party(conn, PROPOSED, ruc=RUC)
        if usual_category:
            await self.expense(party, doc)
        return party

    async def expense(self, party: int, doc: str) -> None:
        """Insert an expense of September for ``party`` with the invoice ``doc`` filed."""
        async with self.pool.connection() as conn:
            await conn.execute(
                "INSERT INTO expenses_expenses (number, year, month, nn, party_id, category_id, folder_name, "
                "invoice_state, invoice_doc, invoice_file_id, created_by, created_at) VALUES "
                "('G-2026-09-01', 2026, 9, 1, %s, %s, '01_Antes', 'filed', %s, 'invoice-file', %s, now())",
                (party, await category_id(conn, "Combustible"), doc, OWNER),
            )

    async def awaiting(self) -> None:
        """Add the issuer with an expense of September that nothing paid and whose invoice is missing."""
        async with self.pool.connection() as conn:
            party = await add_party(conn, PROPOSED, ruc=RUC)
            await conn.execute(
                "INSERT INTO expenses_expenses (number, year, month, nn, party_id, category_id, folder_name, "
                "invoice_state, created_by, created_at) VALUES "
                "('G-2026-09-03', 2026, 9, 3, %s, %s, '03_Espera', 'missing', %s, now())",
                (party, await category_id(conn, "Combustible"), OWNER),
            )

    async def capture_task(self) -> list[OutboundMessage]:
        """Run the minute task of the captured receipts once; return what it queued."""
        module = await self.chat.module("expenses")
        [task] = [each for each in module.periodic if each.key == "capture"]
        return await self.jobs.run(self.chat, task.run)

    async def queued(self, rule_id: str) -> OutboundMessage:
        """Return the last message queued with the text ``rule_id``, as a transport gets it."""
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "SELECT payload_json FROM outbox WHERE payload_json->>'rule_id' = %s "
                "ORDER BY id DESC LIMIT 1",
                (rule_id,),
            )
            found = await cur.fetchone()
        assert found is not None
        return OutboundMessage.model_validate(found[0])

    async def count(self, table: str) -> int:
        async with self.pool.connection() as conn:
            cur = await conn.execute(f"SELECT count(*) FROM {table}")  # noqa: S608  fixed names at the calls
            found = await cur.fetchone()
        assert found is not None
        return int(found[0])

    async def focus_step(self) -> str | None:
        async with self.pool.connection() as conn:
            focus = await store.get_focus(conn, await self.chat.ready())
        return None if focus is None else focus.step

    async def vendor_names(self) -> list[str]:
        async with self.pool.connection() as conn:
            cur = await conn.execute("SELECT short_name FROM catalog_parties WHERE ruc = %s", (RUC,))
            return [found[0] for found in await cur.fetchall()]


def _world(pool: Pool, tmp_path: Path, channel: Channel, sender: str = OWNER) -> _World:
    sunat = catalog_fake_sunat()
    folders, sheet = FakeFolders("root"), FakeSheet()
    deps = ModuleDeps(
        sunat=sunat,
        company_ruc=COMPANY_RUC,
        folders=folders,
        sheets=sheet,
        media=FakeMedia(),
        data_dir=tmp_path,
    )
    chat = CatalogChat(pool, tmp_path, channel, factories=FACTORIES, deps=deps, sender=sender)
    chat.erp_modules = {"expenses": SETTINGS, "bank": {"accounts": [ACCOUNT]}}
    return _World(pool, tmp_path, chat, _Jobs(pool, tmp_path, folders, sheet), sunat)


def _cap(invoice_id: int, arg: str = ARG) -> str:
    return f"gas_cap_{invoice_id}_{arg}"


def _not(invoice_id: int) -> str:
    return f"gas_capno_{invoice_id}_{ARG}"


def _rules(replies: Replies) -> list[str | None]:
    return [reply.rule_id for reply in replies]


def _titles(replies: Replies) -> list[str]:
    return [button.title for button in replies[-1].buttons]


def _first_category(replies: Replies) -> str:
    return next(b.id for b in replies[-1].buttons if b.id.startswith("gas_capcat_"))


def _button(replies: Replies, title: str) -> str:
    return next(b.id for b in replies[-1].buttons if b.title == title)


def _check_limits(channel: Channel, sent: OutboundMessage) -> None:
    """R-K16: ``sent`` is within what ``channel`` takes, checked as its transport builds it.

    WhatsApp: three buttons, or a list of ten rows when there are more or one has a description, and
    the length of the body, of each title and of each id. Telegram: the length of the text with the
    descriptions it carries, and of each id.
    """
    if channel == "whatsapp":
        assert refusal(WHATSAPP_TO, sent.model_dump(mode="json")) is None
    else:
        telegram_payload(sent, TELEGRAM_CHAT)  # raises PermanentSendError over a limit


def _sent_as(channel: Channel, sent: OutboundMessage) -> tuple[str, int]:
    """Return how ``channel`` shows the buttons of ``sent``, as its transport builds it, and how many.

    WhatsApp shows reply buttons ("button") or the rows of a list ("list"); Telegram only buttons.
    """
    if channel == "whatsapp":
        interactive = whatsapp_payload(WHATSAPP_TO, sent)["interactive"]
        if interactive["type"] == "list":
            return "list", len(interactive["action"]["sections"][0]["rows"])
        return "button", len(interactive["action"]["buttons"])
    return "button", len(telegram_payload(sent, TELEGRAM_CHAT)["reply_markup"]["inline_keyboard"])


def _many(channel: Channel) -> str:
    """Return how ``channel`` shows more than three buttons."""
    return "list" if channel == "whatsapp" else "button"


@pytest.mark.parametrize("channel", CHANNELS)
async def test_the_first_question_is_three_buttons_and_not_a_list(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-G58, R-G68, R-K16: GA-612 with "Registrar", "No es ese pago" and "No es un gasto": three
    buttons on both channels, so "Registrar" is one tap on WhatsApp too."""
    world = _world(db_pool, tmp_path, channel)
    await world.statement(TOTAL)
    await world.waiting(currency="PEN")

    [asked] = await world.capture_task()

    assert asked.rule_id == "GA-612"
    assert [button.title for button in asked.buttons] == ["Registrar", "No es ese pago", "No es un gasto"]
    assert _sent_as(channel, asked) == ("button", 3)
    _check_limits(channel, asked)


@pytest.mark.parametrize("channel", CHANNELS)
async def test_an_unknown_vendor_is_asked_the_category_and_the_name(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-G60: "Sí, con propina", a category and "Usar ese nombre" open the expense of a new vendor."""
    world = _world(db_pool, tmp_path, channel)
    await world.statement()
    invoice_id = await world.asked()

    category = await world.chat.press(_cap(invoice_id))
    name = await world.chat.press(_first_category(category))
    opened = await world.chat.press(_button(name, "Usar ese nombre"))

    assert _rules(category) == ["GA-661"]
    assert _titles(category)[-1] == "Después"
    assert _rules(name) == ["GA-614"]
    assert name[-1].text.endswith(
        f'¿Con qué nombre corto guardo a {ISSUER}? Escríbelo, o toca el botón para usar "{PROPOSED}".'
    )
    assert _titles(name) == ["Usar ese nombre", "Después"]
    assert set(_rules(opened)) == OPENED
    assert await world.vendor_names() == [PROPOSED]
    assert await world.count("expenses_expenses") == 1
    row = await world.row(invoice_id)
    assert (row.state, row.tapped, await world.focus_step()) == ("done", False, None)


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_typed_name_is_taken_once_it_can_be_a_folder_name(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-G60: a name with parentheses is asked again; the next one is repeated back (GA-659), and
    "Sí, guardar" names the new vendor."""
    world = _world(db_pool, tmp_path, channel)
    await world.statement()
    invoice_id = await world.asked()
    category = await world.chat.press(_cap(invoice_id))
    await world.chat.press(_first_category(category))

    again = await world.chat.send("Resto (Lima)")
    confirm = await world.chat.send("Resto Lima")
    opened = await world.chat.press(_button(confirm, "Sí, guardar"))

    assert _rules(again) == ["GA-614"]
    assert _rules(confirm) == ["GA-659"]
    assert _titles(confirm) == ["Sí, guardar", "Después"]
    assert set(_rules(opened)) == OPENED
    assert await world.vendor_names() == ["Resto Lima"]
    assert (await world.row(invoice_id)).state == "done"


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_known_vendor_with_a_usual_category_opens_on_one_tap(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-G60: with the vendor and its category known the tap asks nothing more."""
    world = _world(db_pool, tmp_path, channel)
    await world.statement()
    await world.vendor()
    invoice_id = await world.asked()

    opened = await world.chat.press(_cap(invoice_id))

    assert set(_rules(opened)) == OPENED
    assert await world.count("expenses_expenses") == 2
    assert ((await world.row(invoice_id)).state, await world.focus_step()) == ("done", None)


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_known_vendor_without_a_category_is_asked_only_that(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-G60: GA-661, then the expense; the name is not asked."""
    world = _world(db_pool, tmp_path, channel)
    await world.statement()
    await world.vendor(usual_category=False)
    invoice_id = await world.asked()

    category = await world.chat.press(_cap(invoice_id))
    opened = await world.chat.press(_first_category(category))

    assert _rules(category) == ["GA-661"]
    assert set(_rules(opened)) == OPENED
    assert await world.count("expenses_expenses") == 1
    assert (await world.row(invoice_id)).state == "done"


@pytest.mark.parametrize("channel", CHANNELS)
async def test_text_at_the_category_question_asks_it_again(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-G60: the category is a tap on the list, so typed text shows the list again."""
    world = _world(db_pool, tmp_path, channel)
    await world.statement()
    invoice_id = await world.asked()
    await world.chat.press(_cap(invoice_id))

    again = await world.chat.send("combustible")

    assert _rules(again) == ["GA-661"]
    assert (await world.row(invoice_id)).state == "asked"


@pytest.mark.parametrize("channel", CHANNELS)
async def test_not_that_payment_refuses_the_line(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-G58: GA-624, and the receipt waits with that line refused and no expense."""
    world = _world(db_pool, tmp_path, channel)
    await world.statement()
    invoice_id = await world.asked()

    said = await world.chat.press(_not(invoice_id))

    assert _rules(said) == ["GA-624"]
    assert said[-1].text.endswith(
        f"Entendido: ese pago no es de la factura {DOC}. Si aparece otro que coincida, te pregunto."
    )
    row = await world.row(invoice_id)
    assert (row.state, row.line, row.refused, row.told) == ("waiting", None, (ARG,), "GA-624")
    assert await world.count("expenses_expenses") == 0


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_second_tap_after_the_opening_opens_nothing(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-G60: the question is answered, so its button shows the home and no second expense is made."""
    world = _world(db_pool, tmp_path, channel)
    await world.statement()
    await world.vendor()
    invoice_id = await world.asked()
    await world.chat.press(_cap(invoice_id))

    again = await world.chat.press(_cap(invoice_id))

    assert _rules(again) == ["GA-001"]
    assert await world.count("expenses_expenses") == 2


@pytest.mark.parametrize("channel", CHANNELS)
@pytest.mark.parametrize("button", ["cap", "capno"])
async def test_a_button_of_an_earlier_line_does_nothing(
    db_pool: Pool, tmp_path: Path, channel: Channel, button: str
) -> None:
    """R-G60: an old message, about another line, never acts on the line now proposed."""
    world = _world(db_pool, tmp_path, channel)
    await world.statement()
    await world.vendor()
    invoice_id = await world.asked()

    replies = await world.chat.press(f"gas_{button}_{invoice_id}_BA-PEN:2026-10:2")

    assert _rules(replies) == ["GA-001"]
    row = await world.row(invoice_id)
    assert (row.state, row.line, row.refused) == ("asked", LINE_KEY, ())
    assert await world.count("expenses_expenses") == 1


@pytest.mark.parametrize("channel", CHANNELS)
@pytest.mark.parametrize("button", ["cap", "capno"])
async def test_a_person_who_was_not_asked_changes_nothing(
    db_pool: Pool, tmp_path: Path, channel: Channel, button: str
) -> None:
    """R-G60: only the person asked, or an admin, answers: another holder of the area gets the home."""
    world = _world(db_pool, tmp_path, channel, sender=DB_CHATTER)
    await world.statement()
    await world.vendor()
    invoice_id = await world.asked(person=OWNER)

    replies = await world.chat.press(f"gas_{button}_{invoice_id}_{ARG}")

    assert _rules(replies) == ["GA-001"]
    row = await world.row(invoice_id)
    assert (row.state, row.line, row.refused, row.person) == ("asked", LINE_KEY, (), OWNER)
    assert await world.count("expenses_expenses") == 1


@pytest.mark.parametrize("channel", CHANNELS)
async def test_an_admin_answers_for_the_person_asked_and_is_told(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-G60: the owner's tap on another person's question opens the expense and the owner is told."""
    world = _world(db_pool, tmp_path, channel)
    await world.statement()
    await world.vendor()
    await world.chat.ready()
    invoice_id = await world.asked(person=DB_PERSON)

    opened = await world.chat.press(_cap(invoice_id))

    assert set(_rules(opened)) == OPENED
    row = await world.row(invoice_id)
    assert (row.state, row.person) == ("done", OWNER)


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_line_linked_before_the_tap_is_no_longer_free(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-G58: GA-625, and the receipt waits for another payment with no expense."""
    world = _world(db_pool, tmp_path, channel)
    await world.statement()
    await world.vendor(usual_category=False)
    invoice_id = await world.asked()
    async with db_pool.connection() as conn:
        cur = await conn.execute(
            "INSERT INTO expenses_book_rows (origin, idem_key, sheet_code, row_date, date_text, concept, "
            "out_pen, state, kind) VALUES ('owner', %s, 'BA S/', %s, 'x', 'Pago', %s, 'present', 'expense') "
            "RETURNING id",
            (uuid4().hex, ISSUED, Decimal(WITH_TIP)),
        )
        found = await cur.fetchone()
        assert found is not None
        assert await bank_api.link_line(conn, LINE_KEY, found[0])

    said = await world.chat.press(_cap(invoice_id))

    assert _rules(said) == ["GA-625"]
    assert said[-1].text.endswith(
        f"Ese pago ya no está libre: no registré la factura {DOC}. Si aparece otro que coincida, te pregunto."
    )
    row = await world.row(invoice_id)
    assert (row.state, row.line, row.told) == ("waiting", None, "GA-625")
    assert await world.count("expenses_expenses") == 0


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_document_that_reached_gastos_meanwhile_is_not_registered_twice(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-G57: registered by hand while the category was being asked: GA-626 and no second expense."""
    world = _world(db_pool, tmp_path, channel)
    await world.statement()
    party = await world.vendor(usual_category=False)
    invoice_id = await world.asked()
    category = await world.chat.press(_cap(invoice_id))
    await world.expense(party, DOC)

    said = await world.chat.press(_first_category(category))

    assert _rules(said) == ["GA-626"]
    assert said[-1].text.endswith(f"La factura {DOC} ya está en Gastos: no la registré otra vez.")
    assert await world.count("expenses_expenses") == 1
    assert ((await world.row(invoice_id)).state, await world.focus_step()) == ("known", None)


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_category_picked_for_a_receipt_already_known_says_so(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-G57: the periodic run closed the receipt as known meanwhile: GA-626 and the question ends."""
    world = _world(db_pool, tmp_path, channel)
    await world.statement()
    await world.vendor(usual_category=False)
    invoice_id = await world.asked()
    category = await world.chat.press(_cap(invoice_id))
    async with db_pool.connection() as conn:
        known = replace(await world.row(invoice_id), state="known", line=None)
        await capture_store.save(conn, known)

    said = await world.chat.press(_first_category(category))

    assert _rules(said) == ["GA-626"]
    assert await world.count("expenses_expenses") == 0
    assert ((await world.row(invoice_id)).state, await world.focus_step()) == ("known", None)


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_ruc_sunat_refuses_ends_the_question(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-G60: GA-619, no vendor and no expense; the receipt waits to be registered by hand."""
    world = _world(db_pool, tmp_path, channel)
    world.sunat.fail(RUC, SunatInvalid())
    await world.statement()
    invoice_id = await world.asked()
    category = await world.chat.press(_cap(invoice_id))
    name = await world.chat.press(_first_category(category))

    said = await world.chat.press(_button(name, "Usar ese nombre"))

    assert _rules(said) == ["GA-619"]
    assert f"SUNAT no reconoce el RUC de {ISSUER}." in said[-1].text
    assert await world.vendor_names() == []
    assert await world.count("expenses_expenses") == 0
    row = await world.row(invoice_id)
    assert (row.state, row.line, row.told, await world.focus_step()) == ("waiting", None, "GA-619", None)


@pytest.mark.parametrize("channel", CHANNELS)
async def test_later_keeps_the_question_open(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-G60, R-G68: the "Después" of a first question sent before it lost that button changes nothing,
    and the question's first button still opens the expense."""
    world = _world(db_pool, tmp_path, channel)
    await world.statement()
    await world.vendor()
    invoice_id = await world.asked()

    later = await world.chat.press("gas_caplater")
    state = (await world.row(invoice_id)).state
    opened = await world.chat.press(_cap(invoice_id))

    assert (_rules(later), state) == (["GA-601"], "asked")
    assert set(_rules(opened)) == OPENED
    assert (await world.row(invoice_id)).state == "done"


@pytest.mark.parametrize("channel", CHANNELS)
@pytest.mark.parametrize("at_name", [False, True], ids=["category", "name"])
async def test_later_inside_the_question_ends_the_draft(
    db_pool: Pool, tmp_path: Path, channel: Channel, at_name: bool
) -> None:
    """R-G60: after "Después" at the category or the name, text is not read as the vendor's name."""
    world = _world(db_pool, tmp_path, channel)
    await world.statement()
    invoice_id = await world.asked()
    asked = await world.chat.press(_cap(invoice_id))
    if at_name:
        asked = await world.chat.press(_first_category(asked))

    # A first question sent before R-G68 carried this same button, so its tap ends the draft too.
    later = await world.chat.press(_button(asked, "Después"))
    step = await world.focus_step()
    await world.chat.send("gracias")

    assert (_rules(later), step) == (["GA-601"], None)
    assert await world.vendor_names() == []
    assert await world.count("expenses_expenses") == 0
    assert (await world.row(invoice_id)).state == "asked"
    assert _rules(await world.chat.press(_cap(invoice_id))) == ["GA-661"]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_question_that_went_to_someone_else_is_not_answered(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-G60: a category picked after the question was asked again to the owner changes nothing."""
    world = _world(db_pool, tmp_path, channel, sender=DB_CHATTER)
    await world.statement()
    invoice_id = await world.asked()
    category = await world.chat.press(_cap(invoice_id))
    async with db_pool.connection() as conn:
        await capture_store.save(conn, replace(await world.row(invoice_id), person=OWNER))

    replies = await world.chat.press(_first_category(category))

    assert _rules(replies) == ["GA-001"]
    row = await world.row(invoice_id)
    assert (row.state, row.person, row.category_id) == ("asked", OWNER, None)
    assert await world.count("expenses_expenses") == 0


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_tap_that_asks_nothing_leaves_another_flow_open(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-K8: the question's buttons work with "Nuevo gasto" open, which stays where it was."""
    world = _world(db_pool, tmp_path, channel)
    await world.statement()
    await world.vendor()
    invoice_id = await world.asked()
    await world.chat.send("/gastos")
    await world.chat.press("gas_new")

    opened = await world.chat.press(_cap(invoice_id))

    assert set(_rules(opened)) == OPENED
    assert await world.focus_step() == "nuevo_comprobante"


@pytest.mark.parametrize("channel", CHANNELS)
async def test_the_cash_buttons_of_a_receipt_with_no_payment_fit_the_channel(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-G62, R-G65, R-G68, R-G76, R-K16: GA-615 with "Elegir el pago", a bank and a cash button for each
    currency and "No es un gasto", five, so a list on WhatsApp; a tap on the cash one asks the category."""
    world = _world(db_pool, tmp_path, channel)
    await world.statement("50.00")
    await world.waiting(currency=None)

    [told] = await world.capture_task()
    category = await world.chat.press(
        next(button.id for button in told.buttons if button.title == "Efectivo en soles")
    )

    assert told.rule_id == "GA-615"
    assert [button.title for button in told.buttons] == [
        "Elegir el pago",
        "Banco en soles",
        "Efectivo en soles",
        "Efectivo en dólares",
        "No es un gasto",
    ]
    assert _sent_as(channel, told) == (_many(channel), 5)
    _check_limits(channel, told)
    assert _rules(category) == ["GA-661"]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_the_buttons_of_the_waiting_expenses_question_fit_the_channel(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-G63, R-G68, R-K16: GA-631 with its two answers and "No es un gasto", three buttons; "No, es otro
    gasto" on the channel is answered GA-634."""
    world = _world(db_pool, tmp_path, channel)
    await world.awaiting()
    invoice_id = await world.waiting(currency="PEN")

    [asked] = await world.capture_task()
    answer = await world.chat.press(asked.buttons[1].id)

    assert asked.rule_id == "GA-631"
    assert [button.title for button in asked.buttons] == [
        "Sí, adjuntarla",
        "No, es otro gasto",
        "No es un gasto",
    ]
    _check_limits(channel, asked)
    assert _rules(answer) == ["GA-634"]
    assert (await world.row(invoice_id)).told == "GA-634"


def _pressed(sent: OutboundMessage, title: str) -> str:
    """Return the id of the button of ``sent`` titled ``title``."""
    return next(button.id for button in sent.buttons if button.title == title)


@pytest.mark.parametrize("channel", CHANNELS)
async def test_the_drop_the_vendors_word_and_deshacer_fit_the_channel(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-G68, R-G63, R-K16: GA-616 with "No es un gasto" alone; its tap on the channel answers GA-655
    with "Ninguno es un gasto", that one GA-657 with "Deshacer", and that one GA-658: each as the
    channel takes it, with one button."""
    world = _world(db_pool, tmp_path, channel)
    await world.awaiting()
    invoice_id = await world.waiting(currency=None)

    [told] = await world.capture_task()
    dropped = await world.chat.press(_pressed(told, "No es un gasto"))
    offer = await world.queued("GA-655")
    remembered = await world.chat.press(_pressed(offer, "Ninguno es un gasto"))
    vendor = await world.queued("GA-657")
    undone = await world.chat.press(_pressed(vendor, "Deshacer"))

    assert told.rule_id == "GA-616"
    assert (_rules(dropped), _rules(remembered), _rules(undone)) == (["GA-655"], ["GA-657"], ["GA-658"])
    assert [[button.title for button in sent.buttons] for sent in (told, offer, vendor)] == [
        ["No es un gasto"],
        ["Ninguno es un gasto"],
        ["Deshacer"],
    ]
    assert vendor.buttons[0].id == f"gas_capundo_{RUC}"
    for sent in (told, offer, vendor):
        assert _sent_as(channel, sent) == ("button", 1)
        _check_limits(channel, sent)
    assert (await world.row(invoice_id)).state == "dropped"
    assert await world.count("expenses_captured_dropped") == 0


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_list_of_eight_equal_payments_fits_the_channel(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-G64, R-G68, R-K16, R-A24: eight lines of the total on the receipt's day: GA-636 with eight rows,
    the equal titles numbered, "Ninguno de esos" and "No es un gasto", ten rows, the most a list holds;
    a tap on the eighth row on the channel asks the category."""
    world = _world(db_pool, tmp_path, channel)
    await world.statement(*[TOTAL] * 8)
    invoice_id = await world.waiting(currency="PEN")

    [told] = await world.capture_task()
    category = await world.chat.press(told.buttons[7].id)

    assert told.rule_id == "GA-636"
    assert [button.title for button in told.buttons] == [
        "15/10 S/ 112.80",
        *(f"15/10 S/ 112.80 {number}" for number in range(2, 9)),
        "Ninguno de esos",
        "No es un gasto",
    ]
    assert {button.description for button in told.buttons[:8]} == {
        "15/10/2026 · Banco A · PEN: COMPRA POS RESTAURANTE"
    }
    assert told.buttons[7].id == f"gas_capline_{invoice_id}_BA-PEN:2026-10:8"
    assert _sent_as(channel, told) == (_many(channel), 10)
    _check_limits(channel, told)
    assert _rules(category) == ["GA-661"]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_the_middle_page_of_the_open_lines_fits_the_channel(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-G65, R-K16: seventeen open lines, none of which pays the receipt: the second page of GA-640 has
    eight rows, "Más" and "Volver", the ten rows a WhatsApp list holds; a tap on one of its rows on the
    channel asks to confirm that payment, GA-642."""
    world = _world(db_pool, tmp_path, channel)
    await world.statement(*(f"{soles}.00" for soles in range(1, 18)))
    await world.waiting(currency="PEN")
    [told] = await world.capture_task()

    first = await world.chat.press(_pressed(told, CHOOSE))
    middle = await world.chat.press(_button(first, MORE))
    page = await world.queued("GA-640")
    confirm = await world.chat.press(page.buttons[0].id)

    assert (_rules(first), _rules(middle)) == (["GA-640"], ["GA-640"])
    assert [button.title for button in page.buttons] == [
        *(f"15/10 S/ {soles}.00" for soles in range(9, 1, -1)),
        MORE,
        BACK,
    ]
    _check_limits(channel, page)
    assert _rules(confirm) == ["GA-642"]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_the_tip_offer_fits_the_channel_and_its_tap_writes_the_tip(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-G66, R-K16: a payment of 135.36 picked by hand for a receipt of 112.80: GA-643 with "Es
    propina"; its tap on the channel answers GA-645 with the S/ 22.56."""
    world = _world(db_pool, tmp_path, channel)
    await world.vendor()
    await world.statement("135.36")
    await world.waiting(currency="PEN")
    [told] = await world.capture_task()
    listed = await world.chat.press(_pressed(told, CHOOSE))
    confirm = await world.chat.press(listed[-1].buttons[0].id)
    opened = await world.chat.press(_button(confirm, "Registrar"))
    offer = await world.queued("GA-643")

    done = await world.chat.press(offer.buttons[0].id)

    assert {"GA-617", "GA-643"} <= set(_rules(opened))
    assert [button.title for button in offer.buttons] == ["Es propina"]
    assert "Si los S/ 22.56 de más son propina" in offer.text
    _check_limits(channel, offer)
    assert _rules(done) == ["GA-645"]
    assert done[-1].text.endswith("queda con S/ 22.56 de propina.")


@pytest.mark.parametrize("channel", CHANNELS)
async def test_the_first_page_of_the_open_lines_with_the_other_currency_fits_the_channel(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-G67, R-K16: nine open soles lines and a dollar account: the first page of GA-640 has eight rows,
    "Más" and "Pagos en otra moneda", the ten rows a WhatsApp list holds. With no open dollar line its tap
    on the channel answers GA-650, with "Volver"."""
    world = _world(db_pool, tmp_path, channel)
    world.chat.erp_modules["bank"] = {"accounts": [ACCOUNT, DOLLAR_ACCOUNT]}
    await world.statement(*(f"{soles}.00" for soles in range(1, 10)))
    invoice_id = await world.waiting(currency="PEN")
    [told] = await world.capture_task()

    first = await world.chat.press(_pressed(told, CHOOSE))
    page = await world.queued("GA-640")
    none = await world.chat.press(_pressed(page, OTHER_CURRENCY))
    empty = await world.queued("GA-650")

    assert (_rules(first), _rules(none)) == (["GA-640"], ["GA-650"])
    assert [button.title for button in page.buttons] == [
        *(f"15/10 S/ {soles}.00" for soles in range(9, 1, -1)),
        MORE,
        OTHER_CURRENCY,
    ]
    assert page.buttons[-1].id == f"gas_capother_{invoice_id}_0"
    _check_limits(channel, page)
    assert [button.title for button in empty.buttons] == [BACK]
    _check_limits(channel, empty)


@pytest.mark.parametrize("channel", CHANNELS)
async def test_the_pages_of_the_other_currency_and_its_confirmation_fit_the_channel(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-G67, R-K16: seventeen open dollar lines for a receipt in soles: the first and the middle page of
    GA-649 have eight rows, "Más" and "Volver"; a tap on a row of the middle page on the channel asks to
    confirm that payment, GA-651, with "Registrar" and "Volver"."""
    world = _world(db_pool, tmp_path, channel)
    world.chat.erp_modules["bank"] = {"accounts": [ACCOUNT, DOLLAR_ACCOUNT]}
    await world.statement("50.00")
    await world.statement(*(f"{dollars}.00" for dollars in range(1, 18)), code="BA-USD")
    invoice_id = await world.waiting(currency="PEN")
    [told] = await world.capture_task()
    chosen = await world.chat.press(_pressed(told, CHOOSE))

    first = await world.chat.press(_button(chosen, OTHER_CURRENCY))
    first_page = await world.queued("GA-649")
    middle = await world.chat.press(_button(first, MORE))
    middle_page = await world.queued("GA-649")
    confirm = await world.chat.press(middle_page.buttons[0].id)
    asked = await world.queued("GA-651")

    assert (_rules(first), _rules(middle), _rules(confirm)) == (["GA-649"], ["GA-649"], ["GA-651"])
    for page, dollars in ((first_page, range(1, 9)), (middle_page, range(9, 17))):
        assert [button.title for button in page.buttons] == [
            *(f"15/10 USD {amount}.00" for amount in dollars),
            MORE,
            BACK,
        ]
        assert {button.description for button in page.buttons[:8]} == {
            "15/10/2026 · Banco A · USD: COMPRA POS RESTAURANTE"
        }
        _check_limits(channel, page)
    assert middle_page.buttons[0].id == f"gas_capxline_{invoice_id}_BA-USD:2026-10:9"
    assert [(button.id, button.title) for button in asked.buttons] == [
        (f"gas_capcross_{invoice_id}_BA-USD:2026-10:9", "Registrar"),
        (f"gas_capother_{invoice_id}_0", BACK),
    ]
    assert "en Banco A · USD: otra moneda, a un cambio de 12.533 soles por dólar." in asked.text
    _check_limits(channel, asked)
