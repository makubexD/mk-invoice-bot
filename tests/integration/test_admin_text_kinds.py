"""Mensajes → Correos and Hojas: the texts written outside the chat (admin spec R-A28)."""

from collections.abc import AsyncIterator
from pathlib import Path

import pytest
import pytest_asyncio

from integration.admin_chat import OWNER, Pool, titles
from integration.settings_shop import Shop, start
from integration.test_admin_settings_change import Owner
from invoicebot.kernel.access import Roles
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.registry import Module
from invoicebot.kernel.text_check import EMAIL_BODY, EMAIL_SUBJECT, SHEET_ROW, SIGNATURE
from invoicebot.kernel.text_store import stored_texts
from invoicebot.kernel.texts import Catalog
from invoicebot.kernel.wiring import ModuleDeps

pytestmark = [pytest.mark.asyncio(loop_scope="session"), pytest.mark.usefixtures("empty_settings")]

CATALOG = Catalog(
    "SH-",
    {
        "SH-1": "Asunto de ejemplo",
        "SH-2": "Cuerpo de ejemplo",
        "SH-3": "Firma de ejemplo",
        "SH-4": "Fila de ejemplo",
        "SH-5": "Un mensaje del chat",
    },
    title="Tienda",
    kinds={"SH-1": EMAIL_SUBJECT, "SH-2": EMAIL_BODY, "SH-3": SIGNATURE, "SH-4": SHEET_ROW},
)


async def _ignore(*_args: object) -> None:
    return None


class Writer(Shop):
    """A made-up module with one text of each kind written outside the chat."""

    def build(self, erp: ErpConfig, roles: Roles, deps: ModuleDeps | None) -> Module:
        return Module(
            name="shop",
            area="admin",
            title="Tienda",
            commands=(),
            button_prefix="sh_",
            handle=_ignore,
            catalog=CATALOG,
        )


@pytest_asyncio.fixture(loop_scope="session")
async def owner(db_pool: Pool, tmp_path: Path) -> AsyncIterator[Owner]:
    writer = Writer()
    yield Owner(await start(db_pool, tmp_path, writer), writer)
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM channel_windows WHERE recipient = %s", (OWNER,))
        await conn.execute("DELETE FROM k_texts")


@pytest.mark.parametrize(("title", "ids"), [("Correos", ["SH-1", "SH-2", "SH-3"]), ("Hojas", ["SH-4"])])
async def test_mensajes_lists_the_texts_of_its_kinds(owner: Owner, title: str, ids: list[str]) -> None:
    """R-A28: each list holds only its kinds, and "Volver" goes back to Mensajes."""
    [home] = await owner.say(button_id="ad_m_home")

    [listed] = await owner.press(home, title)

    assert listed.rule_id == "AD-046"
    assert [button.title.split()[0] for button in listed.buttons[:-1]] == ids
    [back] = await owner.press(listed, "Volver")
    assert titles(back) == titles(home)


async def test_a_mail_body_of_the_longest_length_is_previewed_and_saved(owner: Owner, db_pool: Pool) -> None:
    """R-A6, R-A8: 2,000 characters are saved; the preview with buttons is cut to fit."""
    body = "x" * 2000
    [_preview, card] = await owner.say(button_id="ad_m_card_SH-2")
    [question] = await owner.press(card, "Cambiar")
    assert question.rule_id == "AD-049"

    [preview] = await owner.say(body)

    assert preview.rule_id == "AD-050"
    assert len(preview.text) <= 1024
    await owner.press(preview, "Guardar")
    async with db_pool.connection() as conn:
        assert [(row.text_id, row.body) for row in await stored_texts(conn)] == [("SH-2", body)]
