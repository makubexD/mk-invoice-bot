"""Admin → Mensajes over the front door: find, read, change and restore a text (admin spec R-A9 on)."""

import itertools
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from invoicebot.channels.base import InboundMessage, OutboundMessage
from invoicebot.channels.fake import FakeChannel
from invoicebot.config.loader import load_config
from invoicebot.kernel.front_door import FrontDoor
from invoicebot.kernel.text_store import StoredText, save_text
from invoicebot.kernel.wiring import erp_wiring
from invoicebot.modules import AVAILABLE
from invoicebot.queue.outbox import OutboxSender

pytestmark = [pytest.mark.asyncio(loop_scope="session"), pytest.mark.usefixtures("empty_texts")]

type Channel = Literal["telegram", "whatsapp"]
type Pool = AsyncConnectionPool[AsyncConnection[Any]]

EXAMPLE_CONFIG = Path(__file__).resolve().parents[2] / "config" / "example.yaml"
OWNER = "yo"
_NEXT_ID = itertools.count(1)


@dataclass
class Chat:
    """The owner talking to the admin module on one channel."""

    pool: Pool
    front_door: FrontDoor
    channel: Channel
    fake: FakeChannel = field(default_factory=FakeChannel)

    async def send(self, text: str = "", button_id: str | None = None) -> list[OutboundMessage]:
        """Deliver one message and return what it answered, in order."""
        msg = InboundMessage(
            channel=self.channel,
            external_id=f"msgs-{next(_NEXT_ID)}",
            profile_id=OWNER,
            sender_role="owner",
            text=text,
            button_id=button_id,
            received_at=datetime.now(UTC),
        )
        before = len(self.fake.sent)
        async with self.pool.connection() as conn:
            assert await self.front_door(conn, msg)
        await OutboxSender(self.pool, {self.channel: self.fake.transport()}).send_pending()
        return self.fake.sent[before:]

    async def press(self, reply: OutboundMessage, title: str) -> list[OutboundMessage]:
        """Press the button of ``reply`` titled ``title``."""
        [button] = [b for b in reply.buttons if b.title == title]
        return await self.send(button_id=button.id)

    async def mensajes(self) -> OutboundMessage:
        """Open /admin, then Mensajes, and return its home."""
        [menu] = await self.send("/admin")
        [home] = await self.press(menu, "Mensajes")
        assert home.rule_id == "AD-039"
        return home


def titles(reply: OutboundMessage) -> list[str]:
    return [b.title for b in reply.buttons]


async def _start(pool: Pool, tmp_path: Path, channel: Channel, enabled: str = "admin") -> Chat:
    async with pool.connection() as conn:
        for table in ("outbox", "k_grants", "k_audit", "k_focus", "k_people"):
            await conn.execute(f"DELETE FROM {table}")  # noqa: S608 - fixed table names
    (tmp_path / "erp.yaml").write_text(f"enabled: [{enabled}]\n", encoding="utf-8")
    erp = await erp_wiring(pool, tmp_path, load_config(EXAMPLE_CONFIG), AVAILABLE)
    assert erp is not None
    return Chat(pool, erp.front_door, channel)


@pytest_asyncio.fixture(loop_scope="session")
async def chat(db_pool: Pool, tmp_path: Path) -> AsyncIterator[Chat]:
    """A Telegram chat over clean kernel tables with only the admin module."""
    yield await _start(db_pool, tmp_path, "telegram")
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM channel_windows WHERE recipient = %s", (OWNER,))


async def _store(pool: Pool, text_id: str, body: str) -> None:
    async with pool.connection() as conn:
        await save_text(conn, StoredText(text_id, body, OWNER, datetime(2026, 12, 5, 15, 0, tzinfo=UTC)))


async def test_the_home_offers_changed_by_area_and_back(chat: Chat) -> None:
    """R-A9: Mensajes asks for a word or a code; "Volver" goes to the menu."""
    home = await chat.mensajes()

    assert titles(home) == ["Cambiados", "Por área", "Volver"]
    [menu] = await chat.press(home, "Volver")
    assert menu.rule_id == "AD-001"


async def test_a_search_lists_the_hits_with_their_codes(chat: Chat) -> None:
    """R-A9: each row is a code and the start of its text, at most 20 characters."""
    await chat.mensajes()

    [found] = await chat.send("enlace")

    assert found.rule_id == "AD-040"
    assert "«enlace»" in found.text
    assert titles(found)[-1] == "Volver"
    assert any(title.startswith("AD-012 Envía") for title in titles(found))
    assert all(len(title) <= 20 for title in titles(found))


async def test_a_long_result_comes_in_pages_of_eight(chat: Chat) -> None:
    """R-A9: eight to a page, then "Más" and "Volver"."""
    await chat.mensajes()

    [first] = await chat.send("AD-0")
    [second] = await chat.press(first, "Más")

    assert len(first.buttons) == 10
    assert titles(first)[-2:] == ["Más", "Volver"]
    assert second.rule_id == "AD-040"
    assert not {b.id for b in first.buttons[:8]} & {b.id for b in second.buttons[:8]}


async def test_no_hit_says_so_and_the_next_word_searches_again(chat: Chat) -> None:
    """R-A9, R-A23: the query is shown back cut to 40, and "gastos" is a word to search."""
    await chat.mensajes()

    [none] = await chat.send("z" * 60)
    [again] = await chat.send("gastos")

    assert none.rule_id == "AD-042"
    assert f"«{'z' * 40}»" in none.text
    assert again.rule_id in {"AD-040", "AD-042"}


async def test_an_exact_code_opens_its_card(chat: Chat) -> None:
    """R-A11: the preview comes first, then the card with what the bot fills in."""
    await chat.mensajes()

    preview, card = await chat.send("ad-012")

    assert preview.rule_id == "AD-041"
    assert "https://t.me/ejemplo_bot" in preview.text
    assert card.rule_id == "AD-047"
    assert "AD-012 · Admin\nTexto (original):" in card.text
    assert "{name} el nombre de la persona; {link} el enlace de invitación." in card.text
    assert titles(card) == ["Cambiar", "Volver"]


async def test_a_changed_text_says_who_and_when(db_pool: Pool, tmp_path: Path) -> None:
    """R-A10, R-A11: "Cambiados" lists it, and its card offers "Original"."""
    await _store(db_pool, "AD-039", "Escribe lo que buscas.")
    await _store(db_pool, "AD-012", "Roto, sin partes.")
    chat = await _start(db_pool, tmp_path, "telegram")
    [menu] = await chat.send("/admin")
    [home] = await chat.press(menu, "Mensajes")

    [changed] = await chat.press(home, "Cambiados")
    _, card = await chat.press(changed, titles(changed)[0])

    assert "Escribe lo que buscas." in home.text
    assert changed.rule_id == "AD-044"
    assert titles(changed) == ["AD-039 Escribe lo qu", "Volver"]
    assert "cambiado el 05/12 por" in card.text
    assert titles(card) == ["Cambiar", "Original", "Volver"]


async def test_with_nothing_changed_cambiados_says_so(chat: Chat) -> None:
    """R-A10: no changed message."""
    home = await chat.mensajes()

    [reply] = await chat.press(home, "Cambiados")

    assert reply.rule_id == "AD-043"
    assert titles(reply) == ["Volver"]


async def test_por_area_lists_only_the_enabled_catalogs(chat: Chat) -> None:
    """R-A10: a disabled module's texts are neither listed nor found."""
    home = await chat.mensajes()

    [areas] = await chat.press(home, "Por área")
    [general] = await chat.press(areas, "General")
    [none] = await chat.send("CA-001")

    assert titles(areas) == ["General", "Admin", "Volver"]
    assert general.rule_id == "AD-046"
    assert "Mensajes de General: " in general.text
    assert none.rule_id == "AD-042"


async def test_the_longest_changed_text_can_still_be_shown(db_pool: Pool, tmp_path: Path) -> None:
    """R-A8: the card of a 600-character text and its preview are both sendable."""
    await _store(db_pool, "AD-039", "a" * 600)
    chat = await _start(db_pool, tmp_path, "whatsapp")
    await chat.send("/admin")
    await chat.send(button_id="ad_m_home")

    preview, card = await chat.send("AD-039")

    assert len(preview.text) <= 4096
    assert len(card.text) <= 1024


async def test_a_button_for_a_text_that_no_longer_exists_shows_the_home(chat: Chat) -> None:
    """R-A9: an old button never fails."""
    await chat.mensajes()

    [reply] = await chat.send(button_id="ad_m_card_ZZ-999")

    assert reply.rule_id == "AD-039"
