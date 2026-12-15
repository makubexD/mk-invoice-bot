"""Store an inbound batch, then acknowledge (constitution, R-1.8, R-9.15); every channel's router calls it."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

import psycopg
from fastapi import Request, Response
from fastapi.responses import JSONResponse
from psycopg import AsyncConnection

from invoicebot.channels.base import InboundMessage
from invoicebot.pipeline.intake import IntakeSettings, handle_inbound
from invoicebot.states import StateMoved
from invoicebot.store.db import DATABASE_ERRORS, Pool

logger = logging.getLogger(__name__)

#: Largest webhook body accepted, in bytes, enforced while reading.
MAX_BODY_BYTES = 1024 * 1024

#: Longest a caller may take to send the body, in seconds; the route reads it before any signature check.
BODY_READ_SECONDS = 10.0


@dataclass(frozen=True)
class IntakeDeps:
    """What storing a batch and answering it need, supplied by the channel's router."""

    pool: Pool
    #: The intake arguments shared with the console CLI (D165).
    intake: IntakeSettings
    #: The ERP front door (E-D001): True when a module claimed the message; None runs capture only.
    front_door: Callable[[AsyncConnection[Any], InboundMessage], Awaitable[bool]] | None = None


async def intake(deps: IntakeDeps, messages: list[InboundMessage]) -> Response:
    """Store the messages, mapping a state race or a transient database error to a response."""
    try:
        await persist(deps, messages)
    except StateMoved as moved:
        # An expected race (D95): the redelivery applies to the new state.
        logger.warning("webhook invoice %s moved; asking for redelivery", moved.invoice_id)
        return Response(status_code=503)
    except DATABASE_ERRORS as exc:
        # Type and SQLSTATE only: a constraint error's DETAIL echoes the row's values.
        logger.error(
            "webhook database error",
            extra={"error_type": type(exc).__name__, "sqlstate": exc.sqlstate},
        )
        return Response(status_code=503)
    return JSONResponse({"status": "ok"})


async def read_body(request: Request) -> bytes | None:
    """Read the raw body, returning ``None`` when it exceeds the cap or arrives too slowly."""
    declared = request.headers.get("content-length")
    if declared is not None and declared.isdigit() and int(declared) > MAX_BODY_BYTES:
        return None
    try:
        async with asyncio.timeout(BODY_READ_SECONDS):
            return await _collect(request)
    except TimeoutError:
        return None


async def _collect(request: Request) -> bytes | None:
    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > MAX_BODY_BYTES:
            return None
        chunks.append(chunk)
    return b"".join(chunks)


def parse_json(body: bytes) -> dict[str, Any] | None:
    """Decode a webhook body, or return ``None`` when it is not a JSON object."""
    try:
        payload = json.loads(body)
    except (ValueError, RecursionError):  # not JSON, not UTF-8, or an integer over the digit limit
        return None
    return payload if isinstance(payload, dict) else None


async def persist(deps: IntakeDeps, messages: list[InboundMessage]) -> None:
    """Handle each message in its own pooled connection and transaction.

    A message the ERP front door claims is finished there and skips capture (E-D001).

    A message the database refuses outright is logged and skipped, so the rest
    of the delivery is still stored (R-1.8). The log names the error type and
    SQLSTATE only: psycopg's message can echo the refused value.
    """
    for msg in messages:
        try:
            async with deps.pool.connection() as conn:
                if deps.front_door is not None and await deps.front_door(conn, msg):
                    continue
                await handle_inbound(
                    conn,
                    msg,
                    max_queued_per_sender=deps.intake.max_queued_per_sender,
                    media_max_bytes=deps.intake.media_max_bytes,
                    timezone=deps.intake.timezone,
                    roles=deps.intake.roles,
                )
        except psycopg.errors.DataError as exc:
            logger.error(
                "webhook message refused by the database",
                extra={"error_type": type(exc).__name__, "sqlstate": exc.sqlstate},
            )
