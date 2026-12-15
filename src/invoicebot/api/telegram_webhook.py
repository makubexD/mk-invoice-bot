"""Telegram webhook route: secret check and intake (R-1.7, R-1.8, D173, D177, D195).

The body is untrusted: the ``X-Telegram-Bot-Api-Secret-Token`` header is
compared with the configured secret before the body is read, so an
unauthenticated caller never makes the server read up to the cap; an
authenticated body's size is capped while reading, and only then is it parsed
as JSON. Senders outside the profile index are only ever logged through their
keyed digest. A button press is acknowledged with
``answerCallbackQuery`` right after it is stored (D177); that call is an
acknowledgement, not a message, so it bypasses the outbox and a failure is
logged and ignored. Once the press is stored and acknowledged, the pressed
message's keyboard is edited so its callback buttons go and its URL buttons
stay (D195); like the acknowledgement, that edit is not a message, so it
bypasses the outbox and a failure is logged and ignored. With ERP on, an unknown
sender's invite link is redeemed once the update is stored; a refused code is answered
straight to that Telegram id, since the sender has no profile the outbox could address
(E-D011). Those logs name only the sender digest and the outcome, never the code.
"""

from __future__ import annotations

import asyncio
import hmac
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime

import psycopg
import psycopg_pool
from fastapi import APIRouter, Request, Response

from invoicebot.api.intake_route import IntakeDeps, intake, parse_json, read_body
from invoicebot.channels.base import JoinAsk
from invoicebot.channels.profiles import ProfileIndex
from invoicebot.channels.sender_hash import sender_hash
from invoicebot.channels.telegram.client import TelegramClient, TelegramError
from invoicebot.channels.telegram.parse import InviteStart, ParsedUpdate, SettledKeyboard, parse_update
from invoicebot.kernel.invites import Redeemed, Refused

logger = logging.getLogger(__name__)

#: The header Telegram signs every webhook call with (D173).
WEBHOOK_HEADER = "X-Telegram-Bot-Api-Secret-Token"
#: How long a request's acknowledgements and keyboard edits may take, all together (D177, D228).
ANSWER_TIMEOUT_SECONDS = 5.0
#: Telegram's description of an edit that would leave the keyboard as it is (D228).
NOT_MODIFIED = "message is not modified"
#: Redeems one invite start in its own transaction (E-D011); set only with ERP on.
type JoinHandler = Callable[[JoinAsk], Awaitable[None]]
type InviteHandler = Callable[[InviteStart], Awaitable[Redeemed | Refused | None]]


@dataclass(frozen=True)
class TelegramWebhookDeps:
    """Everything the Telegram webhook route needs, supplied by the runtime wiring."""

    intake_deps: IntakeDeps
    index: ProfileIndex
    owner_profile: str
    webhook_secret: str = field(repr=False)
    sender_hash_key: str = field(repr=False)
    client: TelegramClient
    on_invite_start: InviteHandler | None = None
    on_join: JoinHandler | None = None
    #: What to alert an unknown presser with, if anything (R-K35).
    stale_press_alert: Callable[[], str | None] | None = None


def _secret_matches(header: str | None, secret: str) -> bool:
    """Compare the presented secret with the configured one in constant time (D173)."""
    if header is None:
        return False
    return hmac.compare_digest(header.encode(), secret.encode())


def _log_dropped(parsed: ParsedUpdate) -> None:
    """Log who was ignored and what could not be read, by digest only (R-1.2)."""
    for digest in dict.fromkeys(parsed.unknown_senders):
        logger.info("ignored sender %s", digest)
    for unread in parsed.unreadable:
        logger.warning("unreadable message from %s", unread or "no sender")


def make_router(deps: TelegramWebhookDeps) -> APIRouter:
    """Build the Telegram webhook router over ``deps``."""
    router = APIRouter()

    @router.post("/webhook/telegram")
    async def receive(request: Request) -> Response:
        """Verify, parse and persist one update (D173, R-1.7, R-1.8)."""
        if not _secret_matches(request.headers.get(WEBHOOK_HEADER), deps.webhook_secret):
            return Response(status_code=401)
        body = await read_body(request)
        if body is None:
            return Response(status_code=413)
        payload = parse_json(body)
        if payload is None:
            return Response(status_code=400)
        parsed = parse_update(
            payload,
            deps.index,
            owner_profile=deps.owner_profile,
            admin_profiles=deps.intake_deps.intake.roles.admins,
            sender_hash_key=deps.sender_hash_key,
            now=datetime.now(UTC),
        )
        _log_dropped(parsed)
        response = await intake(deps.intake_deps, parsed.messages)
        if response.status_code == 200:
            response = await _unknown_arrivals(deps, parsed, response)
        if response.status_code == 200:
            deadline = asyncio.get_running_loop().time() + ANSWER_TIMEOUT_SECONDS
            for query_id in parsed.callback_query_ids:
                await _answer_callback_query(deps.client, query_id, deadline)
            for settled in parsed.settled:
                await _settle_keyboard(deps.client, settled, deadline)
            await _alert_stale_presses(deps, parsed.stale_presses, deadline)
        return response

    return router


async def _alert_stale_presses(deps: TelegramWebhookDeps, query_ids: list[str], deadline: float) -> None:
    """Tell an unknown presser they have no access; without ERP they get nothing (R-K35)."""
    alert = None if deps.stale_press_alert is None else deps.stale_press_alert()
    if alert is None:
        return
    for query_id in query_ids:
        await _answer_callback_query(deps.client, query_id, deadline, alert)


async def _unknown_arrivals(deps: TelegramWebhookDeps, parsed: ParsedUpdate, stored: Response) -> Response:
    """Redeem the invite links of unknown senders, then file their requests to join."""
    response = stored
    if deps.on_invite_start is not None and parsed.invite_starts:
        response = await _invite_starts(deps, deps.on_invite_start, parsed.invite_starts, response)
    if response.status_code != 200 or deps.on_join is None:
        return response
    return await _join_asks(deps.on_join, parsed.join_asks, response)


async def _join_asks(handler: JoinHandler, asks: list[JoinAsk], stored: Response) -> Response:
    """File each request to join; a database error asks Telegram to redeliver (R-K30)."""
    for ask in asks:
        try:
            await handler(ask)
        except (psycopg.Error, psycopg_pool.PoolTimeout, psycopg_pool.PoolClosed) as exc:
            logger.error("join request database error", extra={"error_type": type(exc).__name__})
            return Response(status_code=503)
    return stored


async def _invite_starts(
    deps: TelegramWebhookDeps, handler: InviteHandler, starts: list[InviteStart], stored: Response
) -> Response:
    """Redeem each start and answer a refusal; a database error asks Telegram to redeliver (E-D011)."""
    deadline = asyncio.get_running_loop().time() + ANSWER_TIMEOUT_SECONDS
    for start in starts:
        try:
            outcome = await handler(start)
        except (psycopg.Error, psycopg_pool.PoolTimeout, psycopg_pool.PoolClosed) as exc:
            logger.error("invite start database error", extra={"error_type": type(exc).__name__})
            return Response(status_code=503)
        digest = sender_hash(deps.sender_hash_key, str(start.telegram_user_id))
        word = "ignored" if outcome is None else type(outcome).__name__.lower()
        logger.info("invite start %s from %s", word, digest)
        if isinstance(outcome, Refused):
            await _refuse(deps.client, start.telegram_user_id, outcome.text, deadline)
    return stored


async def _refuse(client: TelegramClient, chat_id: int, text: str, deadline: float) -> None:
    """Send the refusal straight to that sender by the request's ``deadline``, logging a failure."""
    try:
        async with asyncio.timeout_at(deadline):
            await client.send_message({"chat_id": chat_id, "text": text})
    except (TelegramError, TimeoutError) as exc:
        logger.warning("invite refusal not sent", extra={"error_type": type(exc).__name__})


async def _answer_callback_query(
    client: TelegramClient, query_id: str, deadline: float, alert: str | None = None
) -> None:
    """Acknowledge one button press by the request's ``deadline``, logging a failure (D177, D228)."""
    try:
        async with asyncio.timeout_at(deadline):
            await client.answer_callback_query(query_id, alert)
    except (TelegramError, TimeoutError) as exc:
        logger.warning("answerCallbackQuery failed", extra={"error_type": type(exc).__name__})


async def _settle_keyboard(client: TelegramClient, settled: SettledKeyboard, deadline: float) -> None:
    """Drop the pressed message's callback buttons by the request's ``deadline`` (D195, D228).

    A failure is logged and ignored; an edit Telegram calls "not modified" (a racing press
    already settled it) is expected and logged at DEBUG.
    """
    try:
        async with asyncio.timeout_at(deadline):
            await client.edit_reply_markup(settled.chat_id, settled.message_id, settled.url_rows)
    except TelegramError as exc:
        if NOT_MODIFIED in (exc.description or ""):
            logger.debug("editMessageReplyMarkup not modified")
            return
        logger.warning("editMessageReplyMarkup failed", extra={"error_type": type(exc).__name__})
    except TimeoutError as exc:
        logger.warning("editMessageReplyMarkup failed", extra={"error_type": type(exc).__name__})
