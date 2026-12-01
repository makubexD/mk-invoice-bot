"""The WhatsApp channel builder: config, secrets, client, outbox transport, media and webhook.

This is the composition step ``app.py`` performed inline before the channel registry; the
routes, transport and media source are the same ones, mounted only when config and both
secret views are complete (R-1.7, R-9.10, D174).
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from functools import partial
from pathlib import Path

import httpx

from invoicebot.api.intake_route import IntakeDeps
from invoicebot.api.webhook import WebhookDeps, make_router
from invoicebot.channels.base import ChannelName
from invoicebot.channels.profiles import ProfileIndex, SenderFallback
from invoicebot.channels.whatsapp.client import WhatsAppClient
from invoicebot.channels.whatsapp.media import WhatsAppMediaSource
from invoicebot.channels.whatsapp.transport import make_transport
from invoicebot.config.models import Config, WhatsAppChannel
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

#: Secrets the WhatsApp channel declares (R-9.10).
WHATSAPP_ADAPTER: ChannelName = "whatsapp"
WHATSAPP_SECRETS = frozenset({"whatsapp_token", "whatsapp_app_secret", "whatsapp_verify_token"})


class WhatsAppBuilder:
    """Builds the WhatsApp channel, or ``None`` while its config or secrets are missing.

    It is bound to the process's data directory, where the transport reads documents (D194).
    ``sender_fallback`` extends the sender index, and ``extra_addresses`` is the live
    ``{profile id: WhatsApp number}`` map added to the config's (R-K19).
    """

    def __init__(
        self,
        data_dir: Path,
        *,
        sender_fallback: SenderFallback | None = None,
        extra_addresses: Mapping[str, str] | None = None,
    ) -> None:
        self._data_dir = data_dir
        self._sender_fallback = sender_fallback
        self._extra_addresses = extra_addresses

    def configured(self, cfg: Config) -> bool:
        """Return whether ``cfg`` enables this channel, whatever its secrets (D183)."""
        return _whatsapp_channel(cfg) is not None

    def __call__(
        self, cfg: Config, store: SecretStore, http: httpx.AsyncClient, intake_deps: IntakeDeps
    ) -> ChannelWiring | None:
        """Return the WhatsApp wiring, or ``None`` when it must stay disabled (D174)."""
        channel = _whatsapp_channel(cfg)
        if channel is None:
            # Not configured: WhatsApp is optional since D174, so this is not an error.
            return None
        secrets, shared = _whatsapp_secrets(store), channel_secrets(store)
        if not secrets.enabled or not shared.enabled:
            # Fail closed: a configured channel without its secrets is not mounted.
            logger.error("whatsapp channel disabled: missing %s", sorted(secrets.missing | shared.missing))
            return None
        client = WhatsAppClient(
            http,
            phone_number_id=channel.phone_number_id,
            graph_api_version=channel.graph_api_version,
            token=secrets.get("whatsapp_token"),
        )
        return ChannelWiring(
            name=WHATSAPP_ADAPTER,
            transport=_transport(
                cfg, channel, client, intake_deps.pool, self._data_dir, self._extra_addresses
            ),
            media_source=WhatsAppMediaSource(client),
            router=make_router(
                _webhook_deps(
                    ProfileIndex.from_config(cfg, fallback=self._sender_fallback),
                    cfg,
                    secrets,
                    shared,
                    intake_deps,
                )
            ),
        )

    def secret_problem(self, cfg: Config, store: SecretStore) -> str | None:
        """Return the code of the first secret a configured WhatsApp channel lacks (R-9.6)."""
        if not self.configured(cfg):
            return None
        if not _whatsapp_secrets(store).enabled:
            return "secrets:whatsapp"
        if not channel_secrets(store).enabled:
            return "secrets:channels"
        return None


def _transport(
    cfg: Config,
    channel: WhatsAppChannel,
    client: WhatsAppClient,
    pool: Pool,
    data_dir: Path,
    extra_addresses: Mapping[str, str] | None,
) -> Transport:
    """Return the outbox transport that delivers one WhatsApp message per row (R-1.10, PT-4)."""
    numbers: Mapping[str, str] = {
        name: profile.whatsapp for name, profile in cfg.profiles.items() if profile.whatsapp
    }
    if extra_addresses is not None:
        numbers = ConfigFirst(numbers, extra_addresses)
    return make_transport(
        client,
        pool,
        numbers=numbers,
        data_dir=data_dir,
        channel=channel,
        on_token_rejected=partial(alert_channel_token, pool, cfg, "WhatsApp"),
    )


def _webhook_deps(
    index: ProfileIndex, cfg: Config, secrets: Secrets, shared: Secrets, intake_deps: IntakeDeps
) -> WebhookDeps:
    """Collect what the webhook routes need from the config and the channel's secrets."""
    return WebhookDeps(
        intake_deps=intake_deps,
        index=index,
        owner_profile=cfg.owner.profile,
        app_secret=secrets.get("whatsapp_app_secret"),
        verify_token=secrets.get("whatsapp_verify_token"),
        sender_hash_key=shared.get(SENDER_HASH_KEY),
    )


def _whatsapp_channel(cfg: Config) -> WhatsAppChannel | None:
    """Return the configured WhatsApp channel, if any."""
    return next((channel for channel in cfg.channels if isinstance(channel, WhatsAppChannel)), None)


def _whatsapp_secrets(store: SecretStore) -> Secrets:
    """Return the age-store view the WhatsApp channel reads its secrets through (R-9.10)."""
    return store.scoped(WHATSAPP_ADAPTER, set(WHATSAPP_SECRETS))
