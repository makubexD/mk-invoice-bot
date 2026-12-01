"""The Telegram channel builder: config, secrets, client, outbox transport, media and webhook.

This is the composition step the channel registry delegates for the second chat channel;
the routes, transport and media source are mounted only when config and both secret
views are complete (R-1.7, R-9.10, D174).
"""

from __future__ import annotations

import logging
import re
from collections.abc import Mapping
from functools import partial
from pathlib import Path

import httpx

from invoicebot.api.intake_route import IntakeDeps
from invoicebot.api.telegram_webhook import TelegramWebhookDeps, make_router
from invoicebot.channels.profiles import ProfileIndex, SenderFallback
from invoicebot.channels.telegram.client import (
    TELEGRAM_ADAPTER,
    TelegramClient,
    telegram_secrets,
    webhook_secret_is_strong,
)
from invoicebot.channels.telegram.media import TelegramMediaSource
from invoicebot.channels.telegram.transport import make_transport
from invoicebot.config.models import Config, TelegramChannel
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


class TelegramBuilder:
    """Builds the Telegram channel, or ``None`` while its config or secrets are missing.

    It is bound to the process's data directory, where the transport reads documents (D194).
    ``sender_fallback`` and ``invite_pattern`` extend the sender index, and ``extra_addresses``
    is the live ``{profile id: Telegram user id}`` map added to the config's (R-K19).
    """

    def __init__(
        self,
        data_dir: Path,
        *,
        sender_fallback: SenderFallback | None = None,
        extra_addresses: Mapping[str, int] | None = None,
        invite_pattern: re.Pattern[str] | None = None,
    ) -> None:
        self._data_dir = data_dir
        self._sender_fallback = sender_fallback
        self._extra_addresses = extra_addresses
        self._invite_pattern = invite_pattern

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
        return ChannelWiring(
            name=TELEGRAM_ADAPTER,
            transport=_transport(cfg, client, intake_deps.pool, self._data_dir, self._extra_addresses),
            media_source=TelegramMediaSource(client),
            router=make_router(_webhook_deps(self._index(cfg), cfg, secrets, shared, intake_deps, client)),
        )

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
    extra_addresses: Mapping[str, int] | None,
) -> Transport:
    """Return the outbox transport that delivers one Telegram message per row (D180, R-1.10)."""
    user_ids: Mapping[str, int] = {
        name: user_id
        for name, profile in cfg.profiles.items()
        if (user_id := profile.telegram_user_id) is not None
    }
    if extra_addresses is not None:
        user_ids = ConfigFirst(user_ids, extra_addresses)
    return make_transport(
        client,
        user_ids=user_ids,
        data_dir=data_dir,
        on_token_rejected=partial(alert_channel_token, pool, cfg, "Telegram"),
    )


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


def _telegram_channel(cfg: Config) -> TelegramChannel | None:
    """Return the enabled Telegram channel, if any (D174)."""
    return next(
        (channel for channel in cfg.channels if isinstance(channel, TelegramChannel) and channel.enabled),
        None,
    )
