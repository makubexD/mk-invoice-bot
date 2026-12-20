"""Ajustes → Cuentas and Empresa, over the bank's and the catalog's own models (R-A26, R-A27)."""

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from pydantic import BaseModel

from integration.admin_chat import OWNER, Pool, titles
from integration.settings_shop import Shop, start
from integration.test_admin_settings_change import Owner
from invoicebot.channels.base import OutboundMessage
from invoicebot.kernel.access import Roles
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.live_settings import (
    ACCOUNTS,
    COMPANY,
    AccountKind,
    AnexoKind,
    LiveSection,
    Setting,
)
from invoicebot.kernel.registry import Module
from invoicebot.kernel.setting_store import StoredSetting, save_setting
from invoicebot.kernel.store import db_now
from invoicebot.kernel.text_check import LABEL
from invoicebot.kernel.texts import Catalog
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules.bank.settings import BankSettings
from invoicebot.modules.catalog.settings import CatalogSettings

pytestmark = [pytest.mark.asyncio(loop_scope="session"), pytest.mark.usefixtures("empty_settings")]

KEY = "shop.accounts.BA-PEN"
ANEXOS = "shop.company_anexos"
BANK_YAML = """
enabled: [admin, shop]
modules:
  shop:
    statements_folder_id: statements-folder
    accounts:
      - {code: BA-PEN, name: Banco A, currency: PEN, last4: "1234", bank_folder: Banco A,
         currency_folder: Soles, format: range, first_month: "2026-01", sheet_code: BCA,
         password_secret: bank_ba_pen}
      - {code: BA-TWO, name: Banco B, currency: PEN, last4: "5678", bank_folder: Banco B,
         currency_folder: Soles, format: range, first_month: "2026-01", sheet_code: BCB}
"""
COMPANY_YAML = """
enabled: [admin, shop]
modules:
  shop:
    company_anexos:
      - {code: "0001", address: AV. EJEMPLO 100}
"""
CATALOG = Catalog(
    "SH-",
    {"SH-1": "Cuenta {code}", "SH-2": "Anexos", "SH-3": "No puedo guardar eso."},
    title="Tienda",
    kinds=dict.fromkeys(("SH-1", "SH-2"), LABEL),
    samples={"code": ("el código", "BA-PEN")},
)


async def _ignore(*_args: object) -> None:
    return None


class Records(Shop):
    """A made-up module over a real settings model."""

    def __init__(self, model: type[BaseModel], items: tuple[Setting, ...]) -> None:
        super().__init__()
        self.model, self.items = model, items

    def build(self, erp: ErpConfig, roles: Roles, deps: ModuleDeps | None) -> Module:
        self.section: LiveSection[Any] = LiveSection(
            erp.modules["shop"], self.model.model_validate, self.items
        )
        return Module(
            name="shop",
            area="admin",
            title="Tienda",
            commands=(),
            button_prefix="sh_",
            handle=_ignore,
            catalog=CATALOG,
            settings=self.section,
        )


async def _owner(pool: Pool, tmp_path: Path, records: Records, yaml_text: str) -> AsyncIterator[Owner]:
    yield Owner(await start(pool, tmp_path, records, yaml_text=yaml_text), records)
    async with pool.connection() as conn:
        await conn.execute("DELETE FROM channel_windows WHERE recipient = %s", (OWNER,))


def bank_module() -> Records:
    items = tuple(
        Setting(f"shop.accounts.{code}", ACCOUNTS, "SH-1", AccountKind(), "SH-3", code=code)
        for code in ("BA-PEN", "BA-TWO")
    )
    return Records(BankSettings, items)


def company_module() -> Records:
    return Records(CatalogSettings, (Setting(ANEXOS, COMPANY, "SH-2", AnexoKind(120), "SH-3"),))


@pytest_asyncio.fixture(loop_scope="session")
async def bank(db_pool: Pool, tmp_path: Path) -> AsyncIterator[Owner]:
    async for owner in _owner(db_pool, tmp_path, bank_module(), BANK_YAML):
        yield owner


@pytest_asyncio.fixture(loop_scope="session")
async def company(db_pool: Pool, tmp_path: Path) -> AsyncIterator[Owner]:
    async for owner in _owner(db_pool, tmp_path, company_module(), COMPANY_YAML):
        yield owner


async def _card(owner: Owner, key: str = KEY) -> OutboundMessage:
    [card] = await owner.say(button_id=f"ad_s_card_{key}")
    return card


async def _saved(owner: Owner, preview: OutboundMessage) -> None:
    assert preview.rule_id == "AD-076", preview.text
    [done] = await owner.press(preview, "Guardar")
    assert done.rule_id == "AD-077", done.text


async def test_cuentas_lists_each_account_with_its_name(bank: Owner) -> None:
    """R-A27, R-A19: one row per account, its code in the name and its value beside it."""
    [home] = await bank.say(button_id="ad_s_home")

    [listed] = await bank.press(home, "Cuentas")

    assert titles(listed) == ["Cuenta BA-PEN", "Cuenta BA-TWO", "Volver"]
    assert listed.buttons[0].description == "Banco A · activa"
    card = await _card(bank)
    assert titles(card) == ["Nombre", "Código del libro", "Desactivar", "Llega por correo", "Volver"]
    assert "¿Llega por correo? No" in card.text
    assert "1234" not in card.text
    assert "bank_ba_pen" not in card.text


@pytest.mark.parametrize(
    ("button", "typed", "field", "value"),
    [("Nombre", "Banco Z", "name", "Banco Z"), ("Código del libro", " NEW ", "sheet_code", "NEW")],
)
async def test_a_field_of_an_account_is_previewed_saved_and_audited(
    bank: Owner, button: str, typed: str, field: str, value: str
) -> None:
    """R-A27, E-D253: the editable fields are stored and audited, nothing else of the account."""
    [question] = await bank.press(await _card(bank), button)

    [preview] = await bank.say(typed)
    await _saved(bank, preview)

    before = {"name": "Banco A", "sheet_code": "BCA", "active": True, "by_mail": False}
    after = {**before, field: value}
    assert question.rule_id == "AD-081"
    assert await bank.rows() == {KEY: after}
    [(_, _, detail)] = await bank.audits()
    assert detail == {"before": before, "after": after}


async def test_an_account_is_marked_to_arrive_by_mail_and_back(bank: Owner) -> None:
    """R-G49, R-A27: the switch is previewed and saved, and the card says Sí or No."""
    card = await _card(bank)
    [preview] = await bank.press(card, "Llega por correo")
    await _saved(bank, preview)

    after = {"name": "Banco A", "sheet_code": "BCA", "active": True, "by_mail": True}
    assert await bank.rows() == {KEY: after}
    card = await _card(bank)
    assert "¿Llega por correo? Sí" in card.text
    assert "No llega por correo" in titles(card)

    [preview] = await bank.press(card, "No llega por correo")
    await _saved(bank, preview)
    assert await bank.rows() == {}


async def test_a_stored_account_without_by_mail_reads_as_off(bank: Owner, db_pool: Pool) -> None:
    """R-G49: an account saved before by_mail existed is shown as not by mail."""
    stored = {"name": "Banco A", "sheet_code": "BCA", "active": True}
    row = StoredSetting(KEY, stored, "ana", datetime.now(UTC))
    async with db_pool.connection() as conn:
        await save_setting(conn, row)
    bank.shop.section.load([row])

    card = await _card(bank)

    assert "¿Llega por correo? No" in card.text
    assert "Llega por correo" in titles(card)


async def test_renaming_an_account_keeps_by_mail(bank: Owner) -> None:
    """R-G49, R-A27: changing another field of the account keeps by_mail."""
    [preview] = await bank.press(await _card(bank), "Llega por correo")
    await _saved(bank, preview)
    await bank.press(await _card(bank), "Nombre")
    [preview] = await bank.say("Banco Z")
    await _saved(bank, preview)

    assert await bank.rows() == {
        KEY: {"name": "Banco Z", "sheet_code": "BCA", "active": True, "by_mail": True}
    }


async def test_an_account_is_turned_off_and_original_brings_it_back(bank: Owner) -> None:
    """R-A27, R-A16: "Desactivar" is previewed, and "Original" removes the stored row."""
    [preview] = await bank.press(await _card(bank), "Desactivar")
    await _saved(bank, preview)
    card = await _card(bank)
    assert "Activar" in titles(card)

    [question] = await bank.press(card, "Original")
    await bank.press(question, "Sí, volver")

    assert await bank.rows() == {}


async def test_a_book_code_another_account_uses_is_refused(bank: Owner) -> None:
    """R-A27, R-A17: the model's refusal is said and the next answer is still taken."""
    await bank.press(await _card(bank), "Código del libro")

    [refused] = await bank.say("BCB")

    assert refused.rule_id == "SH-3"
    assert await bank.rows() == {}
    [preview] = await bank.say("BCC")
    assert preview.rule_id == "AD-076"


async def test_a_guardar_after_someone_else_changed_the_account_saves_nothing(
    bank: Owner, db_pool: Pool
) -> None:
    """R-A27: an older preview never undoes another admin's change."""
    [preview] = await bank.press(await _card(bank), "Desactivar")
    other = {"name": "Banco Otro", "sheet_code": "BCA", "active": True}
    async with db_pool.connection() as conn:
        await save_setting(conn, StoredSetting(KEY, other, "ana", datetime.now(UTC)))

    [card] = await bank.press(preview, "Guardar")

    assert card.rule_id == "AD-066"
    assert await bank.rows() == {KEY: other}


async def test_an_anexo_is_added_and_removed(company: Owner) -> None:
    """R-A26: "Agregar" asks the code and then the address; "Quitar" asks which."""
    [code] = await company.press(await _card(company, ANEXOS), "Agregar")
    [address] = await company.say("0002")
    [preview] = await company.say("JR. EJEMPLO 200")
    await _saved(company, preview)

    assert (code.rule_id, address.rule_id) == ("AD-603", "AD-604")
    first = {"code": "0001", "address": "AV. EJEMPLO 100"}
    assert await company.rows() == {ANEXOS: [first, {"code": "0002", "address": "JR. EJEMPLO 200"}]}

    [which] = await company.press(await _card(company, ANEXOS), "Quitar")
    [preview] = await company.press(which, "0002")
    await _saved(company, preview)

    assert await company.rows() == {}  # the host's list again


async def test_a_removal_keeps_an_anexo_added_meanwhile(company: Owner, db_pool: Pool) -> None:
    """R-A26: "Quitar" works on the list in use, not on the one shown."""
    first = {"code": "0001", "address": "AV. EJEMPLO 100"}
    added = {"code": "0002", "address": "JR. EJEMPLO 200"}
    [which] = await company.press(await _card(company, ANEXOS), "Quitar")
    async with db_pool.connection() as conn:
        await save_setting(conn, StoredSetting(ANEXOS, [first, added], OWNER, await db_now(conn)))

    [preview] = await company.press(which, "0001")
    await _saved(company, preview)

    assert await company.rows() == {ANEXOS: [added]}


@pytest.mark.parametrize("code", ["0001", "12", "ABCD"])
async def test_a_bad_or_repeated_anexo_code_is_refused(company: Owner, code: str) -> None:
    """R-A26: four digits, used once; the next answer is still taken."""
    await company.press(await _card(company, ANEXOS), "Agregar")

    [refused] = await company.say(code)

    assert refused.rule_id == "SH-3"
    [address] = await company.say("0002")
    assert address.rule_id == "AD-604"


async def test_an_address_too_long_is_refused(company: Owner) -> None:
    """R-A26: up to 120 characters."""
    await company.press(await _card(company, ANEXOS), "Agregar")
    await company.say("0002")

    [refused] = await company.say("x" * 121)

    assert refused.rule_id == "SH-3"
    assert await company.rows() == {}


async def test_a_ninth_anexo_is_refused(company: Owner) -> None:
    """R-A26: up to eight."""
    for number in range(2, 9):
        await company.press(await _card(company, ANEXOS), "Agregar")
        await company.say(f"{number:04d}")
        [preview] = await company.say("JR. EJEMPLO")
        await _saved(company, preview)
    await company.press(await _card(company, ANEXOS), "Agregar")

    [refused] = await company.say("0009")

    assert refused.rule_id == "SH-3"
