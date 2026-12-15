"""Unit tests for the WhatsApp channel builder (R-1.7, R-9.10, D174)."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any, cast

import httpx
import pytest
from fastapi import APIRouter

from invoicebot.api.intake_route import IntakeDeps
from invoicebot.channels.whatsapp.client import WHATSAPP_SECRETS, whatsapp_secrets
from invoicebot.channels.whatsapp.media import WhatsAppMediaSource
from invoicebot.config.loader import load_config
from invoicebot.config.models import Config, whatsapp_channel
from invoicebot.pipeline.intake_config import intake_settings
from invoicebot.secrets import SecretStore
from invoicebot.wiring.channels import CHANNEL_SECRETS, SENDER_HASH_KEY, channel_secrets
from invoicebot.wiring.whatsapp import WhatsAppBuilder, _webhook_deps

ROOT = Path(__file__).resolve().parents[2]
EXAMPLE = ROOT / "config" / "example.yaml"
#: The builder under test; no test here sends a document, so its data directory is never read (D194).
whatsapp_wiring = WhatsAppBuilder(Path("/nonexistent-data-dir"))


def _config() -> Config:
    """Load the example config, which carries a WhatsApp channel."""
    return load_config(EXAMPLE)


def _secrets() -> dict[str, str]:
    """Return synthetic values for every secret the WhatsApp channel declares (R-9.10)."""
    return dict.fromkeys(WHATSAPP_SECRETS | CHANNEL_SECRETS, "synthetic-value")


def _intake_deps(cfg: Config) -> IntakeDeps:
    """Return intake arguments over a null pool: building a channel never uses the pool."""
    return IntakeDeps(pool=cast(Any, None), intake=intake_settings(cfg))


def _no_request(request: httpx.Request) -> httpx.Response:
    """Fail the test if building a channel makes an HTTP request."""
    raise AssertionError(f"unexpected request to {request.url}")


@pytest.fixture
async def http() -> AsyncIterator[httpx.AsyncClient]:
    """Return a client whose transport fails on any request (R-1.7)."""
    async with httpx.AsyncClient(transport=httpx.MockTransport(_no_request)) as client:
        yield client


async def test_builder_without_whatsapp_config_returns_none(
    http: httpx.AsyncClient, caplog: pytest.LogCaptureFixture
) -> None:
    """R-1.7, D174: a config with no WhatsApp channel builds no wiring and logs no error.

    WhatsApp is optional since D174, so its absence is not a fail-closed alert.
    """
    cfg = _config().model_copy(update={"channels": []})

    with caplog.at_level(logging.ERROR):
        wiring = whatsapp_wiring(cfg, SecretStore(_secrets()), http, _intake_deps(cfg))

    assert wiring is None
    assert caplog.messages == []


async def test_builder_without_whatsapp_secrets_returns_none(
    http: httpx.AsyncClient, caplog: pytest.LogCaptureFixture
) -> None:
    """R-1.7: an incomplete WhatsApp secret view disables the channel and names the view."""
    cfg = _config()
    values = _secrets()
    del values["whatsapp_token"]
    store = SecretStore(values)

    with caplog.at_level(logging.ERROR):
        wiring = whatsapp_wiring(cfg, store, http, _intake_deps(cfg))

    assert wiring is None
    assert "whatsapp channel disabled: missing ['whatsapp_token']" in caplog.messages
    assert whatsapp_wiring.secret_problem(cfg, store) == "secrets:whatsapp"


async def test_builder_without_sender_hash_key_returns_none(
    http: httpx.AsyncClient, caplog: pytest.LogCaptureFixture
) -> None:
    """R-1.7: a missing shared channel secret disables the channel and names the channel view."""
    cfg = _config()
    values = _secrets()
    del values[SENDER_HASH_KEY]
    store = SecretStore(values)

    with caplog.at_level(logging.ERROR):
        wiring = whatsapp_wiring(cfg, store, http, _intake_deps(cfg))

    assert wiring is None
    assert "whatsapp channel disabled: missing ['sender_hash_key']" in caplog.messages
    assert whatsapp_wiring.secret_problem(cfg, store) == "secrets:channels"


async def test_builder_with_full_config_returns_whatsapp_wiring(http: httpx.AsyncClient) -> None:
    """R-1.7: complete config and secrets build WhatsApp's transport, media source and router."""
    cfg = _config()

    wiring = whatsapp_wiring(cfg, SecretStore(_secrets()), http, _intake_deps(cfg))

    assert wiring is not None
    assert wiring.name == "whatsapp"
    assert callable(wiring.transport)
    assert isinstance(wiring.media_source, WhatsAppMediaSource)
    assert isinstance(wiring.router, APIRouter)


def test_configured_is_true_for_the_example_config() -> None:
    """D183: the example config enables WhatsApp, so its builder reports it configured."""
    assert whatsapp_wiring.configured(_config()) is True


def test_configured_is_false_without_a_whatsapp_channel() -> None:
    """D183: removing the WhatsApp channel makes the builder report it not configured."""
    cfg = _config().model_copy(update={"channels": []})

    assert whatsapp_wiring.configured(cfg) is False


def test_secret_problem_without_whatsapp_token_is_secrets_whatsapp() -> None:
    """D183: a store without ``whatsapp_token`` reports the WhatsApp secret view."""
    values = _secrets()
    del values["whatsapp_token"]

    assert whatsapp_wiring.secret_problem(_config(), SecretStore(values)) == "secrets:whatsapp"


def test_secret_problem_without_whatsapp_config_is_none() -> None:
    """R-1.7: an optional WhatsApp channel that is not configured needs no secrets (D174)."""
    cfg = _config().model_copy(update={"channels": []})

    assert whatsapp_wiring.secret_problem(cfg, SecretStore({})) is None


def test_secret_problem_with_every_secret_is_none() -> None:
    """R-1.7: a configured WhatsApp channel with both secret views complete raises no problem."""
    assert whatsapp_wiring.secret_problem(_config(), SecretStore(_secrets())) is None


def _captured(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Replace the transport and router factories with recorders of what they were given."""
    seen: dict[str, Any] = {}

    def fake_book(pool: object, numbers: object, exists: object) -> Any:
        seen["numbers"] = numbers
        return cast(Any, None)

    def fake_transport(client: object, pool: object, **kwargs: Any) -> Any:
        return cast(Any, None)

    def fake_router(deps: Any) -> APIRouter:
        seen["deps"] = deps
        return APIRouter()

    monkeypatch.setattr("invoicebot.wiring.whatsapp.address_book", fake_book)
    monkeypatch.setattr("invoicebot.wiring.whatsapp.make_transport", fake_transport)
    monkeypatch.setattr("invoicebot.wiring.whatsapp.make_router", fake_router)
    return seen


async def _build(http: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch, **kwargs: Any) -> dict[str, Any]:
    """Build the WhatsApp channel with ``kwargs`` and return what its factories received."""
    seen = _captured(monkeypatch)
    cfg = _config()
    builder = WhatsAppBuilder(Path("/nonexistent-data-dir"), **kwargs)
    assert builder(cfg, SecretStore(_secrets()), http, _intake_deps(cfg)) is not None
    return seen


async def test_builder_without_new_arguments_keeps_config_maps_and_index(
    http: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-K19: no new arguments give the plain config map and an index with no fallback."""
    seen = await _build(http, monkeypatch)

    assert seen["numbers"] == {"yo": "51999999999", "asistente": "51988888888"}
    assert type(seen["numbers"]) is dict
    assert seen["deps"].index.resolve("whatsapp", "51999999999") == "yo"
    assert seen["deps"].index.resolve("whatsapp", "51977777777") is None


async def test_extra_addresses_resolve_a_database_person(
    http: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-K19: an extra address map resolves a profile id the config does not have."""
    seen = await _build(http, monkeypatch, extra_addresses={"p-1": "51955555555"})

    assert seen["numbers"]["p-1"] == "51955555555"
    assert seen["numbers"]["yo"] == "51999999999"


async def test_config_address_wins_over_the_extra_one(
    http: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-K19: a key in both maps resolves to the config value."""
    seen = await _build(http, monkeypatch, extra_addresses={"yo": "51900000000"})

    assert seen["numbers"]["yo"] == "51999999999"


async def test_extra_address_added_after_the_build_is_seen(
    http: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-K19: a person added to the extra map after the transport was built resolves."""
    extra: dict[str, str] = {}

    seen = await _build(http, monkeypatch, extra_addresses=extra)
    assert "p-2" not in seen["numbers"]

    extra["p-2"] = "51944444444"

    assert seen["numbers"]["p-2"] == "51944444444"


async def test_sender_fallback_resolves_a_database_sender_in_the_webhook_index(
    http: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-K19: the webhook index asks the fallback for a sender the config does not list."""
    seen = await _build(
        http,
        monkeypatch,
        sender_fallback=lambda channel, sender: (
            "p-1" if (channel, sender) == ("whatsapp", "51955555555") else None
        ),
    )

    index = seen["deps"].index
    assert index.resolve("whatsapp", "51955555555") == "p-1"
    assert index.resolve("whatsapp", "51966666666") is None
    assert index.resolve("whatsapp", "51999999999") == "yo"


def test_webhook_deps_carry_the_configured_phone_number_id() -> None:
    """R-1.2: the webhook filters by the channel's phone_number_id, so the wiring must pass it."""
    cfg = _config()
    secrets = SecretStore(_secrets())
    channel = whatsapp_channel(cfg.channels)
    assert channel is not None

    deps = _webhook_deps(
        cast(Any, None), cfg, whatsapp_secrets(secrets), channel_secrets(secrets), _intake_deps(cfg)
    )

    assert deps.phone_number_id == channel.phone_number_id
