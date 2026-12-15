"""What a customer's mail and "Enviar" answer, on both channels (R-Q19)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio

from integration import catalog_chat
from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    CHANNELS,
    OWNER,
    Channel,
    clean_catalog_chat,
)
from integration.sales_pay_chat import clean_payments  # noqa: F401  autouse once imported
from integration.test_sales_mail_events import _bounce, _told
from integration.test_sales_send import Desk, clean  # noqa: F401  clean is autouse once imported
from invoicebot.config.models import Config
from invoicebot.kernel import wiring
from invoicebot.kernel.mail_watch import MailWatch
from invoicebot.store.db import Pool

pytestmark = pytest.mark.asyncio(loop_scope="session")
_BUYER = "compras@example.com"

type Watched = tuple[Desk, MailWatch]


@pytest_asyncio.fixture(loop_scope="session", params=CHANNELS)
async def watched(
    request: pytest.FixtureRequest, db_pool: Pool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[Watched]:
    """A priced draft on one channel, and its mail watch past the first look."""
    built: list[MailWatch] = []

    class Kept(MailWatch):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            built.append(self)

    monkeypatch.setattr(wiring, "MailWatch", Kept)
    channel: Channel = request.param
    example = catalog_chat._config

    def on_channel() -> Config:
        """The owner prefers this channel, so the watch's notices go there too."""
        cfg = example()
        owner = cfg.profiles[OWNER].model_copy(update={"preferred_channel": channel})
        return cfg.model_copy(update={"profiles": {**cfg.profiles, OWNER: owner}})

    monkeypatch.setattr(catalog_chat, "_config", on_channel)
    desk = Desk(db_pool)
    await desk.open(tmp_path, [_BUYER], channel)
    (watch,) = built
    await watch.tick()
    yield desk, watch


def _titles(message: Any) -> list[str]:
    return [button.title for button in message.buttons]


async def test_send_answers_and_mails_once(watched: Watched) -> None:
    """R-Q19, R-Q33: VE-038 and one mail; a second press shows the card (R-Q38)."""
    desk, _watch = watched

    replies = await desk.press()

    assert [reply.rule_id for reply in replies] == ["VE-038"]
    assert [r.rule_id for r in await desk.press()] == ["VE-051"]
    assert [mail.to for mail in desk.mail.sent] == [(_BUYER,)]


async def test_a_reply_is_told_with_its_answers(watched: Watched) -> None:
    """R-Q19, R-Q37: the notice carries its three buttons, and one of them answers."""
    desk, watch = watched
    await desk.press()
    await watch.tick()
    ((thread,),) = await desk.sql("SELECT thread_id FROM sales_quotes")
    desk.mail.add(thread, sender=_BUYER, snippet="Conforme", verified=True)

    (notice,) = await _told(desk, watch)

    assert notice.channel == desk.channel
    assert _titles(notice) == ["Aceptó, sin pago", "Otra cosa"]  # no "pagó" with expenses off
    await desk.chat.press(notice.buttons[0].id)
    assert await desk.sql("SELECT state FROM sales_quotes") == [("accepted",)]


async def test_a_mail_request_is_told(watched: Watched) -> None:
    """R-Q19, R-Q24: VE-014 with its three buttons, and "No es una solicitud" closes it."""
    desk, watch = watched
    body = "Buenos días,\n5 agua ejemplo 1 l"
    desk.mail.add("t-asks", sender=_BUYER, subject="Pedido", body=body, verified=True)

    (notice,) = await _told(desk, watch)

    assert notice.rule_id == "VE-014"
    assert notice.channel == desk.channel
    assert _titles(notice) == ["Revisar borrador", "Ver correo", "No es una solicitud"]
    assert [r.rule_id for r in await desk.chat.press(notice.buttons[2].id)] == ["VE-017"]


async def test_a_bounce_is_told_and_the_address_corrected(watched: Watched) -> None:
    """R-Q19, R-Q46: VE-086, "Corregir correo", then the card."""
    desk, watch = watched
    await desk.press()
    await _bounce(desk)

    (notice,) = [m for m in await _told(desk, watch) if m.rule_id == "VE-086"]

    assert notice.channel == desk.channel
    assert _titles(notice) == ["Corregir correo", "Ver tarjeta", "Más tarde"]
    assert [r.rule_id for r in await desk.chat.press(notice.buttons[0].id)] == ["VE-087"]
    assert (await desk.chat.send("nuevo@example.com"))[-1].rule_id == "VE-032"
