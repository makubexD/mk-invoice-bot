"""Integration tests: the WhatsApp webhook with business-scoped user ids (R-1.9, E-D214, E-D215)."""

import hashlib
import hmac
import json
import logging
import re
from collections.abc import AsyncIterator
from typing import Any
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI

from invoicebot.api.intake_route import IntakeDeps
from invoicebot.api.webhook import CodeHandler, WebhookDeps, make_router
from invoicebot.channels.profiles import ProfileIndex
from invoicebot.channels.sender_hash import sender_hash
from invoicebot.channels.whatsapp.parse import CodeStart
from invoicebot.config.models import MediaMaxBytes, Profile
from invoicebot.pipeline.handlers import MEGABYTE
from invoicebot.pipeline.intake import NO_ROLES, IntakeSettings
from invoicebot.store.db import Pool, create_pool
from invoicebot.store.whatsapp_ids import Binding, all_bindings

pytestmark = pytest.mark.asyncio(loop_scope="session")

APP_KEY = "synthetic-app-key"
HASH_KEY = "synthetic-hash-key"
HANDSHAKE = "synthetic-verify-token"
PATTERN = re.compile(r"inv-([A-Z0-9]{8})", re.IGNORECASE)


def _ids() -> tuple[str, str, str]:
    """A profile id, number and user id no other test uses."""
    suffix = uuid4().hex
    number = f"51{int(suffix[:9], 16) % 10**9:09d}"
    return f"uid-{suffix}", number, f"PE.{suffix}"


def _deps(pool: Pool, profile_id: str, number: str, on_code: CodeHandler | None = None) -> WebhookDeps:
    profile = Profile(
        name="Sender",
        legal_name="Sender",
        whatsapp=number,
        preferred_channel="whatsapp",
        flows=["personal_google"],
        admin=True,
    )
    limits = MediaMaxBytes(image=MEGABYTE, pdf=MEGABYTE, xml=MEGABYTE, zip=MEGABYTE)
    settings = IntakeSettings(
        max_queued_per_sender=10, media_max_bytes=limits, timezone="America/Lima", roles=NO_ROLES
    )
    return WebhookDeps(
        intake_deps=IntakeDeps(pool=pool, intake=settings),
        index=ProfileIndex({profile_id: profile}, invite_pattern=PATTERN),
        owner_profile=profile_id,
        app_secret=APP_KEY,
        verify_token=HANDSHAKE,
        sender_hash_key=HASH_KEY,
        on_code=on_code,
    )


async def _client(deps: WebhookDeps) -> AsyncIterator[httpx.AsyncClient]:
    app = FastAPI()
    app.include_router(make_router(deps))
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        yield client


async def _post(deps: WebhookDeps, **fields: Any) -> int:
    message = {"id": f"wamid.{uuid4().hex}", "timestamp": "1700000000", "type": "text", **fields}
    change = {"field": "messages", "value": {"messages": [message]}}
    body = json.dumps({"entry": [{"changes": [change]}]}).encode()
    signature = "sha256=" + hmac.new(APP_KEY.encode(), body, hashlib.sha256).hexdigest()
    async for client in _client(deps):
        response = await client.post(
            "/webhook/whatsapp", content=body, headers={"x-hub-signature-256": signature}
        )
    return response.status_code


async def _stored(pool: Pool, profile_id: str) -> int:
    async with pool.connection() as conn:
        cur = await conn.execute("SELECT count(*) FROM messages WHERE profile_id = %s", (profile_id,))
        row = await cur.fetchone()
    assert row is not None
    return int(row[0])


async def test_a_username_sender_is_known_after_one_message_with_both(db_pool: Pool) -> None:
    """R-1.9: the binding learned from a message with both is used when the phone is gone."""
    profile_id, number, user_id = _ids()
    deps = _deps(db_pool, profile_id, number)

    await _post(deps, **{"from": number}, from_user_id=user_id, text={"body": "hola"})
    status = await _post(deps, from_user_id=user_id, text={"body": "otra"})

    assert status == 200
    assert await _stored(db_pool, profile_id) == 2
    async with db_pool.connection() as conn:
        assert (await all_bindings(conn))[user_id] == Binding(user_id, profile_id, number)


async def test_an_unknown_user_id_is_logged_by_digest(
    db_pool: Pool, caplog: pytest.LogCaptureFixture
) -> None:
    """R-1.2: an unknown or unreadable sender is logged, never by its id."""
    profile_id, number, user_id = _ids()
    deps = _deps(db_pool, profile_id, number)

    with caplog.at_level(logging.INFO):
        await _post(deps, from_user_id=user_id, text={"body": "hola"})
        await _post(deps, text={"body": "hola"})

    assert sender_hash(HASH_KEY, user_id) in caplog.text
    assert "unreadable message from no sender" in caplog.text
    assert user_id not in caplog.text
    assert await _stored(db_pool, profile_id) == 0


async def test_a_code_reaches_the_handler_and_is_never_logged(
    db_pool: Pool, caplog: pytest.LogCaptureFixture
) -> None:
    """R-K26: an unknown sender's code is handed to the redeemer."""
    profile_id, number, user_id = _ids()
    seen: list[CodeStart] = []

    async def on_code(start: CodeStart) -> bool:
        seen.append(start)
        return True

    with caplog.at_level(logging.INFO):
        deps = _deps(db_pool, profile_id, number, on_code)
        status = await _post(deps, from_user_id=user_id, text={"body": "inv-ABCD2345"})

    assert status == 200
    assert [start.code for start in seen] == ["ABCD2345"]
    assert "ABCD2345" not in caplog.text


async def test_a_delivery_without_user_ids_does_not_need_the_database() -> None:
    """E-D214: Meta's status callbacks are answered while Postgres is down."""
    profile_id, number, _ = _ids()
    closed = create_pool("postgresql://nobody@127.0.0.1:1/none")
    deps = _deps(closed, profile_id, number)
    body = json.dumps({"entry": [{"changes": [{"field": "messages", "value": {"statuses": []}}]}]}).encode()
    signature = "sha256=" + hmac.new(APP_KEY.encode(), body, hashlib.sha256).hexdigest()

    async for client in _client(deps):
        response = await client.post(
            "/webhook/whatsapp", content=body, headers={"x-hub-signature-256": signature}
        )

    assert response.status_code == 200
