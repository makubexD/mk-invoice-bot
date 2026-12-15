"""The "/admin: Ajustes, Mensajes, Avisos, WhatsApp" script of ``docs/manual/live-run.md``.

E9 step 3. The front door is the real one, with admin, catalog and expenses, over the fake channel and a fake
Drive. Every step runs on the fakes, except a WhatsApp notice outside the 24-hour window (step 17): it needs
a template Meta approved.
"""

from pathlib import Path

import pytest

from integration.catalog_chat import (
    CHANNELS,
    OWNER,
    OWNER_NAME,
    SENDER,
    CatalogChat,
    Channel,
    Replies,
    Sent,
    clean_catalog_chat,  # noqa: F401  autouse once imported
)
from integration.catalog_db import COMPANY_RUC, catalog_fake_sunat
from integration.expenses_fakes import SETTINGS, FakeFolders, FakeMedia, FakeSheet
from integration.results_chat import Pool
from invoicebot.kernel import store
from invoicebot.kernel.setting_store import stored_settings
from invoicebot.kernel.storage import StorageRefused
from invoicebot.kernel.text_store import stored_texts
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules import AVAILABLE

pytestmark = [
    pytest.mark.asyncio(loop_scope="session"),
    pytest.mark.usefixtures("empty_settings", "empty_texts"),
]

NEW_FOLDER, CLOSED_FOLDER = "folder-facturas-2027", "folder-sin-acceso-01"
CHECK_TIME = "catalog.recheck_at"


def _folder_link(folder: str) -> str:
    return f"https://drive.google.com/drive/folders/{folder}"


class _Admin:
    """The person of the script: presses buttons by the title they read."""

    def __init__(self, pool: Pool, tmp_path: Path, channel: Channel, sender: str = OWNER) -> None:
        self.pool = pool
        self.folders = FakeFolders("root")
        self.folders.add_top_folder(NEW_FOLDER)
        deps = ModuleDeps(
            sunat=catalog_fake_sunat(),
            company_ruc=COMPANY_RUC,
            folders=self.folders,
            sheets=FakeSheet(),
            media=FakeMedia(),
            data_dir=tmp_path,
        )
        factories = {name: AVAILABLE[name] for name in ("admin", "catalog", "expenses")}
        self.chat = CatalogChat(pool, tmp_path, channel, factories=factories, deps=deps, sender=sender)
        account = {"code": "BA-PEN", "name": "Banco A", "currency": "PEN", "sheet_code": "BA S/"}
        self.chat.erp_modules = {"expenses": SETTINGS, "bank": {"accounts": [account]}}
        self.chat.erp_keys = {"telegram_bot_username": "bot_de_ejemplo"}
        self.last = Replies()

    async def say(self, text: str) -> Replies:
        self.last = await self.chat.send(text)
        return self.last

    async def press(self, title: str) -> Replies:
        """Press the button whose title starts with ``title``."""
        found = [b.id for sent in self.last for b in sent.buttons if b.title.startswith(title)]
        assert len(found) == 1, f"{title!r} in {[b.title for s in self.last for b in s.buttons]}"
        self.last = await self.chat.press(found[0])
        return self.last

    async def open(self, *titles: str) -> Replies:
        """``/admin``, then one press per title."""
        await self.say("/admin")
        for title in titles:
            await self.press(title)
        return self.last

    def one(self, rule_id: str) -> Sent:
        [found] = [sent for sent in self.last if sent.rule_id == rule_id]
        return found

    def titles(self, rule_id: str) -> list[str]:
        return [b.title for b in self.one(rule_id).buttons]

    async def settings(self) -> dict[str, object]:
        async with self.pool.connection() as conn:
            return {row.key: row.value for row in await stored_settings(conn)}

    async def texts(self) -> dict[str, str]:
        async with self.pool.connection() as conn:
            return {row.text_id: row.body for row in await stored_texts(conn)}


async def _ajustes(admin: _Admin) -> None:
    """Steps 1 to 7."""
    # live-run #1: AD-064 and the groups of the modules that are on
    await admin.open("Ajustes")
    assert admin.titles("AD-064") == [
        "Archivos",
        "Horarios",
        "Empresa",
        "Gastos",
        "WhatsApp",
        "Google",
        "Captura",
        "Historial",
        "Volver",
    ]

    # live-run #2: AD-065, "Hora revisión SUNAT"
    await admin.press("Horarios")
    assert "Hora revisión SUNAT" in admin.titles("AD-065")

    # live-run #3: AD-066, then AD-082
    await admin.press("Hora revisión SUNAT")
    assert "(original):\n07:00" in admin.one("AD-066").text
    assert admin.titles("AD-066") == ["Cambiar", "Volver"]
    await admin.press("Cambiar")
    assert "de 00:00 a 23:50" in admin.one("AD-082").text

    # live-run #5: AD-076, AD-084
    await admin.say("07:30")
    assert "07:30" in admin.one("AD-076").text
    assert admin.titles("AD-076") == ["Guardar", "Cancelar"]
    await admin.press("Guardar")
    assert "vale desde mañana" in admin.one("AD-084").text
    assert await admin.settings() == {CHECK_TIME: "07:30"}

    # live-run #6: AD-078, AD-085
    await admin.open("Ajustes", "Horarios", "Hora revisión SUNAT", "Original")
    assert "Hora revisión SUNAT" in admin.one("AD-078").text
    await admin.press("Sí, volver")
    assert "vuelve al original" in admin.one("AD-085").text
    assert await admin.settings() == {}

    # live-run #7: AD-067, AD-072, then a folder the bot can open
    await admin.open("Ajustes", "Archivos", "Carpeta Facturas", "Cambiar")
    assert admin.one("AD-067")
    admin.folders.fail("look", error=StorageRefused)
    await admin.say(_folder_link(CLOSED_FOLDER))
    assert "No puedo abrirlo" in admin.one("AD-072").text
    assert await admin.settings() == {}
    await admin.say(_folder_link(NEW_FOLDER))
    await admin.press("Guardar")
    assert await admin.settings() == {"expenses.facturas_folder_id": NEW_FOLDER}


async def _avisos(admin: _Admin) -> None:
    """Step 9."""
    # live-run #9: AD-030 with the route as description, AD-031, AD-032
    await admin.open("Avisos")
    first = admin.one("AD-030").buttons[0]
    assert first.description == "Al momento"
    await admin.press(first.title)
    assert admin.titles("AD-031") == ["Al momento", "En el resumen", "Silencio", "Volver"]
    await admin.press("En el resumen")
    assert f"{first.title}, en el resumen" in admin.one("AD-032").text
    await admin.open("Avisos")
    assert admin.one("AD-030").buttons[0].description == "En el resumen"


async def _mensajes(admin: _Admin) -> None:
    """Steps 10 to 16."""
    # live-run #10: AD-039
    await admin.open("Mensajes")
    assert admin.titles("AD-039") == ["Cambiados", "Por área", "Volver"]

    # live-run #11: AD-041, AD-047, and AD-042 for no hit
    await admin.say("AD-012")
    assert admin.one("AD-041")
    assert "Texto (original)" in admin.one("AD-047").text
    assert admin.titles("AD-047") == ["Cambiar", "Volver"]
    await admin.open("Mensajes")
    await admin.say("zzzqqq")
    assert "«zzzqqq»" in admin.one("AD-042").text

    # live-run #12: AD-048, AD-056 and nothing saved
    await admin.open("Mensajes")
    await admin.say("AD-012")
    await admin.press("Cambiar")
    assert "{name} y {link}" in admin.one("AD-048").text
    await admin.say("Hola {name}")
    assert "Falta {link}" in admin.one("AD-056").text
    assert await admin.texts() == {}

    # live-run #13: AD-050, AD-051
    await admin.say("Hola {name}, entra aquí: {link}")
    assert admin.titles("AD-050") == ["Guardar", "Cambiar", "Cancelar"]
    await admin.press("Guardar")
    assert "AD-012 cambiado" in admin.one("AD-051").text

    # live-run #14: AD-044, AD-502, and the next invite uses the new text with no restart
    await admin.open("Mensajes", "Cambiados")
    assert "Mensajes cambiados: 1." in admin.one("AD-044").text
    await admin.press("AD-012")
    assert "cambiado el " in admin.one("AD-047").text
    assert f"por {OWNER_NAME}" in admin.one("AD-047").text
    await admin.open("Personas", "Invitar")
    await admin.say("Lucía")
    await admin.press("Gastos")
    await admin.press("Listo")
    await admin.press("Telegram")
    assert "Hola Lucía, entra aquí: " in admin.one("AD-012").text

    # live-run #15: AD-052, AD-053, then AD-043
    await admin.open("Mensajes", "Cambiados", "AD-012", "Original")
    assert "¿Vuelvo al texto original?" in admin.one("AD-052").text
    await admin.press("Sí, volver")
    assert "vuelve al original" in admin.one("AD-053").text
    await admin.open("Mensajes", "Cambiados")
    assert admin.one("AD-043")

    # live-run #16: AD-045, AD-046
    await admin.open("Mensajes", "Por área")
    assert "¿De qué área?" in admin.one("AD-045").text
    await admin.press("Catálogo")
    assert "Mensajes de Catálogo" in admin.one("AD-046").text


@pytest.mark.parametrize("channel", CHANNELS)
async def test_the_admin_walks_ajustes(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-A16 to R-A19: live-run #1 to #3 and #5 to #7, on both channels."""
    await _ajustes(_Admin(db_pool, tmp_path, channel))


@pytest.mark.parametrize("channel", CHANNELS)
async def test_the_admin_walks_avisos(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-A2: live-run #9, on both channels."""
    await _avisos(_Admin(db_pool, tmp_path, channel))


@pytest.mark.parametrize("channel", CHANNELS)
async def test_the_admin_walks_mensajes(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-A9, R-A11: live-run #10 to #16, on both channels."""
    await _mensajes(_Admin(db_pool, tmp_path, channel))


async def test_a_wrong_time_is_asked_again_and_cancel_saves_nothing(db_pool: Pool, tmp_path: Path) -> None:
    """R-A17: live-run #4, the refusal says what is expected; "Cancelar" keeps the original."""
    admin = _Admin(db_pool, tmp_path, CHANNELS[0])
    await admin.open("Ajustes", "Horarios", "Hora revisión SUNAT", "Cambiar")

    await admin.say("25:00")

    assert "de 00:00 a 23:50" in admin.one("AD-082").text
    await admin.say("07:30")
    await admin.press("Cancelar")
    assert await admin.settings() == {}


async def test_another_admin_cannot_turn_paid_templates_on(db_pool: Pool, tmp_path: Path) -> None:
    """E-D226: live-run #8, only the owner pays (AD-154); the setting stays "No pagar"."""
    admin = _Admin(db_pool, tmp_path, CHANNELS[0], sender=SENDER)
    await admin.chat.ready()
    async with db_pool.connection() as conn:
        await store.grant(conn, SENDER, "admin", OWNER, await store.db_now(conn))

    await admin.open("Ajustes", "WhatsApp", "Pago de WhatsApp")
    assert "No pagar" in admin.one("AD-066").text
    await admin.press("Cambiar")
    await admin.press("Pagar plantillas")

    assert "Solo el dueño" in admin.one("AD-154").text
    assert await admin.settings() == {}


async def test_a_person_without_admin_cannot_open_settings(db_pool: Pool, tmp_path: Path) -> None:
    """R-A1: live-run edge, ``/admin`` and an old Ajustes button answer K-002 and change nothing."""
    admin = _Admin(db_pool, tmp_path, CHANNELS[0], sender=SENDER)

    for replies in (await admin.say("/admin"), await admin.chat.press(f"ad_s_card_{CHECK_TIME}")):
        assert [sent.rule_id for sent in replies] == ["K-002"]
    assert await admin.settings() == {}
