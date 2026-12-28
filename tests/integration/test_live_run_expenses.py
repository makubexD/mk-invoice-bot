"""The "Gastos" script of docs/manual/live-run.md played end to end on fakes (R-G1 to R-G23).

One walk per channel goes from ``/gastos`` to the settings screens on one Drive, one book and one
mailbox, so every check reads what the earlier steps wrote. Wrong turns are tests of their own.
"""

from __future__ import annotations

import re
from collections.abc import AsyncIterator
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest
import pytest_asyncio

from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    CHANNELS,
    OWNER,
    SENDER,
    CatalogChat,
    Channel,
    Replies,
    clean_catalog_chat,
)
from integration.catalog_db import COMPANY_RUC, catalog_fake_sunat
from integration.expenses_db import add_party, clear_expenses, set_missing_route
from integration.expenses_fakes import SETTINGS, FakeFolders, FakeMedia, FakeReader, FakeSheet
from integration.test_expenses_after import Pool, _World
from integration.test_expenses_channels import FACTORIES, _button
from integration.test_expenses_invoices import _Mail
from integration.test_kernel_capture_lookup import (  # noqa: F401  clean is autouse: it drops _invoice's rows
    _RUC,
    _invoice,
    clean,
)
from integration.test_kernel_summary import _sent, _services
from invoicebot.channels.base import OutboundMessage
from invoicebot.kernel.daily import DailySettings
from invoicebot.kernel.files import FileText
from invoicebot.kernel.summary import Summary
from invoicebot.kernel.wiring import ModuleDeps

pytestmark = pytest.mark.asyncio(loop_scope="session")

_TZ = ZoneInfo("America/Lima")
_BOOK = ("book-sheet-id", "2026")
_COPY = ("copy-sheet-id", "2026")
_ACCOUNT = {"code": "BA-PEN", "name": "Banco A", "currency": "PEN", "sheet_code": "A S/"}
_PROOF = b"payment proof"
_SECOND_PROOF = b"second payment proof"
_SCAN = b"%PDF-1.4 scanned invoice"
_PENDING = "(01_Grifo Sur) -- FACTURA PENDIENTE"
_FILED = "(01_Grifo Sur) -- F001-123"


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def _no_expenses(db_pool: Pool) -> AsyncIterator[None]:
    """GA-018 is asked for at once here (R-Q3); the default summary is its own test."""
    async with db_pool.connection() as conn:
        await clear_expenses(conn)
        await set_missing_route(conn, "now")
    yield
    async with db_pool.connection() as conn:
        await clear_expenses(conn)
        await set_missing_route(conn, None)


class _At:
    """The kernel's task context with the clock at ``when``."""

    def __init__(self, task: Any, when: datetime) -> None:
        self._task = task
        self._when = when

    def now(self) -> datetime:
        return self._when

    def __getattr__(self, name: str) -> Any:
        return getattr(self._task, name)


def _today() -> date:
    return datetime.now(_TZ).date()


def _next_month(day: int) -> datetime:
    """``day`` of next month at 15:00 UTC: the walk's month is checked from day 3, not before."""
    return datetime.combine(
        (_today().replace(day=1) + timedelta(days=32)).replace(day=day), datetime.min.time(), UTC
    ) + timedelta(hours=15)


@dataclass
class _Company:
    """The Drive, book and mailbox one walk writes to, and the chats that use them."""

    pool: Pool
    tmp_path: Path
    folders: FakeFolders = field(default_factory=lambda: FakeFolders("root"))
    sheet: FakeSheet = field(default_factory=FakeSheet)
    mail: _Mail = field(default_factory=_Mail)

    def chat(self, channel: Channel, *, sender: str = OWNER, on: bool = True) -> CatalogChat:
        paid_on = f"{_today():%d/%m/%Y}"
        for data, amount in ((_PROOF, "1,200.00"), (_SECOND_PROOF, "80.00")):
            self.mail.texts[data] = FileText(f"Monto: S/ {amount}\nFecha: {paid_on}\nPara: GRIFO SUR")
        deps = ModuleDeps(
            sunat=catalog_fake_sunat(),
            company_ruc=COMPANY_RUC,
            folders=self.folders,
            sheets=self.sheet,
            reader=FakeReader(self.mail.texts),
            media=FakeMedia(),
            data_dir=self.tmp_path,
            mail=self.mail,
        )
        chat = CatalogChat(self.pool, self.tmp_path, channel, factories=FACTORIES, deps=deps, sender=sender)
        if on:
            chat.erp_modules = {"expenses": SETTINGS, "bank": {"accounts": [_ACCOUNT]}}
        return chat

    async def task(self, chat: CatalogChat, name: str, when: datetime) -> list[OutboundMessage]:
        """Run the module's ``daily`` or ``periodic`` task at ``when``; return what it queued."""
        tasks = getattr(await chat.module("expenses"), name)
        [found] = [each for each in tasks if name == "daily" or each.key == "sync"]
        world = _World(self.pool, self.tmp_path, self.folders, self.sheet)
        return await world.run(chat, lambda task: found.run(_At(task, when)))

    def files(self, path: str) -> dict[str, bytes]:
        return self.folders.files_in(self.folders.mkdir(f"root/{_today():%Y/%m}/Compras - Pagos/{path}"))

    def concepts(self, key: tuple[str, str] = _BOOK) -> list[Any]:
        return [row[2] for _, row in sorted(self.sheet.grid.get(key, {}).items()) if len(row) > 2 and row[2]]


async def _company(pool: Pool, tmp_path: Path) -> _Company:
    """The script's precondition: a supplier with a RUC, and the module on."""
    async with pool.connection() as conn:
        await add_party(conn, "Grifo Sur", ruc=_RUC)
    return _Company(pool, tmp_path)


def _rules(sent: list[Any]) -> list[str | None]:
    return [message.rule_id for message in sent]


def _titles(replies: Replies) -> list[str]:
    return [button.title for button in replies[-1].buttons]


async def _menu(chat: CatalogChat, title: str) -> Replies:
    return await chat.press(_button(await chat.send("/gastos"), title))


async def _pick_category(chat: CatalogChat, asked: Replies) -> Replies:
    """A payee's first category is the one on the list, or under "Otra categoría" when it is a favourite."""
    if "Combustible" not in _titles(asked):
        asked = await chat.press(_button(asked, "Otra categoría"))
    return await chat.press(_button(asked, "Combustible"))


async def _new_expense(chat: CatalogChat, proof: bytes, *, again: bool = False) -> Replies:
    """Send a proof through "Nuevo gasto" and pick a category."""
    await _menu(chat, "Nuevo gasto")
    asked = await chat.send_file("proof.jpg", "image/jpeg", proof)
    if again:  # the payee has an expense waiting for its invoice (R-G75)
        assert _rules(asked) == ["GA-705"]
        asked = await chat.press(_button(asked, "No, es otro gasto"))
    else:
        assert "GA-705" not in _rules(asked)
    return await _pick_category(chat, asked)


async def _first_payment(company: _Company, chat: CatalogChat) -> None:
    """live-run #1 to #4, #6 to #8 (R-G3, R-G4, R-G8 to R-G10, R-G15, R-G18): GA-001, 002, 003, 008."""
    menu = await chat.send("/gastos")
    assert _rules(menu) == ["GA-001"]
    assert _titles(menu) == ["Nuevo gasto", "Pendientes (0)", "Buscar gasto", "Fila pendiente", "Salir"]
    asked_for_proof = await chat.press(_button(menu, "Nuevo gasto"))
    assert _rules(asked_for_proof) == ["GA-002"]

    asked = await chat.send_file("proof.jpg", "image/jpeg", _PROOF)
    assert asked.texts_with("GA-003") == [
        "Gastos\nTransferencia de S/ 1,200.00 a Grifo Sur. ¿En qué categoría?"
    ]
    done = await _pick_category(chat, asked)

    [saved] = done.texts_with("GA-008")
    assert f"Facturas/{_today():%Y/%m}/Compras - Pagos/01_Grifo Sur -- FACTURA PENDIENTE" in saved
    assert saved.endswith(_PENDING)
    assert company.files("01_Grifo Sur -- FACTURA PENDIENTE/Comprobantes") == {"Pago_01.jpg": _PROOF}
    row = company.sheet.grid[_BOOK][7]
    assert row[:3] == ["A S/", f"{_today():%d/%m/%Y}", _PENDING]
    assert Decimal("1200.00") in row[3:7]
    await company.task(chat, "periodic", datetime.now(UTC))
    assert company.concepts(_COPY) == [_PENDING]


async def _card_and_invoice(company: _Company, chat: CatalogChat) -> None:
    """live-run #9 to #12 (R-G10 to R-G13, R-G16, R-G22): the card, "Adjuntar", GA-014 and the search."""
    listed = await _menu(chat, "Pendientes (1)")
    shown = " ".join([listed[-1].text, *_titles(listed)])
    found_number = re.search(r"G-\d{4}-\d{2}-\d+", shown)
    assert found_number is not None, listed
    number = found_number.group()
    card = await chat.press(next(b.id for b in listed[-1].buttons if number in b.title))
    assert card[-1].rule_id == "GA-009"
    assert "Factura: falta" in card[-1].text
    assert "Falta:" not in card[-1].text  # "Falta:" lists only the other documents
    assert _titles(card) == [
        "Registrar pago",
        "Adjuntar",
        "Cambiar categoría",
        "Marcar sin factura",
        "Unir con otro gasto",
        "Falta un documento",
        "Volver",
    ]

    kinds = await chat.press(_button(card, "Adjuntar"))
    assert _titles(kinds) == [
        "Factura",
        "Guía",
        "Cotización",
        "Constancia de pago",
        "Otro documento",
        "Volver",
    ]
    assert _rules(await chat.press(_button(kinds, "Factura"))) == ["GA-011"]
    assert _rules(await chat.send_file("scan.pdf", "application/pdf", _SCAN)) == ["GA-012"]
    assert _rules(await chat.send("F001-123")) == ["GA-013"]
    filed = await chat.send("1200")

    assert _rules(filed) == ["GA-014"]
    assert filed[0].text.endswith(
        f"\nFactura F001-123 guardada. La fila del libro de bancos ahora dice:\n{_FILED}"
    )
    assert company.concepts() == [_FILED]
    assert company.files("01_Grifo Sur")["Factura_F001-123.pdf"] == _SCAN

    for term in ("1", number):
        await _menu(chat, "Buscar gasto")
        found = await chat.send(term)
        assert found[-1].rule_id == "GA-009", (term, found)


async def _mail_invoice(company: _Company, chat: CatalogChat) -> str:
    """live-run #13, #14 (R-G20, R-G21): the reminder, GA-020 from the mailbox and the pick."""
    done = await _new_expense(chat, _SECOND_PROOF)
    assert _rules(done) == ["GA-008"]
    company.mail.deliver(total="80.00")
    company.mail.messages[-1] = replace(company.mail.messages[-1], received=_today())

    sent = await company.task(chat, "daily", _next_month(1))

    assert sorted(_rules(sent)) == ["GA-018", "GA-020"]
    reminder = next(m for m in sent if m.rule_id == "GA-018")
    assert reminder.text.startswith("Gastos\nGastos con documentos pendientes: 1\n")
    assert [b.title for b in reminder.buttons] == ["Ver pendientes"]
    question = next(m for m in sent if m.rule_id == "GA-020")
    assert "Del correo (revisa quién lo envió):\nF001-5: someone@example․com «Su factura»" in question.text
    picked = await chat.press(next(b.id for b in question.buttons if "F001-5" in b.id))
    assert _rules(picked) == ["GA-019"]
    assert company.concepts()[1].endswith("-- F001-5")
    await company.task(chat, "periodic", datetime.now(UTC))  # the next sync drops the folder's ending
    assert "Factura_F001-5.pdf" in company.files("02_Grifo Sur")
    assert await company.task(chat, "daily", _next_month(1)) == []
    return company.concepts()[1]


async def _checks(company: _Company, chat: CatalogChat, mailed_concept: str) -> None:
    """live-run #15, #16 (R-G17, R-G19): GA-021 for a row deleted by hand, then GA-023 and its list."""
    company.folders.mkdir(f"root/{_today():%Y/%m}/Compras - Pagos/09_A mano")
    rows = company.sheet.grid[_BOOK]
    gone = next(number for number, row in rows.items() if row[2] == mailed_concept)
    rows[gone] = []

    read = await company.task(chat, "daily", _next_month(1))

    assert _rules(read) == ["GA-021"]
    assert mailed_concept in read[0].text
    assert mailed_concept not in company.concepts()

    checked = await company.task(chat, "daily", _next_month(3))

    check = next(m for m in checked if m.rule_id == "GA-023")
    assert "\nCarpeta y libro de bancos:\n✓ 1 gasto con su fila\n" in check.text
    assert "PENDIENTE y tiene PDF" not in check.text
    listed = await chat.press(next(b.id for b in check.buttons if b.title.startswith("Ver los ")))
    assert _rules(listed) == ["GA-037"]


async def _admin_screens(chat: CatalogChat) -> None:
    """live-run #17 (R-A30, R-A25): the module is on, and its two settings show under "Ajustes"."""
    modules = await chat.press(_button(await chat.send("/admin"), "Módulos"))
    card = await chat.press(_button(modules, "Gastos"))
    assert card.texts_with("AD-611") == ["Admin\nGastos: encendido."]
    settings = await chat.press(_button(await chat.send("/admin"), "Ajustes"))
    group = await chat.press(_button(settings, "Gastos"))
    shown = " ".join([group[-1].text, *_titles(group)])
    assert "Nombre del efectivo" in shown
    assert "Buscar factura: días" in shown


@pytest.mark.parametrize("channel", CHANNELS)
async def test_the_whole_script(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """live-run #1 to #4, #6 to #17 (R-G3 to R-G23): one gasto from its proof to the month check."""
    company = await _company(db_pool, tmp_path)
    chat = company.chat(channel)

    await _first_payment(company, chat)
    await _card_and_invoice(company, chat)
    mailed_concept = await _mail_invoice(company, chat)
    await _checks(company, chat, mailed_concept)
    await _admin_screens(chat)


@pytest.mark.parametrize("channel", CHANNELS)
async def test_an_unknown_name_instead_of_a_proof(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """live-run #5, #6 (R-G5, R-G8): GA-006, "Sin RUC", GA-028 and the unpaid GA-025."""
    company = await _company(db_pool, tmp_path)
    chat = company.chat(channel)
    await _menu(chat, "Nuevo gasto")

    unknown = await chat.send("Taxi Lima")
    name = await chat.press(_button(unknown, "Sin RUC"))
    categories = await chat.send("Taxi Lima")
    done = await _pick_category(chat, categories)

    assert _rules(unknown) == ["GA-006"]
    assert _rules(name) == ["GA-028"]
    assert _rules(categories) == ["GA-007"]
    assert _rules(done) == ["GA-025"]
    assert company.concepts() == []


@pytest.mark.parametrize("channel", CHANNELS)
async def test_leaving_and_retries_change_nothing(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """live-run #2, #12 edges (R-G6, R-G22): "Salir", a channel retry and a search with no match."""
    company = await _company(db_pool, tmp_path)
    chat = company.chat(channel)
    left = await _menu(chat, "Salir")
    assert not any(rule and rule.startswith("GA-") for rule in _rules(left))
    after = await chat.send_file("proof.jpg", "image/jpeg", _PROOF)
    assert not any(rule and rule.startswith("GA-") for rule in _rules(after))

    await _new_expense(chat, _PROOF)
    assert await chat.redeliver() == []
    assert company.concepts() == [_PENDING]
    await _menu(chat, "Buscar gasto")
    assert (await chat.send("zzz")).texts_with("GA-017") == ['Gastos\nNo encontré gastos con "zzz".']


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_person_without_gastos_gets_no_menu(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """live-run #1 edge (R-G23): ``compras`` alone opens nothing."""
    company = await _company(db_pool, tmp_path)

    replies = await company.chat(channel, sender=SENDER).send("/gastos")

    assert "GA-001" not in _rules(replies)


@pytest.mark.parametrize("channel", CHANNELS)
async def test_the_module_off_opens_no_menu(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """live-run #17 edge (R-G1): without its section the module is not built."""
    company = await _company(db_pool, tmp_path)

    replies = await company.chat(channel, on=False).send("/gastos")

    assert "GA-001" not in _rules(replies)


async def _daily_summary(pool: Pool, chat: CatalogChat, when: datetime) -> str:
    """The kernel's daily summary of the walk's modules, sent to the owner; return its text."""
    door = chat._intake.front_door  # type: ignore[union-attr]  # ready() builds the intake
    assert door is not None
    registry = door.registry
    daily = DailySettings(OWNER, lambda: when, timedelta(minutes=120))
    await Summary(registry, pool, registry.texts, _services(registry), daily).tick()
    return str((await _sent(pool, OWNER))[-1]["text"])


@pytest.mark.parametrize("channel", CHANNELS)
async def test_the_reminder_waits_for_the_summary_by_default(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """live-run #14 edge (R-Q3, R-Q5): on the default route GA-018 gives way to GA-040, GA-039."""
    async with db_pool.connection() as conn:
        await set_missing_route(conn, None)
        await conn.execute("DELETE FROM k_notice_sent")
    company = await _company(db_pool, tmp_path)
    chat = company.chat(channel)
    await _new_expense(chat, _PROOF)

    sent = await company.task(chat, "daily", _next_month(1))
    one = await _daily_summary(db_pool, chat, _next_month(1))
    await _new_expense(chat, _SECOND_PROOF, again=True)
    two = await _daily_summary(db_pool, chat, _next_month(2))

    assert "GA-018" not in _rules(sent)
    assert "1 gasto sin documento." in one
    assert "2 gastos sin documento." in two


@pytest.mark.parametrize("channel", CHANNELS)
async def test_an_amount_the_proof_does_not_give_is_asked(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """live-run #3 edge (R-G4): GA-004 asks for the unread amount, and the typed one is saved."""
    company = await _company(db_pool, tmp_path)
    chat = company.chat(channel)
    company.mail.texts[b"no amount"] = FileText(f"Fecha: {_today():%d/%m/%Y}\nPara: GRIFO SUR")
    await _menu(chat, "Nuevo gasto")

    asked = await chat.send_file("proof.jpg", "image/jpeg", b"no amount")
    category = await chat.send("S/ 50")
    done = await _pick_category(chat, category)

    assert asked.texts_with("GA-004") == ["Gastos\nNo pude leer el monto en la constancia. Escribe el dato."]
    assert _rules(category) == ["GA-003"]
    assert _rules(done) == ["GA-008"]
    assert Decimal("50") in company.sheet.grid[_BOOK][7][3:7]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_two_accounts_of_the_currency_ask_which_one_paid(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """live-run #4 edge (R-G7): GA-005, and the book row takes the picked account's code."""
    company = await _company(db_pool, tmp_path)
    chat = company.chat(channel)
    other = {**_ACCOUNT, "code": "BB-PEN", "name": "Banco B", "sheet_code": "B S/"}
    chat.erp_modules = {"expenses": SETTINGS, "bank": {"accounts": [_ACCOUNT, other]}}
    await _menu(chat, "Nuevo gasto")

    asked = await chat.send_file("proof.jpg", "image/jpeg", _PROOF)
    category = await chat.press(next(b.id for b in asked[-1].buttons if "Banco B" in b.title))
    done = await _pick_category(chat, category)

    assert _rules(asked) == ["GA-005"]
    assert len(asked[-1].buttons) == 3  # the two accounts and "Volver"
    assert _rules(done) == ["GA-008"]
    assert company.sheet.grid[_BOOK][7][0] == "B S/"


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_typed_ruc_with_an_unusable_name_asks_for_a_short_name(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """live-run #6 edge (R-G5, D10): GA-028 also follows a RUC when the typed name has parentheses."""
    company = await _company(db_pool, tmp_path)
    chat = company.chat(channel)
    await _menu(chat, "Nuevo gasto")

    unknown = await chat.send("Taxi (Lima)")
    asked = await chat.send("20000000001")

    assert _rules(unknown) == ["GA-006"]
    assert _rules(asked) == ["GA-028"]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_days_to_search_an_invoice_stop_at_90(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """live-run #17 edge (R-A17): GA-548 refuses 91 days and the next answer is still taken."""
    company = await _company(db_pool, tmp_path)
    chat = company.chat(channel)
    settings = await chat.press(_button(await chat.send("/admin"), "Ajustes"))
    group = await chat.press(_button(settings, "Gastos"))
    row = next(b for b in group[-1].buttons if "Buscar factura" in f"{b.title} {b.description}")
    card = await chat.press(row.id)
    await chat.press(_button(card, "Cambiar"))

    refused = await chat.send("91")
    preview = await chat.send("90")

    assert refused.texts_with("GA-548") == ["Admin\nEscribe los días, de 0 a 90."]
    assert _rules(preview) == ["AD-076"]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_one_delivered_invoice_with_the_paid_total_files_itself(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """live-run #13 edge (R-G20): capture's only candidate with the paid total is filed, with GA-019."""
    company = await _company(db_pool, tmp_path)
    chat = company.chat(channel)
    await _new_expense(chat, _PROOF)
    pdf = tmp_path / "captured.pdf"
    pdf.write_bytes(b"%PDF-captured")
    async with db_pool.connection() as conn:
        await _invoice(conn, "00000005", pdf, fecha=_today())
        await conn.execute("UPDATE invoices SET total = 1200.00, moneda = 'PEN' WHERE numero = '00000005'")

    sent = await company.task(chat, "daily", _next_month(1))

    assert _rules(sent) == ["GA-019"]
    assert company.concepts() == ["(01_Grifo Sur) -- F001-5"]
