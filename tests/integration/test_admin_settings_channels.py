"""R-A15: the Ajustes screens over the real expenses and bank settings fit both channels (R-K16)."""

from pathlib import Path

import pytest

from integration.admin_chat import OWNER, Channel, Chat, Pool
from integration.catalog_db import COMPANY_RUC, catalog_fake_sunat
from integration.expenses_fakes import FakeFolders, FakeMedia, FakeSheet
from invoicebot.channels.base import (
    BUTTON_DESCRIPTION_MAX,
    BUTTONS_LABEL_MAX_CHARS,
    OutboundMessage,
)
from invoicebot.config.loader import load_config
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
        pdf_unlocker=HelperUnlocker(passwords=(), slot=HEAVY),
    )
    erp = await erp_wiring(pool, tmp_path, load_config(_EXAMPLE_CONFIG), AVAILABLE, deps=deps)
    assert erp is not None
    return Chat(pool, erp.front_door, channel)


def _fits(reply: OutboundMessage) -> None:
    assert len(reply.buttons) <= _LIST_ROWS_MAX, reply.rule_id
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
    assert len(names) == 5  # the expenses module's four and the bank's one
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
