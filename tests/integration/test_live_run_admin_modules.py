"""docs/manual/live-run.md, "/admin: Módulos y Datos, SUNAT": the script played on fakes (E9).

The app's own module control runs and the bot is rebuilt at each restart, so a switch or a stored
value takes effect as on the server. [manual] part: the Telegram Menú of a Recibos user.
Not played: AD-647 ("Original" with a restart).
"""

# ruff: noqa: F811  # pytest passes the imported ``bot`` fixture by its parameter name
from collections.abc import Sequence
from dataclasses import replace

import pytest

from integration import turn_on_chat
from integration.admin_chat import Chat
from integration.turn_on_chat import (
    FOLDER,
    INVOICES,
    SPREADSHEET,
    Bot,
    bot,  # noqa: F401  fixture
)
from invoicebot import app
from invoicebot.channels.base import OutboundMessage
from invoicebot.erp_seams import release_receipt
from invoicebot.kernel.setting_store import stored_settings
from invoicebot.kernel.storage import FileFacts
from invoicebot.kernel.store import db_now, grant
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.store.token_checks import record_ok, record_refused

pytestmark = [pytest.mark.asyncio(loop_scope="session"), pytest.mark.usefixtures("empty_settings")]

_BOOK = SPREADSHEET.format("bookAAAAAAAAAAAAAAAAAAAA")
_COPY = SPREADSHEET.format("copyAAAAAAAAAAAAAAAAAAAA")
_FOLDER_KEY = "setup/modules.expenses.facturas_folder_id"
_FIELDS = ["Cuenta Google", "Correo de facturas", "Carpeta de facturas", "Libro de gastos", "Copia contable"]


class _Server(Bot):
    """The rehearsal bot with capture's release, which the app's startup also gives Recibos."""

    def tune(self, deps: ModuleDeps) -> ModuleDeps:
        return replace(deps, receipt_release=release_receipt)


@pytest.fixture
def server(bot: Bot) -> Bot:
    bot.__class__ = _Server
    return bot


def _rules(replies: Sequence[OutboundMessage]) -> list[str | None]:
    return [r.rule_id for r in replies]


def _titles(replies: Sequence[OutboundMessage]) -> list[str]:
    return [b.title for r in replies for b in r.buttons]


def _rows(replies: Sequence[OutboundMessage]) -> dict[str, str | None]:
    return {b.title: b.description for r in replies for b in r.buttons}


async def _stored(server: Bot) -> set[str]:
    async with server.pool.connection() as conn:
        return {row.key for row in await stored_settings(conn)}


async def _modules(server: Bot) -> Sequence[OutboundMessage]:
    await server.say("/admin")
    return await server.press("Módulos")


async def _field(server: Bot, name: str) -> Sequence[OutboundMessage]:
    await server.module_card("Gastos")
    await server.press("Datos")
    return await server.press(name)


async def _fill_gastos(server: Bot) -> None:
    await server.datos("Gastos", "Cuenta Google", "owner")
    await server.datos("Gastos", "Correo de facturas", "owner")
    await server.datos("Gastos", "Carpeta de facturas", FOLDER.format(INVOICES))
    await server.datos("Gastos", "Libro de gastos", _BOOK, "2026")
    await server.datos("Gastos", "Copia contable", _COPY, "2026")


async def test_recibos_goes_on_after_gastos(server: Bot) -> None:
    """R-A30, R-A32, live-run #1-#6, #12: the states, the refusal, the switch and its dependency."""
    home = await _modules(server)  # 1
    assert _rules(home) == ["AD-610"]
    states = _rows(home) | _rows(await server.press("Más"))
    await _modules(server)
    for name in ("Recibos", "Catálogo", "Estados de cuenta", "Gastos", "Ventas"):
        assert states[name] == "apagado", states

    card = await server.press("Recibos")  # 2
    assert _rules(card) == ["AD-612"]
    assert _titles(card) == ["Encender", "Volver"]  # no "Datos"

    refused = await server.press("Encender")  # 3
    assert _rules(refused) == ["AD-618", "AD-616"]
    assert "Gastos" in refused[1].text
    assert await _stored(server) == set()

    await _fill_gastos(server)  # 4, turn Gastos on first
    await server.switch_on("Gastos")

    await server.module_card("Recibos")
    question = await server.press("Encender")
    assert _rules(question) == ["AD-620"]
    assert _titles(question) == ["Confirmar", "Cancelar"]
    assert _rules(await server.press("Cancelar")) == ["AD-612"]
    assert "switch/receipts" not in await _stored(server)

    await server.press("Encender")
    assert _rules(await server.press("Confirmar")) == ["AD-622"]  # 5
    await server.restart()

    await server.module_card("Recibos")  # 6
    assert _rules(server.last) == ["AD-611"], server.last[0].text
    assert _rows(await _modules(server))["Recibos"] == "encendido"

    await server.module_card("Gastos")  # 12
    refused = await server.press("Apagar")
    assert _rules(refused) == ["AD-619"], refused
    assert "Recibos" in refused[-1].text


async def test_gastos_data_is_set_checked_and_undone(server: Bot, monkeypatch: pytest.MonkeyPatch) -> None:
    """R-A31, R-A33, live-run #7-#10: the rows, the refusals, the token line and "Original"."""
    await server.module_card("Gastos")  # 7
    data = await server.press("Datos")
    assert _rules(data) == ["AD-623"]
    assert _titles(data) == [*_FIELDS, "Volver"]
    assert {_rows(data)[name] for name in _FIELDS} == {"falta"}

    early = await server.press("Carpeta de facturas")  # 8, no account yet
    assert _rules(early) == ["AD-627"]
    assert _titles(early) == ["Cancelar"]
    await server.press("Cancelar")

    await server.datos("Gastos", "Cuenta Google", "owner")
    asked = await _field(server, "Carpeta de facturas")
    assert _rules(asked) == ["AD-624"]
    assert _rules(await server.say("hola")) == ["AD-070"]

    for facts, rule in ((FileFacts("Ajena", True, False, True), "AD-093"),
                        (FileFacts("Fija", True, True, False), "AD-094")):  # fmt: skip
        with monkeypatch.context() as patched:
            patched.setattr(turn_on_chat._Control, "look", _answering(facts))
            assert _rules(await server.say(FOLDER.format(INVOICES))) == [rule]

    preview = await server.say(FOLDER.format(INVOICES))
    assert _rules(preview) == ["AD-076"]
    assert _titles(preview) == ["Guardar", "Cancelar"]
    assert _FOLDER_KEY not in await _stored(server)
    assert _rules(await server.press("Guardar")) == ["AD-629"]
    assert _FOLDER_KEY in await _stored(server)

    try:  # step 9; the token state outlives the test in the worker's database
        async with server.pool.connection() as conn:
            await record_ok(conn, "owner")
        await _token_line(server, "Google bien el")
        await _forget_tokens(server)
        async with server.pool.connection() as conn:
            await record_refused(conn, "owner")
        await _token_line(server, "Google: reautorizar")
    finally:
        await _forget_tokens(server)

    await _field(server, "Carpeta de facturas")  # 10
    question = await server.press("Original")
    assert _rules(question) == ["AD-078"]
    assert _rules(await server.press("Sí, volver")) == ["AD-646"]
    await server.module_card("Gastos")
    assert _rows(await server.press("Datos"))["Carpeta de facturas"] == "falta"


async def _forget_tokens(server: Bot) -> None:
    async with server.pool.connection() as conn:
        await conn.execute("DELETE FROM ops_state WHERE key LIKE 'google\\_%'")


async def _token_line(server: Bot, shown: str) -> None:
    await server.module_card("Gastos")
    row = _rows(await server.press("Datos"))["Cuenta Google"]
    assert row is not None, "no description"
    assert shown in row, row


async def test_a_running_module_restarts_or_refuses(server: Bot) -> None:
    """R-A32, R-A33, live-run #8, #10: AD-630 when a restart follows, AD-648 while it is used."""
    await _fill_gastos(server)
    await server.switch_on("Gastos")

    await _field(server, "Carpeta de facturas")
    await server.say(FOLDER.format(INVOICES + "B"))
    assert _rules(await server.press("Guardar")) == ["AD-630"]
    await server.restart()

    await _field(server, "Carpeta de facturas")
    refused = await server.press("Original")
    assert _rules(refused) == ["AD-648"], refused
    assert "Gastos" in refused[0].text


async def _another_admin(server: Bot) -> Chat:
    assert server.wiring is not None
    async with server.pool.connection() as conn:
        await grant(conn, "luis", "admin", server.cfg.owner.profile, await db_now(conn))
    return Chat(server.pool, server.wiring.front_door, "telegram", person="luis", role="admin")


async def test_another_admin_only_looks_at_modules_and_sunat(server: Bot) -> None:
    """R-A35, R-A37, live-run #11, #14 edge: the cards with "Volver" only; an old switch refused."""
    other = await _another_admin(server)
    [menu] = await other.send("/admin")
    [modules] = await other.press(menu, "Módulos")
    [card] = await other.press(modules, "Recibos")
    assert card.rule_id == "AD-612"
    assert [b.title for b in card.buttons] == ["Volver"]

    for button_id in (f"ad_mod_{verb}_receipts" for verb in ("on", "off", "yes_on", "yes_off")):
        [answer] = await other.send(button_id=button_id)
        assert answer.rule_id == "AD-156"
    assert await _stored(server) == set()

    [sunat] = await other.press(menu, "SUNAT")
    assert sunat.rule_id == "AD-660"
    assert [b.title for b in sunat.buttons] == ["Volver"]


async def test_the_sunat_card_asks_before_it_switches(server: Bot) -> None:
    """R-A37, live-run #13: the free and paid lines, the fake port named, AD-666 before a restart."""
    await server.say("/admin")
    card = await server.press("SUNAT")
    assert _rules(card) == ["AD-660"]
    for said in ("de prueba, sin consultar a SUNAT", "Buscar un RUC es gratis", "nunca activan nada de pago"):
        assert said in card[0].text

    assert _rules(await server.press("Encender")) == ["AD-666"]
    await server.press("Cancelar")
    assert await _stored(server) == set()


def _answering(facts: FileFacts) -> object:
    async def look(_self: app._AppModuleControl, _account: str, _file_id: str) -> FileFacts:
        return facts

    return look
