"""R-A15: the Ajustes screens and a person's screen fit both channels (R-K16).

The real expenses and bank settings cover the file kinds; made-up modules cover the others.
"""

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from code_key import CODE_KEY
from psycopg import AsyncConnection

from integration.admin_chat import OWNER, Channel, Chat, Pool, titles
from integration.catalog_db import COMPANY_RUC, catalog_fake_sunat
from integration.expenses_fakes import FakeFolders, FakeMedia, FakeSheet
from integration.settings_shop import Shop, start
from integration.test_admin_records import BANK_YAML, bank_module, company_module
from integration.test_admin_settings_kinds import TRADE_YAML, Trade
from integration.test_admin_settings_pairs import Pairs
from invoicebot.channels.base import (
    BUTTON_DESCRIPTION_MAX,
    BUTTONS_LABEL_MAX_CHARS,
    INTERACTIVE_BODY_MAX_CHARS,
    OutboundMessage,
)
from invoicebot.config.loader import load_config
from invoicebot.kernel import store
from invoicebot.kernel.registry import AREA_TITLES
from invoicebot.kernel.wiring import ModuleDeps, erp_wiring
from invoicebot.modules import AVAILABLE
from invoicebot.pdfunlock.unlock import HelperUnlocker
from invoicebot.queue.worker import HEAVY

pytestmark = pytest.mark.asyncio(loop_scope="session")

_EXAMPLE_CONFIG = Path(__file__).resolve().parents[2] / "config" / "example.yaml"
_LIST_ROWS_MAX = 10
_ERP_YAML = """
enabled: [admin, expenses, bank]
modules:
  expenses:
    facturas_folder_id: root
    book: {spreadsheet_id: book-sheet-id, tab: "2026"}
    account: synthetic-google
    mailbox_account: synthetic-mailbox
    accountants_copy: {spreadsheet_id: copy-sheet-id, tab: "2026"}
  bank:
    statements_folder_id: root
    accounts:
      - {code: BA-PEN, name: Banco A, currency: PEN, last4: "1234", bank_folder: Banco A,
         currency_folder: Soles, format: range, first_month: "2026-11", sheet_code: BA}
"""


async def _chat(pool: Pool, tmp_path: Path, channel: Channel) -> Chat:
    async with pool.connection() as conn:
        for table in ("outbox", "k_grants", "k_audit", "k_focus", "k_people", "k_settings"):
            await conn.execute(f"DELETE FROM {table}")  # noqa: S608 - fixed table names
        await conn.execute("DELETE FROM channel_windows WHERE recipient = %s", (OWNER,))
    (tmp_path / "erp.yaml").write_text(_ERP_YAML, encoding="utf-8")
    deps = ModuleDeps(
        sunat=catalog_fake_sunat(),
        company_ruc=COMPANY_RUC,
        folders=FakeFolders("root"),
        sheets=FakeSheet(),
        media=FakeMedia(),
        data_dir=tmp_path,
        pdf_unlocker=HelperUnlocker(read_password=lambda _name: None, slot=HEAVY),
    )
    erp = await erp_wiring(
        pool, tmp_path, load_config(_EXAMPLE_CONFIG), AVAILABLE, deps=deps, code_key=CODE_KEY
    )
    assert erp is not None
    return Chat(pool, erp.front_door, channel)


def _fits(reply: OutboundMessage) -> None:
    assert len(reply.buttons) <= _LIST_ROWS_MAX, reply.rule_id
    assert len(reply.text) <= INTERACTIVE_BODY_MAX_CHARS, reply.rule_id
    for button in reply.buttons:
        assert len(button.title) <= BUTTONS_LABEL_MAX_CHARS, button.title
        assert len(button.description or "") <= BUTTON_DESCRIPTION_MAX, button.description


@pytest.mark.parametrize("channel", ["telegram", "whatsapp"])
async def test_every_ajustes_screen_fits_the_channel(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-A15, R-K16: the list, each card and each question stay within the channel's limits."""
    chat = await _chat(db_pool, tmp_path, channel)
    [menu] = await chat.send("/admin")
    [home] = await chat.press(menu, "Ajustes")
    [group] = await chat.press(home, "Archivos")
    names = [button.title for button in group.buttons if button.title != "Volver"]
    assert len(names) == 7  # the expenses module's four and the bank's three
    for reply in (menu, home, group):
        _fits(reply)

    for name in names:
        [card] = await chat.press(group, name)
        [question] = await chat.press(card, "Cambiar")
        _fits(card)
        _fits(question)
        [menu] = await chat.send("/admin")
        [home] = await chat.press(menu, "Ajustes")
        [group] = await chat.press(home, "Archivos")


async def test_a_past_itf_start_is_refused_on_the_real_settings(db_pool: Pool, tmp_path: Path) -> None:
    """R-G41: the expenses module's "ITF desde" takes no start before this month."""
    chat = await _chat(db_pool, tmp_path, "telegram")
    [menu] = await chat.send("/admin")
    [home] = await chat.press(menu, "Ajustes")
    [group] = await chat.press(home, "Gastos")
    [card] = await chat.press(group, "ITF desde (día 1)")
    await chat.press(card, "Cambiar")

    [reply] = await chat.send("01/01/2020")

    assert "Guardar" not in titles(reply)


_LONG = "con un nombre muy largo " * 8
_LONG_SERVICES = {f"S{n}": f"Armado {n} {_LONG}" for n in range(1, 11)}
_LONG_PRODUCTS = {f"P{n}": f"Caja {n} {_LONG}" for n in range(1, 11)}
_TEN_PAIRS_YAML = f"""
enabled: [admin, shop]
modules:
  shop:
    assembly: [{", ".join(f"[S{n}, P{n}]" for n in range(2, 11))}]
"""


class _LongPairs(Pairs):
    """The pairs module over a catalog of very long names."""

    async def search(self, conn: AsyncConnection[Any], side: int, words: str) -> Sequence[tuple[str, str]]:
        return list((_LONG_SERVICES if side == 0 else _LONG_PRODUCTS).items())

    async def names(self, conn: AsyncConnection[Any], ids: Sequence[str]) -> Mapping[str, str]:
        known = {**_LONG_SERVICES, **_LONG_PRODUCTS}
        return {i: known[i] for i in ids if i in known}


async def _shop_chat(pool: Pool, tmp_path: Path, shop: Shop, channel: Channel, yaml_text: str) -> Chat:
    async with pool.connection() as conn:
        await conn.execute("DELETE FROM channel_windows WHERE recipient = %s", (OWNER,))
    return await start(pool, tmp_path, shop, channel, yaml_text)


async def _step(chat: Chat, reply: OutboundMessage | str, title: str | int | None = None) -> OutboundMessage:
    """Type ``reply``, or press its button called ``title`` or at that position; check what answers."""
    if isinstance(reply, str):
        [answer] = await chat.send(reply)
    else:
        name = reply.buttons[title].title if isinstance(title, int) else str(title)
        [answer] = await chat.press(reply, name)
    _fits(answer)
    return answer


@pytest.mark.usefixtures("empty_settings")
@pytest.mark.parametrize("channel", ["telegram", "whatsapp"])
async def test_a_list_of_long_pairs_fits_the_channel(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-A15, R-A21: the card, its next page, both searches and every question fit."""
    chat = await _shop_chat(db_pool, tmp_path, _LongPairs(), channel, _TEN_PAIRS_YAML)
    home = await _step(chat, await _step(chat, "/admin"), "Ajustes")
    group = await _step(chat, home, "Compras")
    card = await _step(chat, group, 0)
    second_page = await _step(chat, card, "Más")

    which = await _step(chat, second_page, "Quitar")
    confirm = await _step(chat, await _step(chat, which, "Más"), 0)
    card = await _step(chat, confirm, "Cancelar")

    await _step(chat, card, "Agregar")
    second = await _step(chat, await _step(chat, "Armado"), 0)
    preview = await _step(chat, await _step(chat, "Caja"), 1)
    assert second.rule_id == "AD-086"
    assert preview.rule_id == "AD-076"


@pytest.mark.usefixtures("empty_settings")
@pytest.mark.parametrize("channel", ["telegram", "whatsapp"])
async def test_every_single_value_kind_fits_the_channel(
    db_pool: Pool, tmp_path: Path, channel: Channel, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-A15, R-A17: percent, text, time, day and a long choice list, each card and question."""
    accounts = tuple((f"ACC{n}", f"Cuenta {n} {_LONG}") for n in range(1, 11))
    monkeypatch.setattr("integration.test_admin_settings_kinds.ACCOUNTS", accounts)
    chat = await _shop_chat(db_pool, tmp_path, Trade(), channel, TRADE_YAML)

    seen = 0
    for group_name in ("Horarios", "Ventas", "Compras", "Gastos"):
        home = await _step(chat, await _step(chat, "/admin"), "Ajustes")
        group = await _step(chat, home, group_name)
        for position in range(len(group.buttons) - 1):
            question = await _step(chat, await _step(chat, group, position), "Cambiar")
            if question.rule_id == "AD-083":
                await _step(chat, question, "Más")
            seen += 1

    assert seen == 10  # two of them the idle numbers (R-K47)


@pytest.mark.parametrize("channel", ["telegram", "whatsapp"])
async def test_a_persons_screen_fits_with_a_cover(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-A15, R-A22, R-E5: every area is reached, "Más" turning the list when they do not fit."""
    chat = await _chat(db_pool, tmp_path, channel)
    ends = datetime.now(UTC) + timedelta(days=7)
    profiles = list(load_config(_EXAMPLE_CONFIG).profiles)
    async with db_pool.connection() as conn:
        for holder in profiles:
            covered = next(other for other in profiles if other != holder)
            cover = store.Cover(holder, covered, frozenset({"ventas"}), ends)
            await store.add_cover(conn, cover, holder, datetime.now(UTC))
    people = await _step(chat, await _step(chat, await _step(chat, "/admin"), "Permisos"), "Ver permisos")

    person = await _step(chat, people, 0)

    assert person.rule_id == "AD-004"
    assert {"Correo", "Terminar encargo", "Más"} <= set(titles(person))

    later = await _step(chat, person, "Más")

    assert {"Correo", "Terminar encargo"} <= set(titles(later))
    shown = (*titles(person), *titles(later))
    offered = {title.split(" ", 1)[1] for title in shown if title.startswith(("Dar ", "Quitar "))}
    assert offered == set(AREA_TITLES.values())
    assert titles(await _step(chat, later, "Más")) == titles(person)


@pytest.mark.usefixtures("empty_settings")
@pytest.mark.parametrize("channel", ["telegram", "whatsapp"])
async def test_the_accounts_and_anexos_screens_fit_the_channel(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-A15, R-A26, R-A27: an account's card and preview, and eight long anexos."""
    chat = await _shop_chat(db_pool, tmp_path, bank_module(), channel, BANK_YAML)
    home = await _step(chat, await _step(chat, "/admin"), "Ajustes")
    card = await _step(chat, await _step(chat, home, "Cuentas"), 0)
    await _step(chat, await _step(chat, card, "Desactivar"), "Cancelar")

    anexos = "".join(f'      - {{code: "000{n}", address: "{"y" * 120}"}}\n' for n in range(1, 9))
    yaml_text = f"enabled: [admin, shop]\nmodules:\n  shop:\n    company_anexos:\n{anexos}"
    chat = await _shop_chat(db_pool, tmp_path, company_module(), channel, yaml_text)
    home = await _step(chat, await _step(chat, "/admin"), "Ajustes")
    card = await _step(chat, await _step(chat, home, "Empresa"), 0)
    await _step(chat, await _step(chat, card, "Quitar"), 0)
