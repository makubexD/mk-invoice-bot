"""A made-up module with one setting of every kind, for the settings tests (admin spec R-A16 on)."""

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Self

from code_key import CODE_KEY
from pydantic import BaseModel, ConfigDict, Field, model_validator

from integration.admin_chat import Channel, Chat, Pool
from invoicebot.channels.base import InboundMessage
from invoicebot.config.loader import load_config
from invoicebot.kernel.access import Roles
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.live_settings import FILES, FolderKind, LiveSection, NumberKind, Setting, SheetKind
from invoicebot.kernel.registry import Module, ModuleContext
from invoicebot.kernel.setting_store import StoredSetting
from invoicebot.kernel.storage import FileFacts, StorageRefused
from invoicebot.kernel.text_check import LABEL
from invoicebot.kernel.texts import Catalog
from invoicebot.kernel.wiring import ModuleDeps, erp_wiring
from invoicebot.modules import AVAILABLE

EXAMPLE_CONFIG = Path(__file__).resolve().parents[2] / "config" / "example.yaml"
FOLDER_A = "folder-aaaaaaaa"
FOLDER_B = "folder-bbbbbbbb"
SHEET_A = "sheet-aaaaaaaaa"
SHEET_B = "sheet-bbbbbbbbb"
ERP_YAML = f"""
enabled: [admin, shop]
modules:
  shop:
    folder_id: {FOLDER_A}
    book: {{spreadsheet_id: {SHEET_A}, tab: "2026"}}
    copy_book: {{spreadsheet_id: {SHEET_A}, tab: "Copia"}}
"""
CATALOG = Catalog(
    "SH-",
    {
        "SH-1": "Carpeta ejemplo",
        "SH-2": "Libro ejemplo",
        "SH-3": "Primera fila",
        "SH-4": "Copia ejemplo",
        "SH-5": "La copia no puede ser la misma pestaña que el libro.",
        "SH-6": "La primera fila es un número desde 7.",
    },
    title="Tienda",
    kinds=dict.fromkeys(("SH-1", "SH-2", "SH-3", "SH-4"), LABEL),
)


class Sheet(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    spreadsheet_id: str
    tab: str


class Book(Sheet):
    first_row: int = Field(7, ge=7)


class ShopSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    folder_id: str
    book: Book
    copy_book: Sheet

    @model_validator(mode="after")
    def _copy_is_not_the_book(self) -> Self:
        if (self.copy_book.spreadsheet_id, self.copy_book.tab) == (self.book.spreadsheet_id, self.book.tab):
            raise ValueError("the copy is the book")
        return self


@dataclass
class FakeDrive:
    """The folders and spreadsheets the bot can open; ``failure`` is raised instead when set."""

    folders: dict[str, str] = field(default_factory=lambda: {FOLDER_A: "Ejemplo A", FOLDER_B: "Ejemplo B"})
    sheets: dict[str, list[str]] = field(
        default_factory=lambda: {SHEET_A: ["2026", "2027", "Copia"], SHEET_B: ["2027"]}
    )
    failure: Exception | None = None
    facts: dict[str, FileFacts | None] = field(default_factory=dict)
    #: The tabs the copy may not overwrite.
    used: set[str] = field(default_factory=set)
    #: Clear it to hold a check until the test sets it again.
    answering: asyncio.Event = field(default_factory=asyncio.Event)

    def __post_init__(self) -> None:
        self.answering.set()

    async def look(self, file_id: str) -> FileFacts | None:
        """The account's own, writable file, unless ``facts`` says otherwise."""
        await self.answering.wait()
        if self.failure is not None:
            raise self.failure
        if file_id in self.facts:
            return self.facts[file_id]
        if file_id in self.sheets:
            return FileFacts("Hoja ejemplo", is_folder=False, owned=True, writable=True)
        if file_id not in self.folders:
            raise StorageRefused("not found")
        return FileFacts(self.folders[file_id], is_folder=True, owned=True, writable=True)

    async def refusal(self, tx: object, spreadsheet_id: str, tab: str) -> str | None:
        await self.answering.wait()
        if self.failure is not None:
            raise self.failure
        return "AD-075" if tab in self.used else None

    async def tabs_of(self, spreadsheet_id: str) -> list[str]:
        if self.failure is not None:
            raise self.failure
        if spreadsheet_id not in self.sheets:
            raise StorageRefused("not found")
        return self.sheets[spreadsheet_id]


@dataclass
class Shop:
    """The module under test: its live section and the fake Drive its settings are checked against."""

    drive: FakeDrive = field(default_factory=FakeDrive)
    section: LiveSection[ShopSettings] | None = None

    def build(self, erp: ErpConfig, roles: Roles, deps: ModuleDeps | None) -> Module:
        folder, sheet = FolderKind(self.drive.look), SheetKind(self.drive.tabs_of, self.drive.look)
        overwritten = SheetKind(self.drive.tabs_of, self.drive.look, self.drive.refusal)
        items = (
            Setting("shop.folder_id", FILES, "SH-1", folder),
            Setting("shop.book", FILES, "SH-2", sheet, "SH-5"),
            Setting("shop.book.first_row", FILES, "SH-3", NumberKind(), "SH-6"),
            Setting("shop.copy_book", FILES, "SH-4", overwritten, "SH-5"),
        )
        self.section = LiveSection(erp.modules["shop"], ShopSettings.model_validate, items)
        return Module(
            name="shop",
            area="admin",
            title="Tienda",
            commands=(),
            button_prefix="sh_",
            handle=_handle,
            catalog=CATALOG,
            settings=self.section,
        )

    @property
    def current(self) -> ShopSettings:
        assert self.section is not None
        return self.section.current


async def _handle(ctx: ModuleContext, msg: InboundMessage) -> None:
    """``sh_set`` changes the first row; ``sh_fail`` does the same and then fails."""
    row = StoredSetting("shop.book.first_row", 9, ctx.person, datetime.now(UTC))
    ctx.setting_changed(row.key, row)
    if msg.button_id == "sh_fail":
        raise RuntimeError("made-up failure")


async def start(
    pool: Pool,
    tmp_path: Path,
    shop: Shop,
    channel: Channel = "telegram",
    yaml_text: str = ERP_YAML,
    available: Mapping[str, Any] | None = None,
) -> Chat:
    """Wire the admin and the made-up module over clean kernel tables."""
    async with pool.connection() as conn:
        for table in ("outbox", "k_grants", "k_audit", "k_focus", "k_people"):
            await conn.execute(f"DELETE FROM {table}")  # noqa: S608 - fixed table names
    (tmp_path / "erp.yaml").write_text(yaml_text, encoding="utf-8")
    factories = {**AVAILABLE, "shop": shop.build} if available is None else available
    erp = await erp_wiring(pool, tmp_path, load_config(EXAMPLE_CONFIG), factories, code_key=CODE_KEY)
    assert erp is not None
    return Chat(pool, erp.front_door, channel)
