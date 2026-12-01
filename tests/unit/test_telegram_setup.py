"""Tests for the Telegram setup calls (D186, D175)."""

from __future__ import annotations

import contextlib
import json
from collections.abc import AsyncIterator, Callable

import httpx
import pytest

from invoicebot.channels.telegram.client import TelegramClient
from invoicebot.channels.telegram.setup import (
    WebhookActive,
    WebhookInfo,
    delete_webhook,
    publish_menus,
    sender_ids,
    set_commands,
    set_webhook,
    webhook_info,
    webhook_stuck,
)
from invoicebot.config.models import Profile

# Split so the scanner does not read the synthetic value as a committed credential.
TOKEN = "123456" + ":ABC-fake-token"
SECRET = "fake-" + "webhook-secret"
Handler = Callable[[httpx.Request], httpx.Response]


@contextlib.asynccontextmanager
async def _make_client(handler: Handler) -> AsyncIterator[TelegramClient]:
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        yield TelegramClient(http, token=TOKEN)


def _private_update(user_id: int, username: str | None) -> dict[str, object]:
    """Build a getUpdates entry for a message this user sent in a private chat."""
    sender: dict[str, object] = {"id": user_id, "is_bot": False}
    if username is not None:
        sender["username"] = username
    return {
        "update_id": user_id,
        "message": {
            "message_id": user_id,
            "from": sender,
            "chat": {"id": user_id, "type": "private"},
            "text": "/start",
        },
    }


def _group_update(user_id: int) -> dict[str, object]:
    """Build a getUpdates entry for a message sent in a group chat."""
    return {
        "update_id": user_id,
        "message": {
            "message_id": user_id,
            "from": {"id": user_id, "is_bot": False},
            "chat": {"id": -1000000000000, "type": "group"},
            "text": "hola",
        },
    }


async def test_sender_ids_lists_each_private_sender_once_in_first_seen_order() -> None:
    """D186, D175: only private senders are listed, once each, in first-seen order."""
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            200,
            json={
                "ok": True,
                "result": [
                    _private_update(100000001, "a"),
                    _private_update(100000002, None),
                    _private_update(100000001, "a"),
                    _group_update(100000001),
                ],
            },
        )

    async with _make_client(handler) as client:
        senders = await sender_ids(client)

    assert senders == [(100000001, "a"), (100000002, None)]
    assert requests[0].url.path == f"/bot{TOKEN}/getUpdates"
    assert json.loads(requests[0].content) == {"allowed_updates": ["message"], "timeout": 0}


async def test_sender_ids_raises_webhook_active_on_409() -> None:
    """D186: a 409 answer means a webhook is set and raises WebhookActive."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            409,
            json={
                "ok": False,
                "error_code": 409,
                "description": "Conflict: can't use getUpdates method while webhook is active",
            },
        )

    async with _make_client(handler) as client:
        with pytest.raises(WebhookActive):
            await sender_ids(client)


async def test_set_webhook_posts_the_url_secret_and_keeps_pending_updates() -> None:
    """D201: setWebhook keeps pending updates and carries the URL, secret and allowed kinds (D186)."""
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"ok": True, "result": True})

    async with _make_client(handler) as client:
        await set_webhook(client, "https://h.example.ts.net/webhook/telegram", SECRET)

    assert requests[0].url.path == f"/bot{TOKEN}/setWebhook"
    assert json.loads(requests[0].content) == {
        "url": "https://h.example.ts.net/webhook/telegram",
        "secret_token": SECRET,
        "allowed_updates": ["message", "callback_query"],
        "drop_pending_updates": False,
    }


@pytest.mark.parametrize(
    "url",
    [
        "http://h.example.ts.net/webhook/telegram",
        "https://h.example.ts.net/webhook/whatsapp",
        "https://evil.example/x?/webhook/telegram",
        "https://h.example/webhook/telegram#x",
        "https:///webhook/telegram",
        "https://h.example/a/webhook/telegram",
    ],
)
async def test_set_webhook_refuses_a_bad_url_without_a_request(url: str) -> None:
    """D186: a URL that is not https or not the Telegram path is refused before any call."""
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"ok": True, "result": True})

    async with _make_client(handler) as client:
        with pytest.raises(ValueError, match="webhook/telegram"):
            await set_webhook(client, url, SECRET)

    assert requests == []


async def test_webhook_info_returns_the_reported_fields() -> None:
    """D186: getWebhookInfo's URL, pending count and last error become a WebhookInfo."""
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            200,
            json={
                "ok": True,
                "result": {
                    "url": "https://h.example.ts.net/webhook/telegram",
                    "pending_update_count": 3,
                    "last_error_date": 1700000000,
                    "last_error_message": "Wrong response from the webhook: 404 Not Found",
                },
            },
        )

    async with _make_client(handler) as client:
        info = await webhook_info(client)

    assert info == WebhookInfo(
        url="https://h.example.ts.net/webhook/telegram",
        pending=3,
        last_error_date=1700000000,
        last_error_message="Wrong response from the webhook: 404 Not Found",
    )
    assert requests[0].url.path == f"/bot{TOKEN}/getWebhookInfo"


async def test_webhook_info_without_the_error_fields_reports_none() -> None:
    """D186: a getWebhookInfo answer without error fields gives None for both."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "ok": True,
                "result": {
                    "url": "https://h.example.ts.net/webhook/telegram",
                    "pending_update_count": 0,
                },
            },
        )

    async with _make_client(handler) as client:
        info = await webhook_info(client)

    assert info.url == "https://h.example.ts.net/webhook/telegram"
    assert info.pending == 0
    assert info.last_error_date is None
    assert info.last_error_message is None


async def test_delete_webhook_keeps_the_pending_updates() -> None:
    """D186: deleteWebhook sends drop_pending_updates false in one request."""
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"ok": True, "result": True})

    async with _make_client(handler) as client:
        await delete_webhook(client)

    assert len(requests) == 1
    assert requests[0].url.path == f"/bot{TOKEN}/deleteWebhook"
    assert json.loads(requests[0].content) == {"drop_pending_updates": False}


async def test_set_commands_without_a_chat_id_uses_the_default_scope() -> None:
    """D187: setMyCommands carries the given entries in the bot's default scope."""
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"ok": True, "result": True})

    entries = [("factura", "Upload an invoice"), ("estado", "Show the status")]
    async with _make_client(handler) as client:
        await set_commands(client, entries)

    assert requests[0].url.path == f"/bot{TOKEN}/setMyCommands"
    assert json.loads(requests[0].content) == {
        "commands": [
            {"command": "factura", "description": "Upload an invoice"},
            {"command": "estado", "description": "Show the status"},
        ],
        "scope": {"type": "default"},
    }


async def test_set_commands_with_a_chat_id_scopes_the_menu_to_that_chat() -> None:
    """D187: a given chat id narrows the menu's scope to that chat."""
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"ok": True, "result": True})

    async with _make_client(handler) as client:
        await set_commands(client, [("start", "Begin")], chat_id=100000001)

    assert json.loads(requests[0].content) == {
        "commands": [{"command": "start", "description": "Begin"}],
        "scope": {"type": "chat", "chat_id": 100000001},
    }


async def test_set_commands_with_no_entries_sends_an_empty_list() -> None:
    """D187: no entries sends an empty commands list, clearing the menu."""
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"ok": True, "result": True})

    async with _make_client(handler) as client:
        await set_commands(client, [])

    assert json.loads(requests[0].content) == {"commands": [], "scope": {"type": "default"}}


def _profile(*, admin: bool, telegram_user_id: int | None) -> Profile:
    """Build one synthetic profile for the menu tests (D187)."""
    return Profile(
        name="Synthetic",
        legal_name="SYNTHETIC",
        flows=["personal_google"],
        admin=admin,
        telegram_user_id=telegram_user_id,
    )


async def test_publish_menus_sets_the_default_then_the_admins_chat_menu() -> None:
    """D187: the default menu goes first, then one chat-scoped menu per admin with a Telegram id."""
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"ok": True, "result": True})

    profiles = {
        "100000001": _profile(admin=True, telegram_user_id=100000001),
        "assistant": _profile(admin=False, telegram_user_id=100000002),
    }
    user_entries = [("factura", "Upload an invoice")]
    admin_entries = [("factura", "Upload an invoice"), ("gaps", "Show the gaps")]

    async with _make_client(handler) as client:
        names = await publish_menus(client, profiles, user_entries, admin_entries)

    assert names == ["default", "100000001"]
    assert len(requests) == 2
    default_menu, admin_menu = (json.loads(request.content) for request in requests)
    assert default_menu["scope"] == {"type": "default"}
    assert default_menu["commands"] == [{"command": "factura", "description": "Upload an invoice"}]
    assert admin_menu["scope"] == {"type": "chat", "chat_id": 100000001}
    assert admin_menu["commands"] == [
        {"command": "factura", "description": "Upload an invoice"},
        {"command": "gaps", "description": "Show the gaps"},
    ]


async def test_publish_menus_skips_an_admin_without_a_telegram_id() -> None:
    """D187: an admin profile with no telegram_user_id gets no chat-scoped request."""
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"ok": True, "result": True})

    async with _make_client(handler) as client:
        names = await publish_menus(
            client,
            {"owner": _profile(admin=True, telegram_user_id=None)},
            [("factura", "Upload an invoice")],
            [("gaps", "Show the gaps")],
        )

    assert names == ["default"]
    assert len(requests) == 1
    assert json.loads(requests[0].content)["scope"] == {"type": "default"}


async def _chat_menus(
    profiles: dict[str, Profile],
    extra: dict[str, list[tuple[str, str]]] | None,
    extra_people: dict[str, int] | None = None,
) -> tuple[list[str], list[dict[str, object]]]:
    """Publish with fixed entries; return the names and every setMyCommands body."""
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"ok": True, "result": True})

    async with _make_client(handler) as client:
        names = await publish_menus(
            client, profiles, [("factura", "Upload")], [("gaps", "Gaps")], extra, extra_people
        )
    return names, [json.loads(request.content) for request in requests]


async def test_publish_menus_without_extra_matches_the_plain_call() -> None:
    """R-K11: an empty extra changes nothing: a non-admin gets no chat menu."""
    names, bodies = await _chat_menus({"p": _profile(admin=False, telegram_user_id=1)}, {})
    assert names == ["default"]
    assert len(bodies) == 1


async def test_publish_menus_gives_a_non_admin_with_extra_the_user_entries_plus_extra() -> None:
    """R-K11: a non-admin with module entries gets a chat menu of user entries then extras."""
    names, bodies = await _chat_menus(
        {"p": _profile(admin=False, telegram_user_id=7)}, {"p": [("personas", "People")]}
    )
    assert names == ["default", "p"]
    assert bodies[1]["scope"] == {"type": "chat", "chat_id": 7}
    assert bodies[1]["commands"] == [
        {"command": "factura", "description": "Upload"},
        {"command": "personas", "description": "People"},
    ]


async def test_publish_menus_appends_extra_to_the_admin_entries() -> None:
    """R-K11: an admin's chat menu is the admin entries then the extras."""
    _, bodies = await _chat_menus(
        {"a": _profile(admin=True, telegram_user_id=9)}, {"a": [("personas", "People")]}
    )
    assert bodies[1]["commands"] == [
        {"command": "gaps", "description": "Gaps"},
        {"command": "personas", "description": "People"},
    ]


async def test_publish_menus_skips_a_non_admin_with_extra_but_no_telegram_id() -> None:
    """R-K11: extras without a telegram_user_id get no chat menu."""
    names, bodies = await _chat_menus(
        {"p": _profile(admin=False, telegram_user_id=None)}, {"p": [("personas", "People")]}
    )
    assert names == ["default"]
    assert len(bodies) == 1


async def test_publish_menus_without_extra_people_matches_the_plain_call() -> None:
    """R-K15: no extra_people publishes only the default menu for a non-admin."""
    names, bodies = await _chat_menus({}, {"p-1": [("ventas", "Sales")]}, None)
    assert names == ["default"]
    assert len(bodies) == 1


async def test_publish_menus_gives_a_database_person_a_menu_of_only_its_extra() -> None:
    """R-K15, R-K21: a database person with extra entries gets a chat menu of exactly those entries."""
    names, bodies = await _chat_menus({}, {"p-1": [("ventas", "Sales")]}, {"p-1": 7})
    assert names == ["default", "p-1"]
    assert bodies[1]["scope"] == {"type": "chat", "chat_id": 7}
    assert bodies[1]["commands"] == [{"command": "ventas", "description": "Sales"}]


async def test_publish_menus_gives_a_database_person_without_extra_an_empty_menu() -> None:
    """R-K21: a database person with no commands gets its own empty menu, not capture's."""
    names, bodies = await _chat_menus({}, {}, {"p-1": 7})
    assert names == ["default", "p-1"]
    assert len(bodies) == 2
    assert bodies[1] == {"commands": [], "scope": {"type": "chat", "chat_id": 7}}


def _pending_handler(counts: list[int], calls: list[str]) -> Handler:
    """Answer each getWebhookInfo with the next pending count."""

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        return httpx.Response(200, json={"ok": True, "result": {"pending_update_count": counts.pop(0)}})

    return handler


class _FakeSleep:
    """Record the seconds each sleep was asked for, without waiting."""

    def __init__(self) -> None:
        self.waits: list[float] = []

    async def __call__(self, seconds: float) -> None:
        self.waits.append(seconds)


async def test_webhook_stuck_with_nothing_pending_returns_zero_without_sleeping() -> None:
    """D201: no pending updates means the route delivers; one call, no wait."""
    calls: list[str] = []
    sleep = _FakeSleep()

    async with _make_client(_pending_handler([0], calls)) as client:
        assert await webhook_stuck(client, 60, sleep) == 0

    assert len(calls) == 1
    assert sleep.waits == []


async def test_webhook_stuck_that_drains_after_the_wait_returns_zero() -> None:
    """D201: pending 2 then 0 after one sleep of wait_s is not stuck."""
    calls: list[str] = []
    sleep = _FakeSleep()

    async with _make_client(_pending_handler([2, 0], calls)) as client:
        assert await webhook_stuck(client, 60, sleep) == 0

    assert len(calls) == 2
    assert sleep.waits == [60]


async def test_webhook_stuck_that_grows_returns_the_second_count() -> None:
    """D201: pending 2 then 3 is stuck; the second count is returned."""
    sleep = _FakeSleep()

    async with _make_client(_pending_handler([2, 3], [])) as client:
        assert await webhook_stuck(client, 60, sleep) == 3

    assert sleep.waits == [60]


async def test_webhook_stuck_that_drains_slowly_returns_zero() -> None:
    """D201: pending 5 then 2 is draining, not stuck."""
    async with _make_client(_pending_handler([5, 2], [])) as client:
        assert await webhook_stuck(client, 60, _FakeSleep()) == 0


async def test_webhook_stuck_that_does_not_move_returns_the_count() -> None:
    """D201: pending 2 then 2 is stuck; the count is returned."""
    async with _make_client(_pending_handler([2, 2], [])) as client:
        assert await webhook_stuck(client, 60, _FakeSleep()) == 2
