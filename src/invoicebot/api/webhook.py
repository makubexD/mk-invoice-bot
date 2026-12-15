"""WhatsApp webhook routes: handshake, signature check and intake (R-1.2, R-1.3, R-9.15).

The body is untrusted: its size is capped while reading, the signature is
verified over the raw bytes before any JSON parsing, and messages from senders
outside the profile index, and messages that cannot be read, are only ever logged
through their hash. A message with both a phone and a user id binds them (E-D214), and
an unknown sender's code is redeemed once the delivery is stored (E-D215). When
Postgres is unreachable, or the invoice's state moved under the message, the
route answers 503 so Meta retries the delivery against the new state (D95). A
message the database refuses outright is skipped and the delivery acknowledged
with 200, because no redelivery can ever store it (R-1.8).
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from fastapi import APIRouter, Request, Response
from fastapi.responses import PlainTextResponse

from invoicebot.api.intake_route import IntakeDeps, intake, parse_json, read_body
from invoicebot.channels.base import JoinAsk
from invoicebot.channels.profiles import ProfileIndex
from invoicebot.channels.whatsapp.parse import (
    CodeStart,
    ParsedWebhook,
    StalePress,
    for_number,
    names_a_user_id,
    parse_webhook,
)
from invoicebot.channels.whatsapp.signature import verify_handshake, verify_signature
from invoicebot.store.db import DATABASE_ERRORS
from invoicebot.store.whatsapp_ids import all_bindings, bind

logger = logging.getLogger(__name__)


#: Redeems one code in its own transaction; True when it was used (E-D215).
CodeHandler = Callable[[CodeStart], Awaitable[bool]]
JoinHandler = Callable[[JoinAsk], Awaitable[None]]
#: Answers the press of an unknown sender at the given address (R-K35).
PressHandler = Callable[[StalePress], Awaitable[None]]


@dataclass(frozen=True)
class WebhookDeps:
    """Everything the WhatsApp webhook routes need, supplied by the runtime wiring."""

    intake_deps: IntakeDeps
    index: ProfileIndex
    owner_profile: str
    app_secret: str = field(repr=False)
    verify_token: str = field(repr=False)
    sender_hash_key: str = field(repr=False)
    #: Our number's id; messages Meta addresses to another number of the app are ignored.
    phone_number_id: str | None = None
    #: Set only with ERP on.
    on_code: CodeHandler | None = None
    on_join: JoinHandler | None = None
    on_stale_press: PressHandler | None = None


def make_router(deps: WebhookDeps) -> APIRouter:
    """Build the WhatsApp webhook router over ``deps``."""
    router = APIRouter()

    @router.get("/webhook/whatsapp")
    async def handshake(request: Request) -> Response:
        """Answer Meta's callback verification with the challenge (R-1.3)."""
        params = request.query_params
        if not verify_handshake(
            params.get("hub.mode"),
            params.get("hub.verify_token"),
            deps.verify_token,
        ):
            return Response(status_code=403)
        return PlainTextResponse(params.get("hub.challenge") or "")

    @router.post("/webhook/whatsapp")
    async def receive(request: Request) -> Response:
        return await _receive(deps, request)

    return router


async def _receive(deps: WebhookDeps, request: Request) -> Response:
    """Verify, parse and persist one signed delivery (R-1.2, R-1.3, R-9.15)."""
    body = await read_body(request)
    if body is None:
        return Response(status_code=413)
    if not verify_signature(deps.app_secret, body, request.headers.get("x-hub-signature-256")):
        return Response(status_code=401)
    payload = parse_json(body)
    if payload is None:
        return Response(status_code=400)
    try:
        parsed = await _identified(deps, payload)
    except DATABASE_ERRORS as exc:
        logger.error("webhook database error", extra={"error_type": type(exc).__name__})
        return Response(status_code=503)
    for digest in dict.fromkeys(parsed.unknown_senders):
        logger.info("ignored sender %s", digest)
    for unread in dict.fromkeys(parsed.unreadable):
        logger.warning("unreadable message from %s", unread or "no sender")
    response = await intake(deps.intake_deps, parsed.messages)
    if response.status_code != 200:
        return response
    response = await _unknown_arrivals(deps, parsed, response)
    return await _answer_presses(deps.on_stale_press, parsed.stale_presses, response)


async def _answer_presses(
    on_press: PressHandler | None, presses: list[StalePress], response: Response
) -> Response:
    """Answer each unknown presser once; a database error asks Meta to deliver again (R-K35)."""
    if on_press is None or response.status_code != 200:
        return response
    try:
        for press in dict.fromkeys(presses):
            await on_press(press)
    except DATABASE_ERRORS as exc:
        logger.error("webhook database error", extra={"error_type": type(exc).__name__})
        return Response(status_code=503)
    return response


async def _unknown_arrivals(deps: WebhookDeps, parsed: ParsedWebhook, stored: Response) -> Response:
    """Redeem the codes of unknown senders, then file their requests to join."""
    response = await _redeem(deps.on_code, parsed.code_starts, stored)
    if response.status_code != 200 or deps.on_join is None:
        return response
    return await _ask_to_join(deps.on_join, parsed.join_asks, response)


async def _identified(deps: WebhookDeps, payload: dict[str, Any]) -> ParsedWebhook:
    """Parse what ``payload`` holds for our number against the stored bindings, storing those it teaches."""
    if deps.phone_number_id is not None:
        payload, other = for_number(payload, deps.phone_number_id)
        if other:
            logger.info("ignored %d changes for another number of the app", other)
    bindings = {}
    if names_a_user_id(payload):
        async with deps.intake_deps.pool.connection() as conn:
            bindings = await all_bindings(conn)
    parsed = parse_webhook(
        payload,
        deps.index,
        owner_profile=deps.owner_profile,
        admin_profiles=deps.intake_deps.intake.roles.admins,
        sender_hash_key=deps.sender_hash_key,
        bindings=bindings,
    )
    if parsed.learned:
        async with deps.intake_deps.pool.connection() as conn, conn.transaction():
            for binding in parsed.learned:
                await bind(conn, binding)
    return parsed


async def _ask_to_join(on_join: JoinHandler, asks: list[JoinAsk], response: Response) -> Response:
    """File each request to join; a database error asks for a redelivery (R-K30)."""
    for ask in asks:
        try:
            await on_join(ask)
        except DATABASE_ERRORS as exc:
            logger.error("join request database error", extra={"error_type": type(exc).__name__})
            return Response(status_code=503)
    return response


async def _redeem(on_code: CodeHandler | None, starts: list[CodeStart], response: Response) -> Response:
    """Redeem each code; a refused one is only logged, as the sender has no profile to answer."""
    for start in starts:
        try:
            used = on_code is not None and await on_code(start)
        except DATABASE_ERRORS as exc:
            logger.error("code database error", extra={"error_type": type(exc).__name__})
            return Response(status_code=503)
        logger.info("code %s from %s", "used" if used else "ignored", start.digest)
    return response
