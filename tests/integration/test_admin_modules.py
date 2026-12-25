"""Admin → Módulos: each module's state, why one is off, and its switch (R-A30, R-A32)."""

from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import pytest
import pytest_asyncio
from code_key import CODE_KEY

from integration.admin_chat import OWNER, Channel, Chat, Pool, titles
from integration.settings_shop import EXAMPLE_CONFIG
from invoicebot.channels.base import OutboundMessage
from invoicebot.config.loader import load_config
from invoicebot.kernel.access import Roles
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.module_setup import SWITCH, apply
from invoicebot.kernel.registry import Module, ModuleProblem
from invoicebot.kernel.setting_store import (
    StoredSetting,
    delete_setting,
    save_setting,
    stored_settings,
)
from invoicebot.kernel.storage import FileFacts, SignInNeeded
from invoicebot.kernel.texts import Catalog
from invoicebot.kernel.wiring import ModuleDeps, ModuleFactory, erp_wiring
from invoicebot.modules import AVAILABLE
from invoicebot.modules.admin import module_accounts, texts_es
from invoicebot.modules.expenses.api import refuse_copy_tab
from invoicebot.queue.outbox import OutboxSender

pytestmark = pytest.mark.usefixtures("empty_settings")
_ASYNC = pytest.mark.asyncio(loop_scope="session")

#: ``results`` needs ``sales``, which is not enabled; ``catalog`` has no SUNAT port here.
_YAML = "enabled: [admin, catalog, results]\n"


@pytest_asyncio.fixture(loop_scope="session", params=["telegram", "whatsapp"])
async def chat(db_pool: Pool, tmp_path: Path, request: pytest.FixtureRequest) -> AsyncIterator[Chat]:
    """The owner's chat with the admin, one module off and two that did not start."""
    channel: Channel = request.param
    async with db_pool.connection() as conn:
        for table in ("outbox", "k_grants", "k_audit", "k_focus", "k_people"):
            await conn.execute(f"DELETE FROM {table}")  # noqa: S608 - fixed table names
    (tmp_path / "erp.yaml").write_text(_YAML, encoding="utf-8")
    erp = await erp_wiring(db_pool, tmp_path, load_config(EXAMPLE_CONFIG), AVAILABLE, code_key=CODE_KEY)
    assert erp is not None
    yield Chat(db_pool, erp.front_door, channel)
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM channel_windows WHERE recipient = %s", (OWNER,))


async def _modules(chat: Chat) -> OutboundMessage:
    [menu] = await chat.send("/admin")
    [home] = await chat.press(menu, "Módulos")
    return home


async def _module_page(chat: Chat, name: str) -> OutboundMessage:
    """The list page that holds the module ``name``."""
    shown = await _modules(chat)
    while name not in titles(shown):
        [shown] = await chat.press(shown, "Más")
    return shown


def test_every_module_has_a_name_on_the_screen() -> None:
    """R-A30: a new module needs its title, or the screen would leave it out."""
    assert set(texts_es.MODULE_TITLES) == set(AVAILABLE) - {"admin"}


@_ASYNC
async def test_the_list_shows_each_module_with_its_state(chat: Chat) -> None:
    """R-A30: every module but admin, then "Volver" to the menu; at most ten rows per page."""
    page = await _modules(chat)
    states: dict[str, str | None] = {}
    while True:
        assert page.rule_id == "AD-610"
        assert len(page.buttons) <= 10
        states.update({b.title: b.description for b in page.buttons if b.title not in ("Más", "Volver")})
        if "Más" not in titles(page):
            break
        [page] = await chat.press(page, "Más")

    assert len(states) == len(AVAILABLE) - 1
    assert states["Ventas"] == "apagado"
    assert states["Resultados"] == "con error"
    assert states["Catálogo"] == "con error"
    [menu] = await chat.press(page, "Volver")
    assert menu.rule_id == "AD-001"


@_ASYNC
async def test_mas_shows_the_remaining_modules(chat: Chat) -> None:
    """R-A30: "Más" shows the modules that did not fit on the first page."""
    first = await _modules(chat)
    assert "Más" in titles(first)
    assert titles(first)[-1] == "Volver"

    [second] = await chat.press(first, "Más")

    assert second.rule_id == "AD-610"
    assert titles(second)[-1] == "Volver"
    assert "Más" not in titles(second)
    first_modules = set(titles(first)) - {"Más", "Volver"}
    second_modules = set(titles(second)) - {"Volver"}
    assert first_modules
    assert second_modules
    assert not first_modules & second_modules
    assert len(first_modules) + len(second_modules) == len(AVAILABLE) - 1


@_ASYNC
@pytest.mark.parametrize(
    ("name", "rule_id", "said"),
    [
        ("Ventas", "AD-612", "Ventas: apagado."),
        ("Resultados", "AD-616", "Antes tiene que funcionar: Ventas."),
        ("Catálogo", "AD-617", "Falta algo en el servidor"),
    ],
)
async def test_a_card_says_why(chat: Chat, name: str, rule_id: str, said: str) -> None:
    """R-A30: the card gives the state and its reason, then "Volver" to the list."""
    [card] = await chat.press(await _module_page(chat, name), name)

    assert card.rule_id == rule_id
    assert said in card.text
    assert titles(card) == ["Volver"]
    [home] = await chat.press(card, "Volver")
    assert home.rule_id == "AD-610"


@_ASYNC
async def test_a_button_naming_no_module_shows_the_list(chat: Chat) -> None:
    """R-A30: a forged or old button changes nothing."""
    [answer] = await chat.send(button_id="ad_mod_card_nothing")

    assert answer.rule_id == "AD-610"


@_ASYNC
async def test_someone_without_admin_cannot_see_the_modules(chat: Chat) -> None:
    """R-A30: only the admin has Módulos."""
    chat.person = "luis"

    [answer] = await chat.send(button_id="ad_mod_home")

    assert answer.rule_id == "K-002"


class _Control:
    """The port's fake: ``off`` says what would not start, given which switches are on."""

    def __init__(self) -> None:
        self.needs: dict[str, str] = {}
        #: A running module and the stored row it would not start without.
        self.needs_value: dict[str, str] = {}
        self.broken: dict[str, ModuleProblem] = {}
        self.restarts = 0
        self.file_accounts: list[dict[str, str]] = []
        self.facts: FileFacts | SignInNeeded | None = FileFacts(
            "Recibos", is_folder=False, owned=True, writable=True
        )

    def in_use(self, stored: Sequence[StoredSetting]) -> ErpConfig:
        modules = {"bank": {"accounts": self.file_accounts}} if self.file_accounts else {}
        return apply(ErpConfig(enabled=("admin", "catalog", "sales"), modules=modules), stored)

    def password_names(self) -> Sequence[str]:
        return ("bank_a",)

    def accounts(self) -> Sequence[str]:
        return ("owner",)

    async def look(self, account: str, file_id: str) -> FileFacts | None:
        if isinstance(self.facts, SignInNeeded):
            raise self.facts
        return self.facts

    async def tabs(self, account: str, spreadsheet_id: str) -> Sequence[str]:
        return ("Gastos", "Otra")

    async def copy_tab_refusal(self, account: str, tx: object, spreadsheet_id: str, tab: str) -> str | None:
        return None

    def would_be_off(self, stored: Sequence[StoredSetting]) -> Mapping[str, ModuleProblem]:
        on = {"admin", "catalog", "sales"}
        for row in stored:
            if row.key.startswith(SWITCH):
                (on.add if row.value else on.discard)(row.key.removeprefix(SWITCH))
        missing = {
            module: ModuleProblem("needs", (needed,))
            for module, needed in self.needs.items()
            if module in on and needed not in on
        }
        keys = {row.key for row in stored}
        missing |= {
            module: ModuleProblem("missing", (key,))
            for module, key in self.needs_value.items()
            if key not in keys
        }
        return missing | {name: problem for name, problem in self.broken.items() if name in on}

    def restart(self) -> None:
        self.restarts += 1


@pytest.fixture
def control() -> _Control:
    return _Control()


@pytest_asyncio.fixture(loop_scope="session", params=["telegram", "whatsapp"])
async def switching(
    db_pool: Pool, tmp_path: Path, control: _Control, request: pytest.FixtureRequest
) -> AsyncIterator[Chat]:
    """The owner's chat with ``catalog`` and ``sales`` running and a control that can switch."""
    channel: Channel = request.param
    async with db_pool.connection() as conn:
        for table in ("outbox", "k_grants", "k_audit", "k_focus", "k_people"):
            await conn.execute(f"DELETE FROM {table}")  # noqa: S608 - fixed table names
    (tmp_path / "erp.yaml").write_text("enabled: [admin, catalog, sales]\n", encoding="utf-8")
    cfg = load_config(EXAMPLE_CONFIG)
    available = {name: _stand_in(name) if name != "admin" else AVAILABLE[name] for name in AVAILABLE}
    deps = ModuleDeps(cast(Any, object()), cfg.owner.ruc, control=control)
    erp = await erp_wiring(db_pool, tmp_path, cfg, available, code_key=CODE_KEY, deps=deps)
    assert erp is not None
    yield Chat(db_pool, erp.front_door, channel)
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM channel_windows WHERE recipient = %s", (OWNER,))
        # The daily check's stamps two tests here write: left behind, another file's "Datos" reads them.
        await conn.execute("DELETE FROM ops_state WHERE key LIKE 'google_token_%'")


def _stand_in(name: str) -> ModuleFactory:
    """A module that only has to be there: the screens read its name and state."""

    async def handle(_ctx: object, _msg: object) -> None:
        raise AssertionError("not called")

    def build(_erp: ErpConfig, _roles: Roles, _deps: ModuleDeps | None) -> Module:
        return Module(
            name=name,
            area="admin",
            title=name,
            commands=(),
            button_prefix=f"x{name}_",
            handle=handle,
            catalog=Catalog(prefix=f"{name.upper()}-", entries={}, title=name),
        )

    return build


async def _card_of(chat: Chat, name: str) -> OutboundMessage:
    [card] = await chat.press(await _module_page(chat, name), name)
    return card


async def _stored(db_pool: Pool) -> dict[str, object]:
    async with db_pool.connection() as conn:
        return {row.key: row.value for row in await stored_settings(conn)}


async def _audited(db_pool: Pool) -> list[tuple[str, str]]:
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT action, subject FROM k_audit WHERE action LIKE 'module%'")
        return [(row[0], row[1]) for row in await cur.fetchall()]


@_ASYNC
@pytest.mark.parametrize(
    "case",
    [("Ventas", "sales", "Apagar", "AD-621", False), ("Recibos", "receipts", "Encender", "AD-620", True)],
    ids=["off", "on"],
)
async def test_a_confirmed_switch_is_stored_audited_and_restarts(
    switching: Chat, control: _Control, db_pool: Pool, case: tuple[str, str, str, str, bool]
) -> None:
    """R-A32: asked twice, stored with its audit row, then one restart."""
    name, module, button, rule_id, on = case
    card = await _card_of(switching, name)
    data = ["Datos"] if module == "sales" else []  # receipts needs no settings (R-U2)
    assert titles(card) == [*data, button, "Volver"]

    [question] = await switching.press(card, button)
    assert question.rule_id == rule_id
    assert await _stored(db_pool) == {}
    assert control.restarts == 0

    [done] = await switching.press(question, "Confirmar")
    await switching.settle()
    assert done.rule_id == "AD-622"
    assert await _stored(db_pool) == {f"switch/{module}": on}
    assert await _audited(db_pool) == [("module_switched", f"switch/{module}")]
    assert control.restarts == 1


@_ASYNC
@pytest.mark.parametrize(
    "case",
    [
        ("Recibos", "receipts", ModuleProblem("needs", ("expenses",)), "AD-616", "Gastos"),
        (
            "Gastos",
            "expenses",
            ModuleProblem("missing", ("modules.expenses.account",)),
            "AD-613",
            "modules.expenses.account",
        ),
    ],
    ids=["needs-a-module", "missing-a-key"],
)
async def test_on_is_refused_while_the_module_would_not_start(
    switching: Chat,
    control: _Control,
    db_pool: Pool,
    case: tuple[str, str, ModuleProblem, str, str],
) -> None:
    """R-A32: the refusal gives the reason, by module or key name; nothing changes."""
    name, module, problem, rule_id, named = case
    control.broken = {module: problem}

    refusal, why = await switching.press(await _card_of(switching, name), "Encender")

    assert refusal.rule_id == "AD-618"
    assert why.rule_id == rule_id
    assert named in why.text
    assert await _stored(db_pool) == {}
    assert control.restarts == 0


@_ASYNC
async def test_off_is_refused_while_another_module_needs_it(
    switching: Chat, control: _Control, db_pool: Pool
) -> None:
    """R-A32: the refusal names the module that would stop."""
    control.needs = {"catalog": "sales"}

    [refusal] = await switching.press(await _card_of(switching, "Ventas"), "Apagar")

    assert refusal.rule_id == "AD-619"
    assert "Catálogo" in refusal.text
    assert await _stored(db_pool) == {}
    assert control.restarts == 0


@_ASYNC
async def test_an_old_confirm_button_changes_nothing(
    switching: Chat, control: _Control, db_pool: Pool
) -> None:
    """R-A32: "Confirmar" counts only while its question is the open step."""
    [answer] = await switching.send(button_id="ad_mod_yes_off_sales")

    assert answer.rule_id == "AD-611"
    assert await _stored(db_pool) == {}
    assert control.restarts == 0


@_ASYNC
async def test_admin_has_no_switch(switching: Chat, control: _Control, db_pool: Pool) -> None:
    """R-A32: a forged button for ``admin`` shows the list."""
    [answer] = await switching.send(button_id="ad_mod_off_admin")

    assert answer.rule_id == "AD-610"
    assert await _stored(db_pool) == {}


_FOLDER_LINK = "https://drive.google.com/drive/folders/folder-1234567890"
_SHEET_LINK = "https://docs.google.com/spreadsheets/d/sheet-1234567890/edit"


async def _checked(chat: Chat, text: str) -> list[OutboundMessage]:
    """Send a link, let the file check finish and return what was answered."""
    before = len(chat.fake.sent)
    await chat.send(text)
    await chat.settle()
    await OutboxSender(chat.pool, {chat.channel: chat.fake.transport()}).send_pending()
    return chat.fake.sent[before:]


async def _field(chat: Chat, module: str, label: str) -> OutboundMessage:
    [data] = await chat.press(await _card_of(chat, module), "Datos")
    [asked] = await chat.press(data, label)
    return asked


async def _pick_account(chat: Chat, module: str, label: str) -> None:
    offered = await _field(chat, module, label)
    [preview] = await chat.press(offered, "owner")
    await chat.press(preview, "Guardar")


@_ASYNC
async def test_datos_lists_what_the_module_needs(switching: Chat) -> None:
    """R-A33: each needed setting, saying whether it is there."""
    [data] = await switching.press(await _card_of(switching, "Gastos"), "Datos")

    assert data.rule_id == "AD-623"
    assert {b.title: b.description for b in data.buttons[:-1]} == {
        "Cuenta Google": "falta",
        "Correo de facturas": "falta",
        "Carpeta de facturas": "falta",
        "Libro de gastos": "falta",
        "Copia contable": "falta",
    }


@_ASYNC
async def test_inbox_datos_has_the_company_mail(switching: Chat) -> None:
    """R-A33: inbox needs the company mailbox, so its card offers it as Ventas' does."""
    [data] = await switching.press(await _card_of(switching, "Correo sin atender"), "Datos")

    assert {b.title: b.description for b in data.buttons[:-1]} == {"Correo de la empresa": "falta"}


async def _drive_account_line(chat: Chat) -> str | None:
    """The description of "Cuenta Google" in Gastos' "Datos"."""
    [data] = await chat.press(await _card_of(chat, "Gastos"), "Datos")
    return next(b.description for b in data.buttons if b.title == "Cuenta Google")


@_ASYNC
@pytest.mark.parametrize(
    ("stamps", "line"),
    [
        ({}, "puesto"),
        ({"google_token_ok:owner": "2026-12-05 10:00+00"}, "puesto · Google bien el 05-12"),
        (
            {
                "google_token_ok:owner": "2026-12-05 10:00+00",
                "google_token_told:owner": "2026-12-06 10:00+00",
            },
            "puesto · Google: reautorizar",
        ),
        ({"google_token_told:owner": "2026-12-05 10:00+00"}, "puesto · Google: reautorizar"),
        ({"google_token_ok:owner": "2026-12-06 03:00+00"}, "puesto · Google bien el 05-12"),
        (
            {
                "google_token_told:owner": "2026-12-05 10:00+00",
                "google_token_ok:owner": "2026-12-06 10:00+00",
            },
            "puesto · Google bien el 06-12",
        ),
    ],
)
async def test_the_google_account_row_shows_the_daily_check(
    switching: Chat, db_pool: Pool, stamps: dict[str, str], line: str
) -> None:
    """R-A38: the account's row says the last good check, or that it needs re-authorizing."""
    await _pick_account(switching, "Gastos", "Cuenta Google")
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM ops_state WHERE key LIKE 'google_token_%'")
        for key, at in stamps.items():
            await conn.execute("INSERT INTO ops_state (key, last_at) VALUES (%s, %s)", (key, at))

    assert await _drive_account_line(switching) == line


@_ASYNC
async def test_a_picked_account_is_saved_without_a_restart_while_off(
    switching: Chat, control: _Control, db_pool: Pool
) -> None:
    """R-A33: previewed, stored as a ``setup/`` choice and audited; an off module needs no restart."""
    offered = await _field(switching, "Gastos", "Correo de facturas")
    [preview] = await switching.press(offered, "owner")
    assert preview.rule_id == "AD-076"
    assert await _stored(db_pool) == {}

    [saved] = await switching.press(preview, "Guardar")

    assert saved.rule_id == "AD-629"
    assert await _stored(db_pool) == {"setup/modules.expenses.mailbox_account": "owner"}
    assert control.restarts == 0


@_ASYNC
async def test_a_file_waits_for_the_account(switching: Chat) -> None:
    """R-A33: without an account there is nothing to open a file with."""
    asked = await _field(switching, "Gastos", "Carpeta de facturas")

    assert asked.rule_id == "AD-627"


@_ASYNC
async def test_a_checked_sheet_stores_its_file_and_tab(switching: Chat, db_pool: Pool) -> None:
    """R-A33, R-A20: the link is checked, the tab picked from the file, then both are saved."""
    await _pick_account(switching, "Gastos", "Cuenta Google")
    asked = await _field(switching, "Gastos", "Libro de gastos")
    assert asked.rule_id == "AD-625"

    [tabs] = await _checked(switching, _SHEET_LINK)
    assert tabs.rule_id == "AD-074"
    [preview] = await switching.press(tabs, "Gastos")
    [saved] = await switching.press(preview, "Guardar")

    assert saved.rule_id == "AD-629"
    stored = await _stored(db_pool)
    assert stored["setup/modules.expenses.book.spreadsheet_id"] == "sheet-1234567890"
    assert stored["setup/modules.expenses.book.tab"] == "Gastos"


@_ASYNC
async def test_a_copy_tab_holding_data_is_refused_while_the_module_is_off(
    switching: Chat, control: _Control, db_pool: Pool
) -> None:
    """R-A20, R-A33: the refusal is sent although the expenses catalog is not loaded."""

    class _Filled:
        async def is_empty(self, _spreadsheet_id: str, _tab: str) -> bool:
            return False

    async def refuse(_account: str, tx: Any, spreadsheet_id: str, tab: str) -> str | None:
        return await refuse_copy_tab(cast(Any, _Filled()), tx, spreadsheet_id, tab)

    control.copy_tab_refusal = refuse  # type: ignore[method-assign]  # the real expenses check
    await _pick_account(switching, "Gastos", "Cuenta Google")
    await _field(switching, "Gastos", "Copia contable")
    [tabs] = await _checked(switching, _SHEET_LINK)

    before = len(switching.fake.sent)
    await switching.press(tabs, "Gastos")
    await switching.settle()
    await OutboxSender(switching.pool, {switching.channel: switching.fake.transport()}).send_pending()
    [refused] = switching.fake.sent[before:]

    assert "La pestaña «Gastos» ya tiene datos" in refused.text
    assert list(await _stored(db_pool)) == ["setup/modules.expenses.account"]


@_ASYNC
@pytest.mark.parametrize(
    ("facts", "rule_id"),
    [
        (FileFacts("Ajena", is_folder=True, owned=False, writable=True), "AD-093"),
        (FileFacts("Fija", is_folder=True, owned=True, writable=False), "AD-094"),
        (FileFacts("Hoja", is_folder=False, owned=True, writable=True), "AD-070"),
        (None, "AD-070"),
        (SignInNeeded("owner"), "AD-628"),
    ],
    ids=["not-owned", "read-only", "not-a-folder", "binned", "no-sign-in"],
)
async def test_a_folder_the_bot_may_not_use_is_not_saved(
    switching: Chat,
    control: _Control,
    db_pool: Pool,
    facts: FileFacts | SignInNeeded | None,
    rule_id: str,
) -> None:
    """R-A20, R-A33: the refusal says why and nothing is stored."""
    control.facts = facts
    await _pick_account(switching, "Gastos", "Cuenta Google")
    await _field(switching, "Gastos", "Carpeta de facturas")

    [refused] = await _checked(switching, _FOLDER_LINK)

    assert refused.rule_id == rule_id
    assert list(await _stored(db_pool)) == ["setup/modules.expenses.account"]


@_ASYNC
async def test_a_value_a_running_module_reads_restarts_the_bot(
    switching: Chat, control: _Control, db_pool: Pool
) -> None:
    """R-A33: ``sales`` is running, so its folder applies by a restart."""
    await _pick_account(switching, "Ventas", "Cuenta Google")
    control.facts = FileFacts("Operaciones", is_folder=True, owned=True, writable=True)
    await _field(switching, "Ventas", "Carpeta operaciones")
    [preview] = await _checked(switching, _FOLDER_LINK)
    restarts = control.restarts

    [saved] = await switching.press(preview, "Guardar")
    await switching.settle()

    assert saved.rule_id == "AD-630"
    assert control.restarts == restarts + 1
    assert (await _stored(db_pool))["setup/operations_folder_id"] == "folder-1234567890"


@_ASYNC
async def test_an_old_save_button_stores_nothing(switching: Chat, db_pool: Pool) -> None:
    """R-A33: "Guardar" counts only while its preview is the open step."""
    [answer] = await switching.send(button_id="ad_mod_data_save")

    assert answer.rule_id == "AD-610"
    assert await _stored(db_pool) == {}


#: One answer per question of a new account, in the order asked; True is a button.
_ACCOUNT_ANSWERS = (
    ("BCP", False),
    ("Soles", True),
    ("1234", False),
    ("2026-01", False),
)
_ACCOUNT = {
    "code": "BCP-S",
    "name": "BCP",
    "currency": "PEN",
    "last4": "1234",
    "first_month": "2026-01",
    "sheet_code": "BCP",
    "bank_folder": "BCP",
    "currency_folder": "SOLES",
}


async def _new_account(chat: Chat) -> OutboundMessage:
    [asked] = await chat.press(
        (await chat.press(await _card_of(chat, "Estados de cuenta"), "Datos"))[0], "Nueva cuenta"
    )
    return asked


async def _answered(chat: Chat) -> OutboundMessage:
    """Answer every question and return what comes after the last."""
    shown = await _new_account(chat)
    for value, is_button in _ACCOUNT_ANSWERS:
        [shown] = await (chat.press(shown, value) if is_button else chat.send(value))
    return shown


@_ASYNC
async def test_a_new_account_is_asked_previewed_and_stored(
    switching: Chat, control: _Control, db_pool: Pool
) -> None:
    """R-A34: each field is asked, nothing is stored before "Guardar", the bank being off."""
    asked = await _new_account(switching)
    assert asked.rule_id == "AD-518"
    assert asked.text == "Admin\nCuenta nueva. ¿De qué banco es? Escribe su nombre, como BCP."
    preview = await _answered(switching)
    assert preview.rule_id == "AD-643"
    assert preview.text == "Admin\nCuenta BCP\nCarpeta: BCP/SOLES\nArchivo: 2026-01_BCP_SOL_1234.pdf"
    assert await _stored(db_pool) == {}

    [saved] = await switching.press(preview, "Guardar")

    assert saved.rule_id == "AD-629"
    assert await _stored(db_pool) == {"setup/modules.bank.accounts.BCP-S": _ACCOUNT}
    assert ("module_setting_changed", "setup/modules.bank.accounts.BCP-S") in await _audited(db_pool)
    assert control.restarts == 0


@_ASYNC
async def test_an_answer_the_model_refuses_is_asked_again(switching: Chat) -> None:
    """R-A34: the bank checks each answer as it comes; a rejected bank name gets AD-641."""
    await _new_account(switching)

    [refused] = await switching.send("a/b")
    assert refused.rule_id == "AD-641"

    [currency] = await switching.send("BCP")
    assert currency.rule_id == "AD-633"


@_ASYNC
async def test_currency_can_be_typed_by_its_title_ignoring_case_and_accents(switching: Chat) -> None:
    """R-A34: typed text matches a currency button's title ignoring case and accents."""
    asked = await _new_account(switching)
    assert asked.rule_id == "AD-518"
    [currency] = await switching.send("BCP")
    assert titles(currency) == ["Soles", "Dólares", "Cancelar"]

    [last4] = await switching.send("dolares")

    assert last4.rule_id == "AD-634"


@_ASYNC
@pytest.mark.parametrize(("typed", "word"), [("PEN", "SOL"), ("USD", "DOL")], ids=["pen", "usd"])
async def test_currency_can_be_typed_by_its_code(switching: Chat, typed: str, word: str) -> None:
    """R-A34, E-D748: typed "PEN" or "USD" picks the currency as its title does."""
    await _new_account(switching)
    [currency] = await switching.send("BCP")
    assert currency.rule_id == "AD-633"

    [shown] = await switching.send(typed)
    assert shown.rule_id == "AD-634"
    for answer in ("1234", "2026-01"):
        [shown] = await switching.send(answer)

    assert shown.rule_id == "AD-643"
    assert f"Archivo: 2026-01_BCP_{word}_1234.pdf" in shown.text


@_ASYNC
async def test_a_second_account_of_the_same_bank_and_currency_gets_the_next_code(
    switching: Chat, db_pool: Pool
) -> None:
    """R-A34, E-D748: the second BCP account of soles is BCP-S2 and leaves the first as it was."""
    await switching.press(await _answered(switching), "Guardar")

    shown = await _new_account(switching)
    for value, is_button in (("BCP", False), ("Soles", True), ("5678", False), ("2026-02", False)):
        [shown] = await (switching.press(shown, value) if is_button else switching.send(value))
    assert shown.rule_id == "AD-643"
    [saved] = await switching.press(shown, "Guardar")

    assert saved.rule_id == "AD-629"
    assert await _stored(db_pool) == {
        "setup/modules.bank.accounts.BCP-S": _ACCOUNT,
        "setup/modules.bank.accounts.BCP-S2": {
            "code": "BCP-S2",
            "name": "BCP 5678",
            "currency": "PEN",
            "last4": "5678",
            "first_month": "2026-02",
            "sheet_code": "BCP 5678",
            "bank_folder": "BCP",
            "currency_folder": "SOLES",
        },
    }


@_ASYNC
async def test_a_save_after_the_derived_code_changes_previews_again(switching: Chat, db_pool: Pool) -> None:
    """R-A34, E-D748: Guardar re-derives the account and previews again when its code changed."""
    preview = await _answered(switching)
    added = {**_ACCOUNT, "last4": "9999", "name": "BCP añadida"}
    async with db_pool.connection() as conn:
        await save_setting(
            conn,
            StoredSetting("setup/modules.bank.accounts.BCP-S", added, OWNER, datetime.now(UTC)),
        )

    [again] = await switching.press(preview, "Guardar")

    assert again.rule_id == "AD-643"
    assert await _stored(db_pool) == {"setup/modules.bank.accounts.BCP-S": added}

    [saved] = await switching.press(again, "Guardar")

    assert saved.rule_id == "AD-629"
    stored = await _stored(db_pool)
    assert set(stored) == {
        "setup/modules.bank.accounts.BCP-S",
        "setup/modules.bank.accounts.BCP-S2",
    }
    assert stored["setup/modules.bank.accounts.BCP-S2"]["code"] == "BCP-S2"


@_ASYNC
async def test_an_account_that_clashes_is_not_stored(
    switching: Chat, control: _Control, db_pool: Pool
) -> None:
    """R-A34, R-G30: two active accounts of a currency cannot share the last four digits."""
    control.file_accounts = [{**_ACCOUNT, "code": "OTRA", "sheet_code": "OTR"}]

    refused = await _answered(switching)

    assert refused.rule_id == "AD-644"
    assert await _stored(db_pool) == {}


@_ASYNC
async def test_an_old_account_save_button_stores_nothing(switching: Chat, db_pool: Pool) -> None:
    """R-A34: "Guardar" counts only while its preview is the open step."""
    [answer] = await switching.send(button_id="ad_mod_acc_save")

    assert answer.rule_id == "AD-610"
    assert await _stored(db_pool) == {}


@_ASYNC
async def test_an_answer_that_looks_like_a_command_stays_in_the_flow(switching: Chat) -> None:
    """R-A23, R-A34: a bank named like a command is the name asked for."""
    await _new_account(switching)

    [currency] = await switching.send("Admin dólares")

    assert currency.rule_id == "AD-633"


@_ASYNC
async def test_an_old_option_button_answers_nothing(switching: Chat) -> None:
    """R-A34: a button of an answered question does not answer the next one."""
    await _new_account(switching)
    [currency] = await switching.send("BCP")
    await switching.press(currency, "Soles")

    [answer] = await switching.send(button_id=currency.buttons[0].id)

    assert answer.rule_id == "AD-610"


@_ASYNC
async def test_an_old_card_does_not_switch_what_is_already_so(
    switching: Chat, control: _Control, db_pool: Pool
) -> None:
    """R-A32: "Encender" on a module that is on only shows its card."""
    [answer] = await switching.send(button_id="ad_mod_on_sales")

    assert answer.rule_id == "AD-611"
    assert await _stored(db_pool) == {}
    assert control.restarts == 0


def _as_another_admin(chat: Chat) -> None:
    chat.role = "admin"


@_ASYNC
async def test_another_admin_only_looks(switching: Chat) -> None:
    """R-A35: the list, the cards and "Datos" show, with no switch and no new account."""
    _as_another_admin(switching)

    card = await _card_of(switching, "Estados de cuenta")
    [data] = await switching.press(card, "Datos")

    assert titles(card) == ["Datos", "Volver"]
    assert card.rule_id == "AD-682"
    assert data.rule_id == "AD-651"
    assert "Nueva cuenta" not in titles(data)
    [answer] = await switching.press(data, "Cuenta Google")
    assert answer.rule_id == "AD-156"


async def _switch_question(chat: Chat) -> str:
    [question] = await chat.press(await _card_of(chat, "Ventas"), "Apagar")
    return next(b.id for b in question.buttons if b.title == "Confirmar")


async def _account_offer(chat: Chat) -> str:
    offered = await _field(chat, "Gastos", "Correo de facturas")
    return next(b.id for b in offered.buttons if b.title == "owner")


async def _value_preview(chat: Chat) -> str:
    [preview] = await chat.press(await _field(chat, "Gastos", "Correo de facturas"), "owner")
    return next(b.id for b in preview.buttons if b.title == "Guardar")


async def _currency_question(chat: Chat) -> str:
    asked = await _new_account(chat)
    [asked] = await chat.send("BCP")
    return next(b.id for b in asked.buttons if b.title == "Soles")


async def _account_preview(chat: Chat) -> str:
    return next(b.id for b in (await _answered(chat)).buttons if b.title == "Guardar")


@_ASYNC
@pytest.mark.parametrize(
    "opened",
    [_switch_question, _account_offer, _value_preview, _currency_question, _account_preview],
)
async def test_another_admin_cannot_press_an_open_change(
    switching: Chat, control: _Control, db_pool: Pool, opened: Callable[[Chat], Awaitable[str]]
) -> None:
    """R-A35: a button of an open change stores, audits and restarts nothing for another admin."""
    button_id = await opened(switching)
    _as_another_admin(switching)

    [answer] = await switching.send(button_id=button_id)
    await switching.settle()

    assert answer.rule_id == "AD-156"
    assert await _stored(db_pool) == {}
    assert await _audited(db_pool) == []
    assert control.restarts == 0


@_ASYNC
@pytest.mark.parametrize(
    "button_id",
    ["ad_mod_off_sales", "ad_mod_data_field_0_receipts", "ad_mod_acc_new"],
)
async def test_another_admin_cannot_start_a_change(switching: Chat, db_pool: Pool, button_id: str) -> None:
    """R-A35: a forged or old button that would ask for a change is refused."""
    _as_another_admin(switching)

    [answer] = await switching.send(button_id=button_id)

    assert answer.rule_id == "AD-156"
    assert await _stored(db_pool) == {}


@_ASYNC
async def test_another_admin_cannot_type_an_answer(switching: Chat, db_pool: Pool) -> None:
    """R-A35: typed text in an open question changes nothing for another admin."""
    await _new_account(switching)
    _as_another_admin(switching)

    [answer] = await switching.send("BCP")

    assert answer.rule_id == "AD-156"
    assert await _stored(db_pool) == {}


async def _removed(db_pool: Pool) -> list[dict[str, Any]]:
    """What each "Original" says it took away."""
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT detail - 'via' FROM k_audit WHERE action = 'module_choice_removed'")
        return [row[0] for row in await cur.fetchall()]


async def _choose_switch(db_pool: Pool, module: str, on: bool = False) -> None:
    """Store a switch as an earlier choice would."""
    async with db_pool.connection() as conn:
        row = StoredSetting(f"{SWITCH}{module}", on, OWNER, datetime.now(UTC))
        await save_setting(conn, row)


@_ASYNC
@pytest.mark.parametrize(
    "case",
    [(False, "AD-620", "Confirmar", "AD-654", 1), (True, "AD-652", "Sí, volver", "AD-653", 0)],
    ids=["changes", "same"],
)
async def test_original_removes_a_stored_switch(
    switching: Chat, control: _Control, db_pool: Pool, case: tuple[bool, str, str, str, int]
) -> None:
    """R-A36: asked again, audited, and a restart only when the module changes."""
    on, rule_id, button, done, restarts = case
    await _choose_switch(db_pool, "sales", on)

    [question] = await switching.press(await _card_of(switching, "Ventas"), "Original")
    assert question.rule_id == rule_id
    [answer] = await switching.press(question, button)
    await switching.settle()

    assert answer.rule_id == done
    assert await _stored(db_pool) == {}
    assert await _audited(db_pool) == [("module_choice_removed", "switch/sales")]
    assert await _removed(db_pool) == [{"before": on}]
    assert control.restarts == restarts


@_ASYNC
async def test_original_is_refused_while_the_module_would_not_start(
    switching: Chat, control: _Control, db_pool: Pool
) -> None:
    """R-A36: back to "on" is refused with the reason, and the choice stays."""
    await _choose_switch(db_pool, "sales")
    control.broken = {"sales": ModuleProblem("missing", ("mail.account",))}

    refusal, _why = await switching.press(await _card_of(switching, "Ventas"), "Original")

    assert refusal.rule_id == "AD-618"
    assert await _stored(db_pool) == {"switch/sales": False}
    assert control.restarts == 0


@_ASYNC
async def test_original_is_refused_while_another_module_needs_the_choice(
    switching: Chat, control: _Control, db_pool: Pool
) -> None:
    """R-A36: removing an "on" choice that a running module needs is refused."""
    await _choose_switch(db_pool, "receipts", on=True)
    control.needs = {"catalog": "receipts"}

    [refusal] = await switching.press(await _card_of(switching, "Recibos"), "Original")

    assert refusal.rule_id == "AD-619"
    assert await _stored(db_pool) == {"switch/receipts": True}


@_ASYNC
async def test_original_of_a_switch_is_only_for_a_stored_choice(switching: Chat, db_pool: Pool) -> None:
    """R-A36: no button without a choice, and an old confirmation removes nothing."""
    assert "Original" not in titles(await _card_of(switching, "Ventas"))
    await _choose_switch(db_pool, "sales")

    await switching.send(button_id="ad_mod_orig_yes_sw_sales")

    assert await _stored(db_pool) == {"switch/sales": False}


@_ASYNC
async def test_another_admin_cannot_confirm_an_original(switching: Chat, db_pool: Pool) -> None:
    """R-A35, R-A36: the confirmation of an open "Original" is refused."""
    await _choose_switch(db_pool, "sales")
    [question] = await switching.press(await _card_of(switching, "Ventas"), "Original")
    _as_another_admin(switching)

    [answer] = await switching.press(question, "Confirmar")

    assert answer.rule_id == "AD-156"
    assert await _stored(db_pool) == {"switch/sales": False}


async def _change_in_ajustes(db_pool: Pool, key: str) -> None:
    """Store an Ajustes change that would stay on top of a "Datos" value."""
    async with db_pool.connection() as conn:
        await save_setting(conn, StoredSetting(key, {"name": "Otra"}, OWNER, datetime.now(UTC)))


async def _original_of(chat: Chat, module: str, label: str) -> OutboundMessage:
    [question] = await chat.press(await _field(chat, module, label), "Original")
    return question


async def _choose_sheet(chat: Chat) -> None:
    await _pick_account(chat, "Gastos", "Cuenta Google")
    await _field(chat, "Gastos", "Libro de gastos")
    [tabs] = await _checked(chat, _SHEET_LINK)
    [preview] = await chat.press(tabs, "Gastos")
    await chat.press(preview, "Guardar")


@_ASYNC
async def test_original_removes_a_stored_sheet_and_its_tab(
    switching: Chat, control: _Control, db_pool: Pool
) -> None:
    """R-A36: asked again, both rows go and it is audited; no restart while the module is off."""
    await _choose_sheet(switching)
    await switching.settle()
    before = control.restarts  # the Drive account is also read by the running "sales"
    await _change_in_ajustes(db_pool, "expenses.book")

    question = await _original_of(switching, "Gastos", "Libro de gastos")
    assert question.rule_id == "AD-078"
    [done] = await switching.press(question, "Sí, volver")
    await switching.settle()

    assert done.rule_id == "AD-646"
    assert await _stored(db_pool) == {"setup/modules.expenses.account": "owner"}
    [removed] = await _removed(db_pool)
    assert removed["before"]["setup/modules.expenses.book.tab"] == "Gastos"
    assert "expenses.book" in removed["before"]
    assert ("module_choice_removed", "setup/modules.expenses.book.spreadsheet_id") in await _audited(db_pool)
    assert control.restarts == before


@_ASYNC
async def test_original_of_a_value_a_running_module_reads_restarts(
    switching: Chat, control: _Control, db_pool: Pool
) -> None:
    """R-A36: removing what a running module reads restarts the bot."""
    await _pick_account(switching, "Ventas", "Correo de la empresa")
    await switching.settle()
    before = control.restarts

    question = await _original_of(switching, "Ventas", "Correo de la empresa")
    [done] = await switching.press(question, "Sí, volver")
    await switching.settle()

    assert done.rule_id == "AD-647"
    assert await _stored(db_pool) == {}
    assert control.restarts == before + 1


@_ASYNC
async def test_original_of_a_value_a_running_module_needs_is_refused(
    switching: Chat, control: _Control, db_pool: Pool
) -> None:
    """R-A36: a module that would stop is named and the value stays."""
    await _pick_account(switching, "Ventas", "Correo de la empresa")
    control.needs_value = {"sales": "setup/mail.account"}

    refusal = await _original_of(switching, "Ventas", "Correo de la empresa")

    assert refusal.rule_id == "AD-648"
    assert "Ventas" in refusal.text
    assert await _stored(db_pool) == {"setup/mail.account": "owner"}


@_ASYNC
async def test_original_of_a_value_is_only_for_a_stored_one(switching: Chat, db_pool: Pool) -> None:
    """R-A36: no button without a stored value, and an old button removes nothing."""
    assert "Original" not in titles(await _field(switching, "Gastos", "Correo de facturas"))
    for button_id in ("ad_mod_orig_val_ask_1_expenses", "ad_mod_orig_val_yes"):
        [answer] = await switching.send(button_id=button_id)
        assert answer.rule_id == "AD-610"
    assert await _stored(db_pool) == {}


@_ASYNC
async def test_another_admin_cannot_remove_a_value(switching: Chat, db_pool: Pool) -> None:
    """R-A35, R-A36: the confirmation of an open "Original" is refused."""
    await _pick_account(switching, "Gastos", "Correo de facturas")
    question = await _original_of(switching, "Gastos", "Correo de facturas")
    _as_another_admin(switching)

    [answer] = await switching.press(question, "Sí, volver")

    assert answer.rule_id == "AD-156"
    assert await _stored(db_pool) == {"setup/modules.expenses.mailbox_account": "owner"}


async def _add_account(chat: Chat) -> None:
    await chat.press(await _answered(chat), "Guardar")


async def _added_accounts(chat: Chat) -> OutboundMessage:
    [data] = await chat.press(await _card_of(chat, "Estados de cuenta"), "Datos")
    [offered] = await chat.press(data, "Original")
    return offered


@_ASYNC
async def test_original_removes_an_added_account(switching: Chat, control: _Control, db_pool: Pool) -> None:
    """R-A36: the code is picked and asked again; the row goes and it is audited."""
    await _add_account(switching)
    await _change_in_ajustes(db_pool, "bank.accounts.BCP-S")

    offered = await _added_accounts(switching)
    assert offered.rule_id == "AD-649"
    [question] = await switching.press(offered, "BCP-S")
    assert question.rule_id == "AD-650"
    [done] = await switching.press(question, "Sí, volver")
    await switching.settle()

    assert done.rule_id == "AD-646"
    assert await _stored(db_pool) == {}
    assert ("module_choice_removed", "setup/modules.bank.accounts.BCP-S") in await _audited(db_pool)
    assert control.restarts == 0


@_ASYNC
async def test_original_of_an_account_a_running_module_needs_is_refused(
    switching: Chat, control: _Control, db_pool: Pool
) -> None:
    """R-A36: an account a running module would stop without stays."""
    await _add_account(switching)
    control.needs_value = {"sales": "setup/modules.bank.accounts.BCP-S"}

    [refusal] = await switching.press(await _added_accounts(switching), "BCP-S")

    assert refusal.rule_id == "AD-648"
    assert await _stored(db_pool) == {"setup/modules.bank.accounts.BCP-S": _ACCOUNT}


@_ASYNC
async def test_original_of_accounts_is_only_for_added_ones(switching: Chat, db_pool: Pool) -> None:
    """R-A36: no row without an added account, and an old button removes nothing."""
    [data] = await switching.press(await _card_of(switching, "Estados de cuenta"), "Datos")
    assert "Original" not in titles(data)

    for button_id in ("ad_mod_orig_val_accounts", "ad_mod_orig_val_account_BCP-S"):
        [answer] = await switching.send(button_id=button_id)
        assert answer.rule_id == "AD-610"


@_ASYNC
async def test_another_admin_cannot_remove_an_account(switching: Chat, db_pool: Pool) -> None:
    """R-A35, R-A36: another admin sees no "Original" and an open one is refused."""
    await _add_account(switching)
    [question] = await switching.press(await _added_accounts(switching), "BCP-S")
    _as_another_admin(switching)

    [answer] = await switching.press(question, "Sí, volver")

    assert answer.rule_id == "AD-156"
    [data] = await switching.press(await _card_of(switching, "Estados de cuenta"), "Datos")
    assert "Original" not in titles(data)
    assert await _stored(db_pool) == {"setup/modules.bank.accounts.BCP-S": _ACCOUNT}


@_ASYNC
async def test_original_of_an_account_a_running_module_reads_restarts(
    switching: Chat, control: _Control, db_pool: Pool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-A36: removing an account that a running module reads restarts the bot."""
    await _add_account(switching)
    # ``sales`` runs in this fixture: let it stand for a module that reads the accounts.
    monkeypatch.setattr(module_accounts, "_READERS", ("bank", "sales"))
    [question] = await switching.press(await _added_accounts(switching), "BCP-S")

    [done] = await switching.press(question, "Sí, volver")
    await switching.settle()

    assert done.rule_id == "AD-647"
    assert await _stored(db_pool) == {}
    assert control.restarts == 1


@_ASYNC
async def test_original_is_checked_again_at_the_confirmation(
    switching: Chat, control: _Control, db_pool: Pool
) -> None:
    """R-A36: what changed since the question refuses the removal."""
    await _pick_account(switching, "Ventas", "Correo de la empresa")
    question = await _original_of(switching, "Ventas", "Correo de la empresa")
    control.needs_value = {"sales": "setup/mail.account"}

    [refusal] = await switching.press(question, "Sí, volver")

    assert refusal.rule_id == "AD-648"
    assert await _stored(db_pool) == {"setup/mail.account": "owner"}


@_ASYNC
async def test_a_switch_original_that_now_means_something_else_is_asked_again(
    switching: Chat, control: _Control, db_pool: Pool
) -> None:
    """R-A36: the confirmation does only what its question said."""
    await _choose_switch(db_pool, "sales", on=True)
    [question] = await switching.press(await _card_of(switching, "Ventas"), "Original")
    await _choose_switch(db_pool, "sales", on=False)

    [again] = await switching.press(question, "Sí, volver")

    assert again.rule_id == "AD-620"
    assert await _stored(db_pool) == {"switch/sales": False}
    assert control.restarts == 0


@_ASYNC
async def test_original_of_a_value_gone_since_the_question_removes_nothing(
    switching: Chat, db_pool: Pool
) -> None:
    """R-A36: the confirmation of a value already gone leaves the Ajustes change alone."""
    await _pick_account(switching, "Gastos", "Correo de facturas")
    question = await _original_of(switching, "Gastos", "Correo de facturas")
    await _change_in_ajustes(db_pool, "expenses.mailbox_account")
    async with db_pool.connection() as conn:
        await delete_setting(conn, "setup/modules.expenses.mailbox_account")

    [answer] = await switching.press(question, "Sí, volver")

    assert answer.rule_id == "AD-610"
    assert list(await _stored(db_pool)) == ["expenses.mailbox_account"]
    assert await _removed(db_pool) == []


@_ASYNC
async def test_an_off_card_lists_what_the_module_lacks(switching: Chat, db_pool: Pool) -> None:
    """R-A39: "apagado" with each "Datos" setting as listo or falta; a refused Google account is falta."""
    card = await _card_of(switching, "Gastos")

    assert card.rule_id == "AD-682"
    assert "Gastos: apagado. Antes de encenderlo:" in card.text
    assert "• Cuenta Google: falta" in card.text
    assert "• Libro de gastos: falta" in card.text
    assert "listo" not in card.text

    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM ops_state WHERE key LIKE 'google_token_%'")
    await _pick_account(switching, "Gastos", "Cuenta Google")
    assert "• Cuenta Google: listo" in (await _card_of(switching, "Gastos")).text

    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM ops_state WHERE key LIKE 'google_token_%'")
        await conn.execute(
            "INSERT INTO ops_state (key, last_at) VALUES ('google_token_told:owner', '2026-12-05 10:00+00')"
        )
    assert "• Cuenta Google: falta" in (await _card_of(switching, "Gastos")).text


@_ASYNC
async def test_a_module_without_data_keeps_its_plain_card(switching: Chat) -> None:
    """R-A39: nothing is added to a module that has no "Datos" (Recibos)."""
    card = await _card_of(switching, "Recibos")

    assert card.rule_id == "AD-612"
    assert "Antes de encenderlo" not in card.text


@_ASYNC
async def test_the_admin_guide_answers_its_command(chat: Chat) -> None:
    """R-K41: /guia_admin gives the Admin card from the kernel texts."""
    [card] = await chat.send(text="/guia_admin")

    assert card.rule_id == "K-021"
    assert "Guía del administrador" in card.text
