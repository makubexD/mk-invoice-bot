"""The running bot publishes the Telegram Menú at each start (admin spec R-A31)."""

import asyncio
import json
from collections.abc import Callable
from pathlib import Path
from typing import cast

import httpx
import pytest

from invoicebot.channels.telegram.client import TelegramError
from invoicebot.config.loader import load_config
from invoicebot.config.models import Config
from invoicebot.secrets import SecretStore
from invoicebot.store.db import Pool
from invoicebot.wiring.telegram import menus_at_start

_EXAMPLE_CONFIG = Path(__file__).parents[2] / "config" / "example.yaml"
_SECRETS = {"telegram_bot_token": "123:test", "telegram_webhook_secret": "s" * 40}
#: Without ERP the task never opens the database.
_NO_POOL = cast("Pool", None)


def _config(*, telegram: bool = True) -> Config:
    cfg = load_config(_EXAMPLE_CONFIG)
    channels = [
        c.model_copy(update={"enabled": telegram}) if c.kind == "telegram" else c for c in cfg.channels
    ]
    profiles = {
        name: p.model_copy(update={"telegram_user_id": 100 + number, "admin": True})
        for number, (name, p) in enumerate(cfg.profiles.items())
    }
    return cfg.model_copy(update={"channels": channels, "profiles": profiles})


def _transport(chats: list[int | None], status: Callable[[int | None], int]) -> httpx.MockTransport:
    def answer(request: httpx.Request) -> httpx.Response:
        scope = json.loads(request.content).get("scope", {})
        chat_id = scope.get("chat_id")
        chats.append(chat_id)
        code = status(chat_id)
        body = {"ok": True, "result": True} if code == 200 else {"ok": False, "error_code": code}
        return httpx.Response(code, json=body)

    return httpx.MockTransport(answer)


async def _run(cfg: Config, chats: list[int | None], status: Callable[[int | None], int]) -> bool:
    """Run the task over a fake Bot API; return whether it was still idling when stopped."""
    store = SecretStore(_SECRETS)
    async with httpx.AsyncClient(transport=_transport(chats, status)) as http:
        publish = menus_at_start(cfg, store, http, _NO_POOL, None)
        assert publish is not None
        task = asyncio.ensure_future(publish())
        done, _ = await asyncio.wait({task}, timeout=0.2)
        if done:
            task.result()
        task.cancel()
        return not done


async def test_it_publishes_every_menu_once_then_idles() -> None:
    """R-A31: the default Menú and each admin's, one time."""
    cfg, chats = _config(), []

    assert await _run(cfg, chats, lambda _chat: 200)
    assert chats == [None, *(p.telegram_user_id for p in cfg.profiles.values())]


async def test_a_chat_refused_for_good_stops_neither_the_others_nor_the_task() -> None:
    """R-A31: someone who never opened the bot must not make it publish in a loop."""
    cfg, chats = _config(), []

    assert await _run(cfg, chats, lambda chat: 400 if chat == 100 else 200)
    assert len(chats) == len(cfg.profiles) + 1


@pytest.mark.parametrize("code", [429, 500])
async def test_a_failure_that_can_pass_ends_the_task_to_be_retried(code: int) -> None:
    """R-A31: the supervisor restarts the task."""
    with pytest.raises(TelegramError):
        await _run(_config(), [], lambda _chat: code)


async def test_there_is_no_task_without_telegram() -> None:
    """R-A31: nothing to publish when the channel is off."""
    async with httpx.AsyncClient() as http:
        store = SecretStore(_SECRETS)
        assert menus_at_start(_config(telegram=False), store, http, _NO_POOL, None) is None
