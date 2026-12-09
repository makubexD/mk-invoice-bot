"""The one-off Bot API setup calls: sender ids, the webhook and the Menú (D186, D187).

Functions take a ``TelegramClient`` and use its ``call``.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from urllib.parse import urlsplit

from invoicebot.channels.telegram.client import (
    OK_STATUS,
    TelegramClient,
    TelegramError,
    int_value,
)
from invoicebot.config.models import Profile

WEBHOOK_PATH = "/webhook/telegram"  # D186: the path the funnel and the API route share
WEBHOOK_ACTIVE_STATUS = 409  # getUpdates is refused while a webhook is set
STUCK_WAIT_S = 60  # D201: how long pending updates get to drain before the route counts as stuck


class WebhookActive(Exception):
    """``getUpdates`` is refused because a webhook is set (D186)."""


@dataclass(frozen=True)
class WebhookInfo:
    """What ``getWebhookInfo`` reports: URL, pending count and last error (D186)."""

    url: str
    pending: int
    last_error_date: int | None
    last_error_message: str | None


def _private_sender(update: object) -> tuple[int, str | None] | None:
    """Return the sender of a private update, or None when it is not one (D175)."""
    if not isinstance(update, dict):
        return None
    message = update.get("message")
    if not isinstance(message, dict):
        return None
    chat = message.get("chat")
    sender = message.get("from")
    if not isinstance(chat, dict) or not isinstance(sender, dict):
        return None
    if chat.get("type") != "private":
        return None
    chat_id = int_value(chat.get("id"))
    sender_id = int_value(sender.get("id"))
    if chat_id is None or sender_id is None or chat_id != sender_id:
        return None
    username = sender.get("username")
    return sender_id, username if isinstance(username, str) else None


async def sender_ids(client: TelegramClient) -> list[tuple[int, str | None]]:
    """List the pending updates' private senders, first seen, each id once (D186, D175).

    Message text is never read. Raises ``WebhookActive`` when Telegram answers 409.
    """
    # shortcut: one getUpdates returns at most 100 updates, so senders beyond those are missed;
    # fine for a handful of owner profiles.
    try:
        result = await client.call("getUpdates", {"allowed_updates": ["message"], "timeout": 0})
    except TelegramError as error:
        if error.status == WEBHOOK_ACTIVE_STATUS:
            raise WebhookActive from error
        raise
    if not isinstance(result, list):
        return []
    senders: dict[int, str | None] = {}
    for update in result:
        sender = _private_sender(update)
        if sender is not None and sender[0] not in senders:
            senders[sender[0]] = sender[1]
    return list(senders.items())


async def set_webhook(client: TelegramClient, url: str, secret: str) -> None:
    """Register the bot's webhook with the stored secret (D186).

    Re-registering keeps Telegram's pending updates, so re-pointing the webhook
    to a new tunnel URL loses nothing (D201).

    Raises ``ValueError`` for a URL that is not ``https://`` with a host, the path
    ``/webhook/telegram`` and no query or fragment.
    """
    parts = urlsplit(url)
    if (
        parts.scheme != "https"
        or not parts.netloc
        or parts.path != WEBHOOK_PATH
        or parts.query
        or parts.fragment
    ):
        raise ValueError(f"the webhook URL must be https://<host>{WEBHOOK_PATH}")
    await client.call(
        "setWebhook",
        {
            "url": url,
            "secret_token": secret,
            "allowed_updates": ["message", "callback_query"],
            "drop_pending_updates": False,
        },
    )


async def webhook_info(client: TelegramClient) -> WebhookInfo:
    """Return the webhook's URL, pending update count and last error (D186)."""
    result = await client.call("getWebhookInfo", {})
    if not isinstance(result, dict):
        raise TelegramError(status=OK_STATUS, message="getWebhookInfo result is not an object")
    url = result.get("url")
    last_error_message = result.get("last_error_message")
    return WebhookInfo(
        url=url if isinstance(url, str) else "",
        pending=int_value(result.get("pending_update_count")) or 0,
        last_error_date=int_value(result.get("last_error_date")),
        last_error_message=last_error_message if isinstance(last_error_message, str) else None,
    )


async def webhook_stuck(
    client: TelegramClient,
    wait_s: float,
    sleep: Callable[[float], Awaitable[None]],
) -> int:
    """Return the pending count when Telegram is stuck on updates it cannot deliver, else 0 (D201).

    No pending updates returns 0 at once; otherwise it waits ``wait_s`` and reads the count again.
    The route is stuck only when the second count is above 0 and not below the first: a queue that
    drains, even slowly, is delivering.
    """
    first = (await webhook_info(client)).pending
    if first == 0:
        return 0
    await sleep(wait_s)
    second = (await webhook_info(client)).pending
    return second if second > 0 and second >= first else 0


async def delete_webhook(client: TelegramClient) -> None:
    """Delete the bot's webhook without dropping the pending updates (D186)."""
    await client.call("deleteWebhook", {"drop_pending_updates": False})


async def set_commands(
    client: TelegramClient,
    entries: Sequence[tuple[str, str]],
    chat_id: int | None = None,
) -> None:
    """Publish the command menu for every chat, or only for ``chat_id`` (D187).

    ``entries`` are the ``(command, description)`` pairs the caller took from
    the registry; the scope is the bot's default menu unless a chat is given.
    """
    if chat_id is None:
        scope: dict[str, object] = {"type": "default"}
    else:
        scope = {"type": "chat", "chat_id": chat_id}
    commands = [{"command": command, "description": description} for command, description in entries]
    await client.call("setMyCommands", {"commands": commands, "scope": scope})


async def publish_menus(
    client: TelegramClient,
    profiles: Mapping[str, Profile],
    user_entries: Sequence[tuple[str, str]],
    admin_entries: Sequence[tuple[str, str]],
    extra: Mapping[str, Sequence[tuple[str, str]]] | None = None,
    extra_people: Mapping[str, int] | None = None,
) -> list[str]:
    """Set the default menu, then each chat-scoped one; return what was set (D187).

    A profile with a ``telegram_user_id`` gets a chat menu when it is an admin or has
    ``extra`` entries (its module commands, by profile id). The menu is the base entries
    (the admin's or the user's) followed by the extras. ``extra_people`` maps a database
    person's profile id to a Telegram id; each one gets a chat menu of only its ``extra``
    entries, since a database person has no capture entries; the caller decides what one with
    no module commands gets (R-K15, R-K21). The returned names are ``"default"`` first,
    then the profile ids that got a chat menu.

    A refused chat does not stop the others; its ``TelegramError`` is raised once all were
    tried, one worth trying again before one that is refused for good.
    """
    extras = extra or {}
    await set_commands(client, user_entries)
    chats: list[tuple[str, int, list[tuple[str, str]]]] = []
    for profile_id, profile in profiles.items():
        own = extras.get(profile_id, [])
        if profile.telegram_user_id is None or not (profile.admin or own):
            continue
        base = admin_entries if profile.admin else user_entries
        chats.append((profile_id, profile.telegram_user_id, [*base, *own]))
    for profile_id, telegram_id in (extra_people or {}).items():
        chats.append((profile_id, telegram_id, list(extras.get(profile_id) or [])))
    names = ["default"]
    refused: list[TelegramError] = []
    for profile_id, chat_id, entries in chats:
        try:
            await set_commands(client, entries, chat_id=chat_id)
        except TelegramError as error:
            refused.append(error)
        else:
            names.append(profile_id)
    if refused:
        raise next((error for error in refused if not refused_for_good(error)), refused[0])
    return names


def refused_for_good(error: TelegramError) -> bool:
    """Whether trying the same call again cannot help: a 4xx other than "too many requests"."""
    return 400 <= error.status < 500 and error.status != 429
