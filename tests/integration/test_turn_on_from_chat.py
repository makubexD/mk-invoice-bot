"""R-A32, R-A33, R-A34: ``bank`` and ``expenses`` set up and switched on from the chat work after the restart.

The app's own module control, seam builders and module factories run, put together as the app's startup
does; Google, the channel's files and the secret store are faked. No real account, RUC or document is used.
"""

import itertools
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import httpx
import pytest
import pytest_asyncio
from code_key import CODE_KEY
from fastapi import FastAPI

from bank_pdfs import month_lines_of, statement_pdf
from integration.admin_chat import Chat, Pool
from integration.catalog_db import catalog_fake_sunat, clear_catalog
from integration.expenses_db import clear_expenses
from integration.expenses_fakes import FakeFolders, FakeMedia, FakeReader, FakeSheet
from integration.settings_shop import EXAMPLE_CONFIG
from invoicebot import app
from invoicebot.channels.base import Attachment, InboundMessage, OutboundMessage
from invoicebot.config.loader import load_config
from invoicebot.config.models import Config, Google
from invoicebot.erp_seams import SeamInputs
from invoicebot.kernel.files import FileText
from invoicebot.kernel.module_control import SunatFacts
from invoicebot.kernel.storage import FileFacts
from invoicebot.kernel.wiring import ModuleDeps, erp_wiring
from invoicebot.modules import AVAILABLE
from invoicebot.modules.bank.coverage import last_closed
from invoicebot.modules.bank.names import month_name
from invoicebot.pdfunlock.unlock import HelperUnlocker
from invoicebot.queue.outbox import OutboxSender
from invoicebot.secrets import SecretStore
from invoicebot.settings import Settings

pytestmark = [pytest.mark.asyncio(loop_scope="session"), pytest.mark.usefixtures("empty_settings")]

_ROOT = "folderEECC000000000000"
_INVOICES = "folderFACT000000000000"
_BOOK = "sheetBOOK0000000000000"
_COPY = "sheetCOPY0000000000000"
_PASSWORD = "clave-a"  # noqa: S105  # synthetic, opens only the PDF built here
_PROOF = b"proof"
_SPREADSHEET = "https://docs.google.com/spreadsheets/d/{}/edit"
_FOLDER = "https://drive.google.com/drive/folders/{}"
_TABLES = ("outbox", "k_grants", "k_audit", "k_focus", "k_people")
_IDS = itertools.count(1)


class _Control(app._AppModuleControl):
    """The app's control with Google answered here; the test restarts the bot itself."""

    async def look(self, account: str, file_id: str) -> FileFacts | None:
        return FileFacts("Archivo", is_folder=file_id.startswith("folder"), owned=True, writable=True)

    async def tabs(self, account: str, spreadsheet_id: str) -> Sequence[str]:
        return ("2026",)

    async def copy_tab_refusal(self, account: str, tx: Any, spreadsheet_id: str, tab: str) -> str | None:
        return None

    def restart(self) -> None:
        pass


class _Passwords:
    """The secret store as the PDF unlocker reads it: it holds ``bank_a`` and nothing else."""

    def scoped(self, _adapter: str, names: set[str]) -> "_Passwords":
        assert names <= {"bank_a"}, names
        return self

    def get(self, name: str) -> str:
        assert name == "bank_a", name
        return _PASSWORD


@dataclass
class _Bot:
    """The owner's chat with a bot that is rebuilt at each restart, as the app builds it."""

    pool: Pool
    config_dir: Path
    cfg: Config
    folders: FakeFolders
    sheet: FakeSheet
    media: FakeMedia
    http: httpx.AsyncClient
    chat: Chat | None = None
    last: Sequence[OutboundMessage] = ()
    #: Starts every message id, so a rehearsal that imports this module twice cannot repeat one.
    id_prefix: str = "turn-on-"

    async def restart(self) -> None:
        """Build the modules from ``erp.yaml`` and the stored choices."""
        choices = await app._module_choices(self.pool, self.config_dir)
        sunat = catalog_fake_sunat()
        settings = Settings.model_construct(
            config_path=self.config_dir / "config.yaml", data_dir=self.config_dir
        )

        def no_tokens(account: str) -> Any:
            return self.token_source(account)

        facts = SunatFacts(real=False, paid=False, starts=True)
        control = _Control(FastAPI(), self.cfg, settings, sunat, self.http, no_tokens, ("bank_a",), facts)
        bare = ModuleDeps(
            sunat,
            self.cfg.owner.ruc,
            media=self.media,
            data_dir=self.config_dir,
            choices=choices,
            control=control,
        )
        erp = app._erp_in_use(self.config_dir, choices)
        seams = SeamInputs(self.cfg, self.config_dir, self.http, no_tokens, ("env",), erp)
        deps = app._module_deps(bare, seams, cast(SecretStore, _Passwords()))
        if deps.folders is not None:
            deps = replace(deps, folders=self.folders)
        if deps.pdf_unlocker is not None:
            # The app's own unlocker, with its passwords; only the sandbox around the helper is dropped.
            unlocker = cast(HelperUnlocker, deps.pdf_unlocker)
            deps = replace(deps, pdf_unlocker=replace(unlocker, helper_prefix=()))
        if deps.sheets is not None:
            reader = FakeReader({_PROOF: FileText("Monto: S/ 300.00\nFecha: 07/12/2026\nPara: GRIFO SUR")})
            deps = replace(deps, sheets=self.sheet, reader=reader, mail=None)
        deps = self.tune(deps)
        wiring = await erp_wiring(
            self.pool, self.config_dir, self.cfg, AVAILABLE, code_key=CODE_KEY, deps=deps
        )
        assert wiring is not None
        self.chat = Chat(
            self.pool, wiring.front_door, "telegram", person=self.cfg.owner.profile, role="owner"
        )

    def token_source(self, _account: str) -> Any:
        """The Google sign-in of an account: none here, as before its first sign-in."""
        return None

    def tune(self, deps: ModuleDeps) -> ModuleDeps:
        """Where a rehearsal of another module swaps in its own fakes; here the deps as built."""
        return deps

    async def say(self, text: str = "", button_id: str | None = None) -> Sequence[OutboundMessage]:
        return await self._deliver(text=text, button_id=button_id)

    async def press(self, title: str) -> Sequence[OutboundMessage]:
        found = [b.id for m in self.last for b in m.buttons if b.title == title]
        assert found, f"no button {title!r} in {[m.text for m in self.last]}"
        return await self.say(button_id=found[0])

    async def send_file(self, mime: str, data: bytes) -> Sequence[OutboundMessage]:
        ref = f"file-{next(_IDS)}"
        self.media.put(ref, data, mime, ref)
        kind = "pdf" if mime == "application/pdf" else "photo"
        return await self._deliver(
            attachments=[Attachment(kind=kind, media_ref=ref, mime=mime, size=len(data))]
        )

    async def _deliver(self, **content: Any) -> Sequence[OutboundMessage]:
        """Deliver one message and return what it answered, the work after its commit included."""
        assert self.chat is not None
        message = InboundMessage(
            channel="telegram",
            external_id=f"{self.id_prefix}{next(_IDS)}",
            profile_id=self.chat.person,
            sender_role="owner",
            received_at=datetime.now(UTC),
            **content,
        )
        before = len(self.chat.fake.sent)
        async with self.pool.connection() as conn:
            assert await self.chat.front_door(conn, message)
        await self.chat.settle()
        await OutboxSender(self.pool, {"telegram": self.chat.fake.transport()}).send_pending()
        self.last = self.chat.fake.sent[before:]
        return self.last

    async def module_card(self, name: str) -> None:
        await self.say("/admin")
        await self.press("Módulos")
        await self.press(name)

    async def datos(self, module: str, field: str, *answers: str) -> None:
        """Set one "Datos" field: each answer is a button's title, or else it is typed."""
        await self.module_card(module)
        await self.press("Datos")
        await self.press(field)
        for answer in answers:
            titles = [b.title for m in self.last for b in m.buttons]
            await (self.press(answer) if answer in titles else self.say(answer))
        await self.press("Guardar")

    async def switch_on(self, module: str) -> None:
        await self.module_card(module)
        await self.press("Encender")
        await self.press("Confirmar")
        await self.restart()
        await self.module_card(module)
        assert self.last[0].rule_id == "AD-611", self.last[0].text

    async def set_up_bank(self, first_month: str = "2026-11") -> None:
        """Do what turn-on step 3 does in the chat."""
        await self.datos("Estados de cuenta", "Cuenta Google", "owner")
        await self.datos("Estados de cuenta", "Carpeta de estados", _FOLDER.format(_ROOT))
        await self.datos(
            "Estados de cuenta",
            "Nueva cuenta",
            "BA-PEN",
            "Banco A",
            "PEN",
            "1234",
            "Banco A",
            "Soles",
            "Nombre del mes",
            first_month,
            "BA",
            "bank_a",
        )
        await self.switch_on("Estados de cuenta")


@pytest_asyncio.fixture(loop_scope="session")
async def bot(db_pool: Pool, tmp_path: Path) -> AsyncIterator[_Bot]:
    """A bot with only ``admin`` on and one signed-in Google account."""
    async with db_pool.connection() as conn:
        await clear_expenses(conn)
        await clear_catalog(conn)
        for table in _TABLES:
            await conn.execute(f"DELETE FROM {table}")  # noqa: S608  fixed table names above
    (tmp_path / "erp.yaml").write_text("enabled: [admin]\n", encoding="utf-8")
    cfg = load_config(EXAMPLE_CONFIG).model_copy(
        update={"google": Google(client_id="x", accounts={"owner": "o@example.com"})}
    )
    folders = FakeFolders(_ROOT)
    folders.add_top_folder(_INVOICES)
    transport = httpx.MockTransport(lambda _: httpx.Response(500))
    async with httpx.AsyncClient(transport=transport) as http:
        bot = _Bot(db_pool, tmp_path, cfg, folders, FakeSheet(), FakeMedia(), http)
        await bot.restart()
        yield bot
    async with db_pool.connection() as conn:
        await clear_expenses(conn)
        await clear_catalog(conn)
        await conn.execute("DELETE FROM outbox")
        await conn.execute("DELETE FROM channel_windows WHERE recipient = %s", (cfg.owner.profile,))


async def test_bank_switched_on_from_the_chat_files_a_statement(bot: _Bot) -> None:
    """R-G33: the account typed in the chat, with its password's name, files its PDF."""
    # The last closed month on the clock the bank reads, so that it is the only one missing.
    year, month = last_closed(datetime.now(UTC), bot.cfg.owner.timezone)
    await bot.set_up_bank(f"{year}-{month:02d}")
    await bot.say("/admin")
    await bot.press("Estados de cuenta")

    lines = month_lines_of("1234", "SOLES", month_name(month).upper(), year)
    pdf = statement_pdf(lines, password=_PASSWORD)
    [answer] = await bot.send_file("application/pdf", pdf)

    assert answer.rule_id == "BA-011"
    assert f"{year}-{month:02d}_BA-PEN_PEN_1234.pdf" in answer.text


async def test_expenses_switched_on_after_bank_writes_the_book_row(bot: _Bot) -> None:
    """R-G15: after the second restart a new expense lands in the book under the bank's code."""
    await bot.set_up_bank()
    await bot.datos("Gastos", "Correo de facturas", "owner")
    await bot.datos("Gastos", "Carpeta de facturas", _FOLDER.format(_INVOICES))
    await bot.datos("Gastos", "Libro de gastos", _SPREADSHEET.format(_BOOK), "2026")
    await bot.datos("Gastos", "Copia contable", _SPREADSHEET.format(_COPY), "2026")
    await bot.switch_on("Gastos")

    await bot.say("/gastos")
    await bot.press("Nuevo gasto")
    await bot.send_file("image/jpeg", _PROOF)
    await bot.press("Sin RUC")
    await bot.say("GRIFO SUR")
    await bot.press("Otra categoría")
    await bot.press("Combustible")

    [row] = await bot.sheet.read(_BOOK, "2026", 7, 7, "A", "E")
    assert row[:3] == ["BA", "07/12/2026", "(01_GRIFO SUR) -- FACTURA PENDIENTE"]
