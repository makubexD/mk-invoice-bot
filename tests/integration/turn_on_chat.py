"""The owner's chat with a bot that is rebuilt at each restart, for the turn-on rehearsals (R-A32, R-A33).

The app's own module control, seam builders and module factories run, put together as the app's startup
does; Google, the company mailbox, the channel's files and the secret store are faked. No real account,
RUC or document is used.
"""

import itertools
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import httpx
import pytest_asyncio
from code_key import CODE_KEY
from fastapi import FastAPI

from integration.admin_chat import Chat, Pool
from integration.catalog_db import catalog_fake_sunat, clear_catalog
from integration.expenses_db import clear_expenses
from integration.expenses_fakes import FakeFolders, FakeMedia, FakeReader, FakeSheet, NewFileSheets
from integration.mail_rig import FakeMail
from integration.settings_shop import EXAMPLE_CONFIG
from invoicebot import app
from invoicebot.channels.base import Attachment, InboundMessage, OutboundMessage, SenderRole
from invoicebot.config.loader import load_config
from invoicebot.config.models import Config, Google
from invoicebot.erp_seams import LateSeams, SeamInputs
from invoicebot.kernel.files import FileText
from invoicebot.kernel.module_control import SunatFacts
from invoicebot.kernel.storage import FileFacts
from invoicebot.kernel.wiring import ErpWiring, ModuleDeps, erp_wiring
from invoicebot.modules import AVAILABLE
from invoicebot.pdfunlock.unlock import HelperUnlocker
from invoicebot.queue.outbox import OutboxSender
from invoicebot.secrets import SecretStore
from invoicebot.settings import Settings

ROOT = "folderEECC000000000000"
INVOICES = "folderFACT000000000000"
PASSWORD = "clave-a"  # noqa: S105  # synthetic, opens only the PDFs the tests build
SPREADSHEET = "https://docs.google.com/spreadsheets/d/{}/edit"
FOLDER = "https://drive.google.com/drive/folders/{}"
TABLES = ("outbox", "k_grants", "k_audit", "k_focus", "k_people")
_IDS = itertools.count(1)


@dataclass(frozen=True)
class _Control(app._AppModuleControl):
    """The app's control with Google answered here; the test restarts the bot itself."""

    #: The tabs of each spreadsheet; any other has one tab, "2026".
    sheet_tabs: Mapping[str, Sequence[str]] = field(default_factory=dict)

    async def look(self, account: str, file_id: str) -> FileFacts | None:
        return FileFacts("Archivo", is_folder=file_id.startswith("folder"), owned=True, writable=True)

    async def tabs(self, account: str, spreadsheet_id: str) -> Sequence[str]:
        return self.sheet_tabs.get(spreadsheet_id, ("2026",))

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
        return PASSWORD

    def names(self, _prefix: str) -> tuple[str, ...]:
        """No ``sunat_*`` secret: the issuer is not built (R-E48)."""
        return ()


@dataclass
class Bot:
    """The owner's chat with a bot that is rebuilt at each restart, as the app builds it."""

    pool: Pool
    config_dir: Path
    cfg: Config
    folders: FakeFolders
    sheet: FakeSheet
    media: FakeMedia
    http: httpx.AsyncClient
    #: The company mailbox, in place of Gmail.
    mail: FakeMail = field(default_factory=FakeMail)
    #: False leaves the app's own mailbox in place (a subclass that signs it out).
    fake_mail: bool = True
    #: What the file reader reads in each file the tests send.
    files: dict[bytes, FileText] = field(default_factory=dict)
    #: The tabs of each spreadsheet the owner pastes.
    sheet_tabs: dict[str, Sequence[str]] = field(default_factory=dict)
    chat: Chat | None = None
    wiring: ErpWiring | None = None
    last: Sequence[OutboundMessage] = ()

    async def restart(self) -> None:
        """Build the modules from ``erp.yaml`` and the stored choices."""
        choices = await app._module_choices(self.pool, self.config_dir)
        sunat = catalog_fake_sunat()
        settings = Settings.model_construct(
            config_path=self.config_dir / "config.yaml", data_dir=self.config_dir
        )

        def no_tokens(account: str) -> Any:
            return self.token_source(account)

        facts = SunatFacts(real=False, paid=False, starts=True, low_credits=20)
        control = _Control(
            FastAPI(),
            self.cfg,
            settings,
            sunat,
            self.http,
            no_tokens,
            ("bank_a",),
            facts,
            LateSeams(),
            None,
            self.sheet_tabs,
        )
        bare = ModuleDeps(
            sunat,
            self.cfg.owner.ruc,
            media=self.media,
            data_dir=self.config_dir,
            choices=choices,
            control=control,
        )
        seams = SeamInputs(self.cfg, self.config_dir, self.http, no_tokens, ("env",))
        built = app._erp_deps(bare, seams, cast(SecretStore, _Passwords()))
        deps = self._faked(built)
        self.wiring = await erp_wiring(
            self.pool, self.config_dir, self.cfg, AVAILABLE, code_key=CODE_KEY, deps=deps
        )
        assert self.wiring is not None
        self.chat = Chat(
            self.pool, self.wiring.front_door, "telegram", person=self.cfg.owner.profile, role="owner"
        )

    def _faked(self, deps: ModuleDeps) -> ModuleDeps:
        """Put the fakes in place of each Google seam the app built."""
        if deps.folders is not None:
            deps = replace(deps, folders=self.folders)
        if deps.sheets is not None:
            deps = replace(deps, sheets=self.sheet)
        if deps.reader is not None:
            deps = replace(deps, reader=FakeReader(self.files), mail=None)
        if deps.company_mail is not None and self.fake_mail:
            deps = replace(deps, company_mail=self.mail)
        if deps.pdf_unlocker is not None:
            # The app's own unlocker, with its passwords; only the sandbox around the helper is dropped.
            unlocker = cast(HelperUnlocker, deps.pdf_unlocker)
            deps = replace(deps, pdf_unlocker=replace(unlocker, helper_prefix=()))
        return self.tune(deps)

    def token_source(self, _account: str) -> Any:
        """The sign-in of an account: none, as the tests are signed in nowhere."""
        return None

    def tune(self, deps: ModuleDeps) -> ModuleDeps:
        """A subclass's last word on the fakes."""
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

    async def as_person(self, person: str, role: SenderRole, text: str) -> Sequence[OutboundMessage]:
        """What ``person`` is answered when they type ``text``."""
        assert self.chat is not None
        other = Chat(self.pool, self.chat.front_door, "telegram", person=person, role=role)
        sent = await other.send(text)
        await other.settle()
        return sent

    async def _deliver(self, **content: Any) -> Sequence[OutboundMessage]:
        """Deliver one message and return what it answered, the work after its commit included."""
        assert self.chat is not None
        message = InboundMessage(
            channel="telegram",
            external_id=f"turn-on-{next(_IDS)}",
            profile_id=self.chat.person,
            sender_role="owner",
            received_at=datetime.now(UTC),
            **content,
        )
        before = len(self.chat.fake.sent)
        async with self.pool.connection() as conn:
            assert await self.chat.front_door(conn, message)
        await self.chat.settle()
        await self._send_outbox()
        self.last = self.chat.fake.sent[before:]
        return self.last

    async def _send_outbox(self) -> None:
        """Send what is queued; the owner's notices go to their preferred channel, WhatsApp."""
        assert self.chat is not None
        transport = self.chat.fake.transport()
        await OutboxSender(self.pool, {"telegram": transport, "whatsapp": transport}).send_pending()

    async def tick(self, module: str, key: str) -> Sequence[OutboundMessage]:
        """Run one of ``module``'s periodic tasks once, as its loop would; return what it sent."""
        assert self.wiring is not None
        [(task, context)] = [
            (loop.args[1], loop.args[2])
            for loop in self.wiring.periodic
            if getattr(loop, "args", ())[:1] == (module,) and loop.args[1].key == key
        ]
        return await self._after(lambda: task.run(context))

    async def mail_tick(self) -> Sequence[OutboundMessage]:
        """Run the company mailbox's watcher once; return what it sent."""
        assert self.wiring is not None
        [tick] = [
            loop.args[2] for loop in self.wiring.periodic if getattr(loop, "args", ())[:1] == ("mail_watch",)
        ]
        return await self._after(tick)

    async def _after(self, run: Callable[[], Awaitable[None]]) -> Sequence[OutboundMessage]:
        assert self.chat is not None
        before = len(self.chat.fake.sent)
        await run()
        await self._send_outbox()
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
        await self.datos("Estados de cuenta", "Carpeta de estados", FOLDER.format(ROOT))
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
async def bot(db_pool: Pool, tmp_path: Path) -> AsyncIterator[Bot]:
    """A bot with only ``admin`` on and one signed-in Google account."""
    async with db_pool.connection() as conn:
        await clear_expenses(conn)
        await clear_catalog(conn)
        for table in TABLES:
            await conn.execute(f"DELETE FROM {table}")  # noqa: S608  fixed table names above
    (tmp_path / "erp.yaml").write_text("enabled: [admin]\n", encoding="utf-8")
    cfg = load_config(EXAMPLE_CONFIG).model_copy(
        update={"google": Google(client_id="x", accounts={"owner": "o@example.com"})}
    )
    folders = FakeFolders(ROOT)
    folders.add_top_folder(INVOICES)
    transport = httpx.MockTransport(lambda _: httpx.Response(500))
    async with httpx.AsyncClient(transport=transport) as http:
        bot = Bot(db_pool, tmp_path, cfg, folders, NewFileSheets(), FakeMedia(), http)
        await bot.restart()
        yield bot
    async with db_pool.connection() as conn:
        await clear_expenses(conn)
        await clear_catalog(conn)
        for table in TABLES:  # the people a test added and their grants too
            await conn.execute(f"DELETE FROM {table}")  # noqa: S608  fixed table names above
        await conn.execute("DELETE FROM channel_windows WHERE recipient = %s", (cfg.owner.profile,))
