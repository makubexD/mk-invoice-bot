"""docs/manual/live-run.md, "Correo sin atender": the script walked from the first message to the last (E9).

The mailbox, Drive and the sheets are fakes. Sending the real mail of step 1 stays in the script, marked
**[manual]**; here the watcher reads it from the fake mailbox.
"""

import re
from collections.abc import AsyncIterator, Iterator, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
import pytest_asyncio
from mail_rig import FakeMail

from integration.catalog_chat import OWNER, SENDER, CatalogChat, Channel, Replies
from integration.catalog_db import COMPANY_RUC, catalog_fake_sunat, clear_catalog
from integration.expenses_db import add_party, clear_expenses
from integration.expenses_fakes import SETTINGS, FakeFolders, FakeMedia, FakeReader, FakeSheet
from integration.inbox_chat import (
    Pool,
    _empty_inbox,  # noqa: F401  autouse
    arrive,
    buttons,
    said,
    watching,
)
from integration.test_admin_modules import _Control
from integration.test_kernel_summary import _sent, _services
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.daily import DailySettings
from invoicebot.kernel.files import FileText, MediaFile
from invoicebot.kernel.module_setup import apply
from invoicebot.kernel.setting_store import StoredSetting
from invoicebot.kernel.summary import Summary
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules import AVAILABLE

pytestmark = pytest.mark.asyncio(loop_scope="session")

CHANNELS: tuple[Channel, ...] = ("telegram", "whatsapp")
VENDOR = "facturas@grifo-ejemplo.example"
BANK_NOTICE = "avisos@banco.example"
_RUC = "20100000001"
_ACCOUNT = {"code": "BA-PEN", "name": "Banco A", "currency": "PEN", "sheet_code": "A S/"}
_BOOK = ("book-sheet-id", "2026")
_PROOF = b"payment proof"
_SECOND_PROOF = b"second payment proof"
PDF = MediaFile(b"%PDF-1.4 x", "application/pdf", "F001-123.pdf")
XML = MediaFile(b"<Invoice/>", "application/xml", "F001-123.xml")
GUIDE = MediaFile(b"%PDF-1.4 guia", "application/pdf", "guia.pdf")
PROGRAM = MediaFile(b"MZ", "application/x-msdownload", "instalar.exe")


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def _no_expenses(db_pool: Pool) -> AsyncIterator[None]:
    """No expenses or catalog rows before, none left behind; no summary counted as already sent."""
    async with db_pool.connection() as conn:
        await clear_expenses(conn)
        await clear_catalog(conn)
        await conn.execute("DELETE FROM k_notice_sent")
    yield
    async with db_pool.connection() as conn:
        await clear_expenses(conn)
        await clear_catalog(conn)


class _Switches(_Control):
    """The "Módulos" screen's port, over the modules this walk runs."""

    def in_use(self, stored: Sequence[StoredSetting]) -> ErpConfig:
        return apply(ErpConfig(enabled=("admin", "catalog", "expenses", "inbox")), stored)


@dataclass
class _Company:
    """The mailbox, Drive and book one walk writes to, and the chats that use them."""

    pool: Pool
    tmp_path: Path
    mail: FakeMail = field(default_factory=FakeMail)
    folders: FakeFolders = field(default_factory=lambda: FakeFolders("root"))
    sheet: FakeSheet = field(default_factory=FakeSheet)

    def chat(
        self, channel: Channel, *, sender: str = OWNER, expenses: bool = True, inbox: bool = True
    ) -> CatalogChat:
        paid_on = f"{datetime.now(ZoneInfo('America/Lima')):%d/%m/%Y}"
        texts = {
            proof: FileText(f"Monto: S/ {amount}\nFecha: {paid_on}\nPara: GRIFO SUR")
            for proof, amount in ((_PROOF, "1,200.00"), (_SECOND_PROOF, "80.00"))
        }
        texts[XML.data] = FileText(
            "", doc="F001-123", total=Decimal("1200.00"), currency="PEN", issuer=_RUC, kind="factura"
        )
        deps = ModuleDeps(
            sunat=catalog_fake_sunat(),
            company_ruc=COMPANY_RUC,
            company_mail=self.mail,
            folders=self.folders,
            sheets=self.sheet,
            reader=FakeReader(texts),
            media=FakeMedia(),
            data_dir=self.tmp_path,
            control=_Switches(),
        )
        names = ["admin", "catalog", "expenses", *(["inbox"] if inbox else [])]
        factories = {name: AVAILABLE[name] for name in names}
        chat = CatalogChat(self.pool, self.tmp_path, channel, factories=factories, deps=deps, sender=sender)
        if expenses:
            chat.erp_modules = {"expenses": SETTINGS, "bank": {"accounts": [_ACCOUNT]}}
        chat.erp_keys = {"mail": {"account": "company"}}
        return chat

    async def receive(
        self,
        chat: CatalogChat,
        subject: str,
        *files: MediaFile,
        sender: str = VENDOR,
        thread: str | None = None,
        verified: bool = True,
    ) -> None:
        """A mail arrives in the company mailbox and the watcher reads it."""
        sent = self.mail.add(
            thread or subject,
            subject=subject,
            sender=sender,
            attachment_names=tuple(file.name or "" for file in files),
            verified=verified,
        )
        self.mail.files[sent.id] = files
        told = len(await _sent(self.pool, OWNER))
        await arrive(chat)
        assert len(await _sent(self.pool, OWNER)) == told  # R-I4: no instant message

    def drive(self) -> list[str]:
        """Every file and empty folder under the month's "Compras - Pagos", read without creating any."""
        today = datetime.now(ZoneInfo("America/Lima"))
        top = "root"
        for name in (f"{today:%Y}", f"{today:%m}", "Compras - Pagos"):
            [top] = [item.id for item in self.folders._items[top] if item.name == name]
        return sorted(self._under(top, ""))

    def _under(self, folder_id: str, path: str) -> Iterator[str]:
        for item in self.folders._items[folder_id]:
            name = f"{path}{item.name}"
            if item.is_folder and self.folders._items[item.id]:
                yield from self._under(item.id, f"{name}/")
            else:
                yield f"{name}/" if item.is_folder else name

    def concepts(self) -> list[str]:
        return [row[2] for _, row in sorted(self.sheet.grid[_BOOK].items()) if len(row) > 2 and row[2]]


async def _company(pool: Pool, tmp_path: Path) -> _Company:
    """The script's precondition: the mailbox, the module on and a supplier with a RUC."""
    async with pool.connection() as conn:
        await add_party(conn, "Grifo Sur", ruc=_RUC)
    company = _Company(pool, tmp_path)
    company.folders.add_top_folder(SETTINGS["facturas_folder_id"])
    return company


async def _new_expense(chat: CatalogChat, proof: bytes) -> None:
    """Register an expense with no invoice through ``/gastos``."""
    menu = await chat.send("/gastos")
    await chat.press(buttons(menu)["Nuevo gasto"])
    asked = await chat.send_file("proof.jpg", "image/jpeg", proof)
    if "Combustible" not in buttons(asked):
        asked = await chat.press(buttons(asked)["Otra categoría"])
    done = await chat.press(buttons(asked)["Combustible"])
    assert done.texts_with("GA-008")


def _rules(replies: Replies) -> list[str | None]:
    return [sent.rule_id for sent in replies]


def _titles(replies: Replies) -> list[str]:
    return [button.title for button in replies[-1].buttons]


async def _open(chat: CatalogChat, number: str = "1") -> Replies:
    """``/correo`` and the card of the mail at ``number``."""
    return await chat.press(buttons(await chat.send("/correo"))[number])


async def _pick(chat: CatalogChat, card: Replies) -> Replies:
    """From a card, "Vincular a un gasto" and the first expense."""
    chosen = await chat.press(buttons(card)["Vincular a un gasto"])
    assert _rules(chosen) == ["BZ-030"]
    return await chat.press(buttons(chosen)["1"])


async def _summary(pool: Pool, chat: CatalogChat) -> str:
    """The kernel's daily summary of this walk's modules, sent to the owner; return its text."""
    door = chat._intake.front_door  # type: ignore[union-attr]  # ready() builds the intake
    assert door is not None
    registry = door.registry
    when = datetime.now(UTC).replace(hour=15) + timedelta(days=1)
    daily = DailySettings(OWNER, lambda: when, timedelta(minutes=120))
    await Summary(registry, pool, registry.texts, _services(registry), daily).tick()
    return str((await _sent(pool, OWNER))[-1]["text"])


async def _arrive_and_pick(company: _Company, chat: CatalogChat) -> Replies:
    """R-I6, R-I7, R-I10, R-I12: live-run #1 to #5, BZ-010, 020, 030, 032."""
    # 1 and 2: the mail arrives; /correo lists it, the one from before the module was on not.
    await company.receive(chat, "Factura de julio", PDF, XML)
    listed = await chat.send("/correo")
    assert _rules(listed) == ["BZ-010"]
    assert "Correo sin atender (1):" in said(listed)
    line = rf'1\. {re.escape(VENDOR.replace(".", "․"))} · "Factura de julio" · \d\d/\d\d \d\d:\d\d'
    assert re.search(line, said(listed))
    assert "Antes de encender" not in said(listed)
    assert _titles(listed) == ["1", "Ignorados"]

    # 3: the card.
    card = await chat.press(buttons(listed)["1"])
    assert _rules(card) == ["BZ-020"]
    assert "Adjuntos: F001-123․pdf, F001-123․xml" in said(card)
    assert "No pude verificar" not in said(card)
    assert _titles(card) == [
        "Vincular a un gasto",
        "Registrar como gasto",
        "Ya está visto",
        "Ignorar remitente",
        "Volver",
    ]

    # 4 and 5: the expense, then the question about the invoice.
    chosen = await chat.press(buttons(card)["Vincular a un gasto"])
    assert _rules(chosen) == ["BZ-030"]
    assert "Grifo Sur" in said(chosen)
    assert _titles(chosen) == ["1", "Volver"]
    asked = await chat.press(buttons(chosen)["1"])
    assert _rules(asked) == ["BZ-032"]
    assert _titles(asked) == ["Es la factura", "Es otro documento", "Cancelar"]
    return asked


async def _file_the_invoice(company: _Company, chat: CatalogChat, asked: Replies) -> None:
    """R-I10, R-I12: live-run #6 and #7, BZ-045, 033; the folder, the book row and the list."""
    assert company.drive() == ["01_Grifo Sur -- FACTURA PENDIENTE/Comprobantes/Pago_01.jpg"]
    done = await chat.press(buttons(asked)["Es la factura"])
    assert _rules(done)[:2] == ["BZ-045", "BZ-033"]
    assert "factura archivada" in said(done)
    assert company.drive() == [
        "01_Grifo Sur/Comprobantes/Pago_01.jpg",
        "01_Grifo Sur/F001-123.xml",
        "01_Grifo Sur/Factura_F001-123.pdf",
    ]
    assert company.concepts() == ["(01_Grifo Sur) -- F001-123"]
    assert _rules(await chat.send("/correo")) == ["BZ-011"]


async def _seen(company: _Company, chat: CatalogChat) -> None:
    """R-I8: live-run #8, "Ya está visto" on another mail, and reopening it gives BZ-042."""
    await company.receive(chat, "Estado de cuenta", sender=BANK_NOTICE)
    listed = await chat.send("/correo")
    opened = buttons(listed)["1"]
    other = await chat.press(opened)
    assert _titles(other) == ["Ya está visto", "Ignorar remitente", "Volver"]
    assert _rules(await chat.press(buttons(other)["Ya está visto"])) == ["BZ-011"]
    gone = await chat.press(opened)
    assert _rules(gone) == ["BZ-042"]
    assert _titles(gone) == ["Ver correo"]


async def _ignore_and_take_back(company: _Company, chat: CatalogChat) -> None:
    """R-I9: live-run #9, BZ-040, 041, 044, 043."""
    await company.receive(chat, "Publicidad", sender=BANK_NOTICE)
    await company.receive(chat, "Más publicidad", sender=BANK_NOTICE)
    asked = await chat.press(buttons(await _open(chat))["Ignorar remitente"])
    assert _rules(asked) == ["BZ-040"]
    assert _titles(asked) == ["Confirmar", "Cancelar"]
    emptied = await chat.press(buttons(asked)["Confirmar"])
    assert _rules(emptied) == ["BZ-011"]
    ignored = await chat.press(buttons(emptied)["Ignorados"])
    assert _rules(ignored) == ["BZ-041"]
    assert f"1. {BANK_NOTICE.replace('.', '․')}" in said(ignored)
    removed = await chat.press(buttons(ignored)["1"])
    assert _rules(removed) == ["BZ-044"]
    assert _rules(await chat.press(buttons(ignored)["1"])) == ["BZ-043"]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_the_whole_script(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-I1, R-I4, R-I13: live-run #1 to #10, every step in order, then "Módulos" and BZ-001."""
    company = await _company(db_pool, tmp_path)
    chat = company.chat(channel)
    company.mail.add("old", subject="Antes de encender", sender=VENDOR)
    await watching(chat)
    await _new_expense(chat, _PROOF)

    await _file_the_invoice(company, chat, await _arrive_and_pick(company, chat))
    await _seen(company, chat)
    await _ignore_and_take_back(company, chat)

    # 10: "Módulos", the 08:00 summary line, and somebody who is not in the admin area.
    modules = await chat.press(buttons(await chat.send("/admin"))["Módulos"])
    rows = {button.title: button.description for sent in modules for button in sent.buttons}
    assert rows["Correo sin atender"] == "encendido"
    await company.receive(chat, "Pendiente de mañana")
    assert "Correo sin atender: 1" in await _summary(db_pool, chat)
    stranger = company.chat(channel, sender=SENDER)
    assert "Pendiente de mañana" not in said(await stranger.send("/correo"))

    assert company.mail.sent == []
    assert company.mail.drafts == {}


async def test_the_list_pages_and_warns_about_an_unverified_sender(db_pool: Pool, tmp_path: Path) -> None:
    """R-I6, R-I7: live-run #2 and #3 edges, BZ-011, BZ-010 with "Más", BZ-022."""
    company = await _company(db_pool, tmp_path)
    chat = company.chat("telegram")
    await watching(chat)
    empty = await chat.send("/correo")
    assert _rules(empty) == ["BZ-011"]
    assert _titles(empty) == ["Ignorados"]

    await company.receive(chat, "Cobro dudoso", sender=BANK_NOTICE, verified=False)
    for n in range(5):
        await company.receive(chat, f"Aviso {n}")
    first = await chat.send("/correo")
    assert "Correo sin atender (6):" in said(first)
    assert _titles(first) == ["1", "2", "3", "4", "5", "Más", "Ignorados"]

    second = await chat.press(buttons(first)["Más"])
    assert "Cobro dudoso" in said(second)
    assert "No pude verificar" in said(await chat.press(buttons(second)["1"]))


async def test_another_document_and_a_later_mail_of_the_thread(db_pool: Pool, tmp_path: Path) -> None:
    """R-I10 to R-I12, E-D647: live-run #4 to #7 edges, Cancelar, a repeat, BZ-034, "A {number}", BZ-037."""
    company = await _company(db_pool, tmp_path)
    chat = company.chat("telegram")
    await watching(chat)
    await _new_expense(chat, _PROOF)
    await company.receive(chat, "Factura", PDF, XML, thread="t1")

    asked = await _pick(chat, await _open(chat))
    back = await chat.press(buttons(asked)["Cancelar"])
    assert _rules(back) == ["BZ-020"]

    asked = await _pick(chat, back)
    done = await chat.press(buttons(asked)["Es otro documento"])
    assert "sigue pendiente" in said(done)
    assert "BZ-034" in _rules(done)
    assert _rules(await chat.press(buttons(asked)["Es otro documento"])) == ["BZ-042"]
    assert company.concepts() == ["(01_Grifo Sur) -- FACTURA PENDIENTE"]
    assert company.drive() == [
        f"01_Grifo Sur -- FACTURA PENDIENTE/{name}"
        for name in ("Comprobantes/Pago_01.jpg", "F001-123.pdf", "F001-123.xml")
    ]

    await company.receive(chat, "La factura", PDF, XML, thread="t1")
    card = await _open(chat)
    assert _titles(card)[0].startswith("A G-")
    assert _titles(card)[1] == "Vincular a un gasto"
    asked = await chat.press(buttons(card)[_titles(card)[0]])
    done = await chat.press(buttons(asked)["Es la factura"])
    assert _rules(done)[:2] == ["BZ-045", "BZ-033"]
    assert company.concepts() == ["(01_Grifo Sur) -- F001-123"]

    await company.receive(chat, "Guía", GUIDE, thread="t1")
    card = await _open(chat)
    done = await chat.press(buttons(card)[_titles(card)[0]])
    assert _rules(done)[:2] == ["BZ-045", "BZ-037"]

    await company.receive(chat, "Sin más gastos", GUIDE, sender=BANK_NOTICE)
    nothing = await chat.press(buttons(await _open(chat))["Vincular a un gasto"])
    assert _rules(nothing) == ["BZ-031"]


async def test_files_that_cannot_be_kept(db_pool: Pool, tmp_path: Path) -> None:
    """R-I10: live-run #6 edge, BZ-036 when nothing can be saved, BZ-508 for what was left out."""
    company = await _company(db_pool, tmp_path)
    chat = company.chat("telegram")
    await watching(chat)
    await _new_expense(chat, _PROOF)

    await company.receive(chat, "Programa", PROGRAM)
    refused = await _pick(chat, await _open(chat))
    assert _rules(refused) == ["BZ-045", "BZ-036"]

    await company.receive(chat, "Guía y programa", GUIDE, PROGRAM)
    asked = await _pick(chat, await _open(chat))
    done = await chat.press(buttons(asked)["Es otro documento"])
    assert "No guardé: instalar․exe." in said(done)


async def test_without_gastos_or_without_the_module(db_pool: Pool, tmp_path: Path) -> None:
    """R-I10: live-run precondition edge, no "Vincular" without Gastos; no /correo without inbox."""
    company = await _company(db_pool, tmp_path)
    chat = company.chat("telegram", expenses=False)
    await watching(chat)
    await company.receive(chat, "Factura", PDF)
    assert _titles(await _open(chat)) == ["Ya está visto", "Ignorar remitente", "Volver"]

    off = company.chat("telegram", inbox=False)
    reply = await off.send("/correo")
    assert _rules(reply) == [None]  # capture's help, not an inbox screen
    assert said(reply).startswith("Envíame la foto de un comprobante")
