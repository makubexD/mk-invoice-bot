"""The Telegram channel builder: config, secrets, client, outbox transport, media and webhook.

This is the composition step the channel registry delegates for the second chat channel;
the routes, transport and media source are mounted only when config and both secret
views are complete (R-1.7, R-9.10, D174).
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import replace
from functools import partial
from pathlib import Path

import httpx

from invoicebot.api.intake_route import IntakeDeps
from invoicebot.api.telegram_webhook import InviteHandler, TelegramWebhookDeps, make_router
from invoicebot.channels.base import JoinAsk
from invoicebot.channels.profiles import ProfileIndex, SenderFallback
from invoicebot.channels.telegram.client import (
    TELEGRAM_ADAPTER,
    TelegramClient,
    TelegramError,
    telegram_secrets,
    webhook_secret_is_strong,
)
from invoicebot.channels.telegram.media import TelegramMediaSource
from invoicebot.channels.telegram.parse import InviteStart
from invoicebot.channels.telegram.setup import publish_menus, refused_for_good, set_commands
from invoicebot.channels.telegram.transport import make_transport
from invoicebot.config.models import Config, TelegramChannel
from invoicebot.kernel import join_requests
from invoicebot.kernel.access import Roles
from invoicebot.kernel.invites import Redeemed, Refused, redeem
from invoicebot.kernel.menu import MenuPorts, TelegramMenuRefresher, module_menus
from invoicebot.kernel.registry import Registry
from invoicebot.kernel.wiring import ErpWiring
from invoicebot.pipeline.commands import menu_entries
from invoicebot.pipeline.intake_config import admin_profiles
from invoicebot.queue.outbox import Transport
from invoicebot.secrets import Secrets, SecretStore
from invoicebot.store.db import Pool
from invoicebot.wiring.channels import (
    SENDER_HASH_KEY,
    ChannelWiring,
    ConfigFirst,
    alert_channel_token,
    channel_secrets,
)

logger = logging.getLogger(__name__)
#: The most the webhook waits to send the one answer to a sender asking to join.
_JOIN_ANSWER_SECONDS = 5.0


class TelegramBuilder:
    """Builds the Telegram channel, or ``None`` while its config or secrets are missing.

    It is bound to the process's data directory, where the transport reads documents (D194).
    ``sender_fallback`` and ``invite_pattern`` extend the sender index, and ``extra_addresses``
    is the live ``{profile id: Telegram user id}`` map added to the config's (R-K19). With
    ``erp``, the built channel also republishes Menús and redeems invite links (R-K15, E-D011).
    """

    def __init__(
        self,
        data_dir: Path,
        *,
        sender_fallback: SenderFallback | None = None,
        extra_addresses: Mapping[str, int] | None = None,
        invite_pattern: re.Pattern[str] | None = None,
        erp: ErpWiring | None = None,
    ) -> None:
        self._data_dir = data_dir
        self._sender_fallback = sender_fallback
        self._extra_addresses = extra_addresses
        self._invite_pattern = invite_pattern
        self._erp = erp

    def configured(self, cfg: Config) -> bool:
        """Return whether ``cfg`` enables this channel, whatever its secrets (D183)."""
        return _telegram_channel(cfg) is not None

    def __call__(
        self, cfg: Config, store: SecretStore, http: httpx.AsyncClient, intake_deps: IntakeDeps
    ) -> ChannelWiring | None:
        """Return the Telegram wiring, or ``None`` when it must stay disabled (D174)."""
        channel = _telegram_channel(cfg)
        if channel is None:
            # Not configured: Telegram is optional since D174, so this is not an error.
            return None
        secrets, shared = telegram_secrets(store), channel_secrets(store)
        if not secrets.enabled or not shared.enabled:
            # Fail closed: a configured channel without its secrets is not mounted.
            logger.error("telegram channel disabled: missing %s", sorted(secrets.missing | shared.missing))
            return None
        if not webhook_secret_is_strong(secrets.get("telegram_webhook_secret")):
            # Never log the value: a weak secret must fail startup closed, like a missing one (D184).
            logger.error("telegram channel disabled: %s", "secrets:telegram_webhook_weak")
            return None
        client = TelegramClient(http, token=secrets.get("telegram_bot_token"))
        deps = _webhook_deps(self._index(cfg), cfg, secrets, shared, intake_deps, client)
        if self._erp is not None:
            deps = replace(
                deps,
                on_invite_start=_erp_invites(cfg, self._erp, intake_deps.pool, client),
                on_join=partial(_ask_to_join, intake_deps.pool, self._erp, cfg.owner.profile, client),
                stale_press_alert=partial(join_requests.no_access_answer, self._erp.services),
            )
        user_ids = self._user_ids(cfg)
        return ChannelWiring(
            name=TELEGRAM_ADAPTER,
            transport=_transport(cfg, client, intake_deps.pool, self._data_dir, user_ids),
            anytime=user_ids,
            media_source=TelegramMediaSource(client),
            router=make_router(deps),
        )

    def _user_ids(self, cfg: Config) -> Mapping[str, int]:
        configured = _config_telegram_ids(cfg)
        if self._extra_addresses is None:
            return configured
        return ConfigFirst(configured, self._extra_addresses)

    def _index(self, cfg: Config) -> ProfileIndex:
        return ProfileIndex.from_config(
            cfg, fallback=self._sender_fallback, invite_pattern=self._invite_pattern
        )

    def secret_problem(self, cfg: Config, store: SecretStore) -> str | None:
        """Return the code of the first secret a configured Telegram channel lacks (R-9.6)."""
        if not self.configured(cfg):
            return None
        secrets = telegram_secrets(store)
        if not secrets.enabled:
            return "secrets:telegram"
        if not webhook_secret_is_strong(secrets.get("telegram_webhook_secret")):
            return "secrets:telegram_webhook_weak"
        if not channel_secrets(store).enabled:
            return "secrets:channels"
        return None


def _transport(
    cfg: Config,
    client: TelegramClient,
    pool: Pool,
    data_dir: Path,
    user_ids: Mapping[str, int],
) -> Transport:
    """Return the outbox transport that delivers one Telegram message per row (D180, R-1.10)."""
    return make_transport(
        client,
        user_ids=user_ids,
        data_dir=data_dir,
        on_token_rejected=partial(alert_channel_token, pool, cfg, "Telegram"),
    )


def _config_telegram_ids(cfg: Config) -> dict[str, int]:
    """Return ``{profile id: Telegram user id}`` of the config profiles that have one."""
    return {
        name: user_id
        for name, profile in cfg.profiles.items()
        if (user_id := profile.telegram_user_id) is not None
    }


def _erp_invites(cfg: Config, erp: ErpWiring, pool: Pool, client: TelegramClient) -> InviteHandler:
    """Set the Telegram Menú refresher on the ERP services and return the invite handler (R-K15, E-D011)."""
    roles = Roles(cfg.owner.profile, admin_profiles(cfg))
    refresher = TelegramMenuRefresher(
        pool,
        erp.front_door.registry,
        roles,
        erp.services.db_senders,
        _config_telegram_ids(cfg),
        MenuPorts(partial(_base_entries, cfg), partial(_publish_commands, client)),
    )
    erp.services.menu_slot.refresher = refresher
    return partial(_redeem_start, pool, erp, roles, refresher)


def _base_entries(cfg: Config, profile_id: str) -> list[tuple[str, str]]:
    """Capture's Menú entries of a config profile, ``[]`` for any other id (R-K15)."""
    profile = cfg.profiles.get(profile_id)
    return [] if profile is None else menu_entries(profile.admin)


async def _publish_commands(client: TelegramClient, chat_id: int, entries: Sequence[tuple[str, str]]) -> None:
    """Publish one chat's Menú."""
    await set_commands(client, entries, chat_id=chat_id)


async def _redeem_start(
    pool: Pool, erp: ErpWiring, roles: Roles, refresher: TelegramMenuRefresher, start: InviteStart
) -> Redeemed | Refused | None:
    """Redeem ``start`` in its own transaction, then publish the new person's Menú (E-D011, R-K15).

    ``redeem`` adds the new person to the in-memory senders as its last step, so a failed commit
    takes out that person only, never one a concurrent start committed: the senders must never
    name someone the database does not hold.
    """
    outcome: Redeemed | Refused | None = None
    try:
        async with pool.connection() as conn, conn.transaction():
            outcome = await redeem(
                conn, start, services=erp.services, registry=erp.front_door.registry, roles=roles
            )
    except BaseException:
        if isinstance(outcome, Redeemed):
            if outcome.before is None:
                erp.services.db_senders.remove(outcome.person.profile_id)
            else:
                erp.services.db_senders.add(outcome.before)
        raise
    if isinstance(outcome, Redeemed):
        await _refresh_after_commit(refresher, outcome.person.profile_id)
    return outcome


async def _ask_to_join(pool: Pool, erp: ErpWiring, owner: str, client: TelegramClient, ask: JoinAsk) -> None:
    """File the request in its own transaction, then give the sender the one answer (R-K30, E-D224)."""
    async with pool.connection() as conn, conn.transaction():
        answer = await join_requests.request(conn, ask, services=erp.services, owner=owner)
    if answer is None:
        return
    try:
        async with asyncio.timeout(_JOIN_ANSWER_SECONDS):
            await client.send_message({"chat_id": ask.telegram_user_id, "text": answer})
    except (TelegramError, TimeoutError) as exc:
        logger.warning("join answer not sent", extra={"error_type": type(exc).__name__})


async def _refresh_after_commit(refresher: TelegramMenuRefresher, profile_id: str) -> None:
    """Publish the new person's Menú; a failure is logged and never undoes the redeem (R-K24)."""
    try:
        await refresher([profile_id])
    # R-K24: the person is already committed, so the refresher is a boundary and any failure of it
    # ends here; a 503 would only make Telegram redeliver a start that is now ignored.
    except Exception as exc:
        logger.error("invite Menú refresh failed", extra={"error_type": type(exc).__name__})


def _webhook_deps(
    index: ProfileIndex,
    cfg: Config,
    secrets: Secrets,
    shared: Secrets,
    intake_deps: IntakeDeps,
    client: TelegramClient,
) -> TelegramWebhookDeps:
    """Collect what the Telegram webhook route needs from the config and the channel's secrets."""
    return TelegramWebhookDeps(
        intake_deps=intake_deps,
        index=index,
        owner_profile=cfg.owner.profile,
        webhook_secret=secrets.get("telegram_webhook_secret"),
        sender_hash_key=shared.get(SENDER_HASH_KEY),
        client=client,
    )


def menus_at_start(
    cfg: Config, store: SecretStore, http: httpx.AsyncClient, pool: Pool, erp: ErpWiring | None
) -> Callable[[], Awaitable[None]] | None:
    """Return the task that publishes every Menú once, or None without Telegram (R-A31)."""
    secrets = telegram_secrets(store)
    if _telegram_channel(cfg) is None or not secrets.enabled:
        return None
    client = TelegramClient(http, token=secrets.get("telegram_bot_token"))
    registry = None if erp is None else erp.front_door.registry
    return partial(_publish_menus_once, client, cfg, pool, registry)


async def _publish_menus_once(
    client: TelegramClient, cfg: Config, pool: Pool, registry: Registry | None
) -> None:
    """Publish as ``telegram commands`` does, then idle; a failure worth retrying ends the task."""
    extras: dict[str, list[tuple[str, str]]] = {}
    people: dict[str, int] = {}
    if registry is not None:
        async with pool.connection() as conn:
            roles = Roles(cfg.owner.profile, admin_profiles(cfg))
            extras, people = await module_menus(conn, registry, roles, cfg.profiles)
    try:
        await publish_menus(client, cfg.profiles, menu_entries(False), menu_entries(True), extras, people)
    except TelegramError as error:
        if not refused_for_good(error):
            raise
        # The status only: the description can name a chat.
        logger.warning("a Menú was refused (HTTP %s)", error.status)
    await asyncio.Event().wait()


def _telegram_channel(cfg: Config) -> TelegramChannel | None:
    """Return the enabled Telegram channel, if any (D174)."""
    return next(
        (channel for channel in cfg.channels if isinstance(channel, TelegramChannel) and channel.enabled),
        None,
    )
