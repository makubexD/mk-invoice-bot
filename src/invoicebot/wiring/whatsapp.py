"""The WhatsApp channel builder: config, secrets, client, outbox transport, media and webhook.

This is the composition step ``app.py`` performed inline before the channel registry; the
routes, transport and media source are the same ones, mounted only when config and both
secret views are complete (R-1.7, R-9.10, D174).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Mapping
from dataclasses import replace
from functools import partial
from pathlib import Path

import httpx

from invoicebot.api.intake_route import IntakeDeps
from invoicebot.api.webhook import WebhookDeps, make_router
from invoicebot.channels.base import JoinAsk
from invoicebot.channels.profiles import ProfileIndex, SenderFallback
from invoicebot.channels.whatsapp.client import (
    WHATSAPP_ADAPTER,
    WhatsAppClient,
    WhatsAppError,
    whatsapp_secrets,
)
from invoicebot.channels.whatsapp.media import WhatsAppMediaSource
from invoicebot.channels.whatsapp.parse import CodeStart, StalePress
from invoicebot.channels.whatsapp.payloads import text_payload
from invoicebot.channels.whatsapp.transport import (
    AddressOf,
    PaidTemplates,
    address_book,
    make_transport,
)
from invoicebot.config.models import Config, whatsapp_channel
from invoicebot.kernel import join_requests
from invoicebot.kernel.access import Roles
from invoicebot.kernel.invites import Linked, Redeemed, redeem_whatsapp
from invoicebot.kernel.people import WHATSAPP_CODE_PATTERN
from invoicebot.kernel.wiring import ErpWiring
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


class WhatsAppBuilder:
    """Builds the WhatsApp channel, or ``None`` while its config or secrets are missing.

    It is bound to the process's data directory, where the transport reads documents (D194).
    ``sender_fallback`` and ``person_exists`` extend the sender index, and
    ``extra_addresses`` is the live ``{profile id: WhatsApp number}`` map added to the
    config's (R-K19). With ``erp``, an unknown sender may redeem a WhatsApp code
    (E-D215), and the wiring's notice announces held module messages (R-Q8).
    ``paid_templates`` says at each send whether a template may be paid for (E-D220).
    """

    def __init__(
        self,
        data_dir: Path,
        *,
        sender_fallback: SenderFallback | None = None,
        extra_addresses: Mapping[str, str] | None = None,
        paid_templates: Callable[[], bool] = lambda: False,
        person_exists: Callable[[str], bool] | None = None,
        erp: ErpWiring | None = None,
    ) -> None:
        self._erp = erp
        self._person_exists = person_exists
        self._data_dir = data_dir
        self._sender_fallback = sender_fallback
        self._extra_addresses = extra_addresses
        self._paid_templates = paid_templates

    def configured(self, cfg: Config) -> bool:
        """Return whether ``cfg`` enables this channel, whatever its secrets (D183)."""
        return whatsapp_channel(cfg.channels) is not None

    def __call__(
        self, cfg: Config, store: SecretStore, http: httpx.AsyncClient, intake_deps: IntakeDeps
    ) -> ChannelWiring | None:
        """Return the WhatsApp wiring, or ``None`` when it must stay disabled (D174)."""
        channel = whatsapp_channel(cfg.channels)
        if channel is None:
            # Not configured: WhatsApp is optional since D174, so this is not an error.
            return None
        secrets, shared = whatsapp_secrets(store), channel_secrets(store)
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
        index = ProfileIndex.from_config(
            cfg,
            fallback=self._sender_fallback,
            invite_pattern=None if self._erp is None else WHATSAPP_CODE_PATTERN,
            person_exists=self._person_exists,
        )
        deps = _webhook_deps(index, cfg, secrets, shared, intake_deps)
        if self._erp is not None:
            roles = Roles(cfg.owner.profile, admin_profiles(cfg))
            deps = replace(
                deps,
                on_code=partial(_redeem_code, intake_deps.pool, self._erp, roles),
                on_join=partial(_ask_to_join, intake_deps.pool, self._erp, cfg.owner.profile, client),
                on_stale_press=partial(_answer_stale_press, intake_deps.pool, self._erp, client),
            )
        return ChannelWiring(
            name=WHATSAPP_ADAPTER,
            transport=self._transport(
                cfg,
                PaidTemplates(channel, self._paid_templates, None if self._erp is None else self._erp.notice),
                client,
                intake_deps.pool,
                address_book(intake_deps.pool, _numbers(cfg, self._extra_addresses), index.exists),
            ),
            media_source=WhatsAppMediaSource(client),
            router=make_router(deps),
        )

    def _transport(
        self,
        cfg: Config,
        paid: PaidTemplates,
        client: WhatsAppClient,
        pool: Pool,
        address_of: AddressOf,
    ) -> Transport:
        """Return the outbox transport that delivers one WhatsApp message per row (R-1.10, PT-4)."""
        return make_transport(
            client,
            pool,
            address_of=address_of,
            data_dir=self._data_dir,
            paid=paid,
            on_token_rejected=partial(alert_channel_token, pool, cfg, "WhatsApp"),
        )

    def secret_problem(self, cfg: Config, store: SecretStore) -> str | None:
        """Return the code of the first secret a configured WhatsApp channel lacks (R-9.6)."""
        if not self.configured(cfg):
            return None
        if not whatsapp_secrets(store).enabled:
            return "secrets:whatsapp"
        if not channel_secrets(store).enabled:
            return "secrets:channels"
        return None


async def _redeem_code(pool: Pool, erp: ErpWiring, roles: Roles, start: CodeStart) -> bool:
    """Redeem ``start`` in its own transaction (E-D215).

    A new person joins the in-memory senders before the commit, so a failed commit takes
    them out again: the senders must never name someone the database does not hold.
    """
    outcome: Redeemed | Linked | None = None
    try:
        async with pool.connection() as conn, conn.transaction():
            outcome = await redeem_whatsapp(
                conn, start, services=erp.services, registry=erp.front_door.registry, roles=roles
            )
    except BaseException:
        if isinstance(outcome, Redeemed):
            erp.services.db_senders.remove(outcome.person.profile_id)
        raise
    return outcome is not None


async def _ask_to_join(pool: Pool, erp: ErpWiring, owner: str, client: WhatsAppClient, ask: JoinAsk) -> None:
    """File the request in its own transaction, then give the sender the one answer (R-K30, E-D224)."""
    async with pool.connection() as conn, conn.transaction():
        answer = await join_requests.request(conn, ask, services=erp.services, owner=owner)
    to = ask.whatsapp or ask.user_id
    if answer is not None and to is not None:
        await _send_direct(client, to, answer)


async def _answer_stale_press(pool: Pool, erp: ErpWiring, client: WhatsAppClient, press: StalePress) -> None:
    """Tell an unknown presser they have no access, once per message id, with the admin module on (R-K35)."""
    answer = join_requests.no_access_answer(erp.services)
    if answer is None:
        return
    async with pool.connection() as conn, conn.transaction():
        first_delivery = await join_requests.claim_press(conn, erp.services, press.external_id)
    if first_delivery:
        await _send_direct(client, press.address, answer)


async def _send_direct(client: WhatsAppClient, to: str, text: str) -> None:
    """Send to a sender with no profile, so with no outbox row; a failure is only logged (E-D224)."""
    try:
        async with asyncio.timeout(_JOIN_ANSWER_SECONDS):
            await client.send(text_payload(to, text))
    except (WhatsAppError, httpx.HTTPError, TimeoutError) as exc:
        logger.warning("direct answer not sent", extra={"error_type": type(exc).__name__})


def _numbers(cfg: Config, extra_addresses: Mapping[str, str] | None) -> Mapping[str, str]:
    """Return ``{profile id: WhatsApp number}``, the config's first (R-K19)."""
    numbers = {name: profile.whatsapp for name, profile in cfg.profiles.items() if profile.whatsapp}
    return numbers if extra_addresses is None else ConfigFirst(numbers, extra_addresses)


def _webhook_deps(
    index: ProfileIndex, cfg: Config, secrets: Secrets, shared: Secrets, intake_deps: IntakeDeps
) -> WebhookDeps:
    """Collect what the webhook routes need from the config and the channel's secrets."""
    channel = whatsapp_channel(cfg.channels)
    return WebhookDeps(
        intake_deps=intake_deps,
        index=index,
        owner_profile=cfg.owner.profile,
        phone_number_id=None if channel is None else channel.phone_number_id,
        app_secret=secrets.get("whatsapp_app_secret"),
        verify_token=secrets.get("whatsapp_verify_token"),
        sender_hash_key=shared.get(SENDER_HASH_KEY),
    )
